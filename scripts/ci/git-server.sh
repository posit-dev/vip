#!/usr/bin/env bash
# Run a throwaway HTTPS Git server (Gitea) next to a Workbench container, so the
# Workbench git-ops push scenarios have a repository they can write to without
# any outside account or secret.
#
#   git-server.sh up <workbench-container>   start the server, seed it, print KEY=value lines
#   git-server.sh down                       remove the server, its network and its scratch files
#
# `up` generates a self-signed certificate for $GIT_HOST, starts Gitea on a private
# Docker network, joins the Workbench container to that network under that name,
# adds the certificate to the Workbench container's trust store, then creates a
# user, an access token and an empty repository. The output is, one per line:
#   GIT_CLONE_URL=https://git.vip.test:3000/vip/vip-git-test.git
#   GIT_TOKEN=<access token>
# which map to [workbench.git_test] clone_url and VIP_GIT_TOKEN.
#
# Override the names with VIP_GIT_NAME (container and network, default vip-git-server)
# and VIP_GIT_DIR (scratch directory, default /tmp/<name>) to run several side by side.
set -euo pipefail

NAME="${VIP_GIT_NAME:-vip-git-server}"
SCRATCH="${VIP_GIT_DIR:-/tmp/${NAME}}"
IMAGE="gitea/gitea:1.24.6"
GIT_HOST="git.vip.test"
GIT_PORT=3000
GIT_USER="vip"
GIT_REPO="vip-git-test"

up() {
  local workbench="${1:?usage: git-server.sh up <workbench-container>}"
  local password token

  mkdir -p "${SCRATCH}"
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 \
    -keyout "${SCRATCH}/key.pem" -out "${SCRATCH}/cert.pem" \
    -subj "/CN=${GIT_HOST}" -addext "subjectAltName=DNS:${GIT_HOST}" 2>/dev/null
  # Gitea runs as an unprivileged user inside the container and has to read both.
  chmod 644 "${SCRATCH}/key.pem" "${SCRATCH}/cert.pem"

  docker network create "${NAME}" > /dev/null
  docker create --name "${NAME}" --network "${NAME}" --network-alias "${GIT_HOST}" \
    --tmpfs /data:uid=1000,gid=1000 \
    -e GITEA__security__INSTALL_LOCK=true \
    -e GITEA__database__DB_TYPE=sqlite3 \
    -e GITEA__server__PROTOCOL=https \
    -e GITEA__server__DOMAIN="${GIT_HOST}" \
    -e GITEA__server__ROOT_URL="https://${GIT_HOST}:${GIT_PORT}/" \
    -e GITEA__server__HTTP_PORT="${GIT_PORT}" \
    -e GITEA__server__CERT_FILE=/certs/cert.pem \
    -e GITEA__server__KEY_FILE=/certs/key.pem \
    -e GITEA__service__DISABLE_REGISTRATION=true \
    "${IMAGE}" > /dev/null
  # Copied in rather than bind-mounted, so it works with a remote or VM-backed Docker daemon.
  docker cp "${SCRATCH}" "${NAME}:/certs"
  docker start "${NAME}" > /dev/null

  for i in $(seq 1 60); do
    if docker exec "${NAME}" curl -skf "https://localhost:${GIT_PORT}/api/healthz" > /dev/null 2>&1; then
      break
    fi
    if [ "${i}" -eq 60 ]; then
      echo "Git server did not become healthy within 120 seconds" >&2
      docker logs --tail 50 "${NAME}" >&2 || true
      exit 1
    fi
    sleep 2
  done

  password=$(openssl rand -hex 16)
  docker exec -u git "${NAME}" gitea admin user create --admin \
    --username "${GIT_USER}" --password "${password}" \
    --email "${GIT_USER}@example.com" --must-change-password=false > /dev/null
  token=$(docker exec -u git "${NAME}" gitea admin user generate-access-token \
    --username "${GIT_USER}" --token-name vip --scopes all --raw)

  # A repository with one commit, so a clone has a branch to check out.
  docker exec "${NAME}" curl -skf -X POST "https://localhost:${GIT_PORT}/api/v1/user/repos" \
    -H "Authorization: token ${token}" -H "Content-Type: application/json" \
    -d "{\"name\":\"${GIT_REPO}\",\"auto_init\":true,\"default_branch\":\"main\",\"private\":true}" > /dev/null

  # Reach the server by name from the Workbench container and trust its certificate.
  docker network connect "${NAME}" "${workbench}"
  docker cp "${SCRATCH}/cert.pem" "${workbench}:/usr/local/share/ca-certificates/${NAME}.crt"
  docker exec "${workbench}" update-ca-certificates > /dev/null

  echo "GIT_CLONE_URL=https://${GIT_HOST}:${GIT_PORT}/${GIT_USER}/${GIT_REPO}.git"
  echo "GIT_TOKEN=${token}"
}

down() {
  docker rm -f "${NAME}" > /dev/null 2>&1 || true
  docker network rm "${NAME}" > /dev/null 2>&1 || true
  rm -rf "${SCRATCH}"
}

case "${1:-}" in
  up) shift; up "$@" ;;
  down) down ;;
  *) echo "usage: git-server.sh up <workbench-container> | down" >&2; exit 2 ;;
esac
