#!/usr/bin/env bash
# Run a throwaway HTTPS Git server (Gitea) next to a Workbench container, so the
# Workbench git-ops push scenarios have a repository they can write to without
# any outside account or secret.
#
#   git-server.sh up <workbench-container>   start the server, seed it, print KEY=value lines
#   git-server.sh down <workbench-container>  remove the server and its network, and undo
#                                            what `up` did to the container (the network
#                                            cannot be removed while it is attached)
#
# `up` generates a self-signed certificate for $GIT_HOST, starts Gitea on a private
# Docker network, joins the Workbench container to that network under that name,
# adds the certificate to the Workbench container's trust store (`down` takes
# both back out), then creates a
# user, an access token and an empty repository. The output is, one per line:
#   GIT_CLONE_URL=https://git.vip.test:3000/vip/vip-git-test.git
#   GIT_TOKEN=<access token>
# which map to [workbench.git_test] clone_url and VIP_GIT_TOKEN.
#
# Override the name with VIP_GIT_NAME (container and network, default vip-git-server)
# to run several side by side. The certificate and key are generated in a private
# temporary directory that is deleted before `up` returns.
set -euo pipefail

NAME="${VIP_GIT_NAME:-vip-git-server}"
IMAGE="gitea/gitea:1.24.6"
GIT_HOST="git.vip.test"
GIT_PORT=3000
GIT_USER="vip"
GIT_REPO="vip-git-test"

# What this invocation of `up` has created, so a failure undoes exactly that and nothing a
# previous run or another user made.
SCRATCH_DIR=""
WORKBENCH=""
MADE_NETWORK=0
MADE_CONTAINER=0
MADE_TRUST=0
MADE_ATTACH=0

CERT_PATH="/usr/local/share/ca-certificates/${NAME}.crt"
OWNER_MARK="${CERT_PATH}.vip-owner"

# Put on the container and network `up` creates; `down` removes only what carries it.
OWNER_LABEL="co.posit.vip.git-server"

# True when the docker object $1 (container or network) named $NAME was created by `up`.
owned() {
  local labels=".Labels"
  if [ "$1" = container ]; then labels=".Config.Labels"; fi
  [ "$(docker "$1" inspect -f "{{index ${labels} \"${OWNER_LABEL}\"}}" "${NAME}" 2> /dev/null)" = "${NAME}" ]
}

# Take the certificate back out of the container's trust store, but only if this tool put it
# there: `up` writes the owner marker right before it installs the certificate, so a
# certificate that was already in place (and `up` refused to overwrite) has no marker. The
# marker goes last, so a refresh that failed is reported and the next `down` tries it again.
# A container that no longer exists has nothing to undo.
untrust() {
  local workbench="$1"
  if ! docker container inspect "${workbench}" > /dev/null 2>&1; then return 0; fi
  if ! docker exec "${workbench}" sh -c \
    'if [ -e "$2" ]; then rm -f "$1" && update-ca-certificates --fresh > /dev/null 2>&1 && rm -f "$2"; fi' \
    _ "${CERT_PATH}" "${OWNER_MARK}" > /dev/null 2>&1; then
    echo "could not take the certificate out of the trust store of ${workbench}" >&2
    return 1
  fi
}

up_exit() {
  local rc=$?
  trap - EXIT
  if [ -n "${SCRATCH_DIR}" ]; then rm -rf -- "${SCRATCH_DIR}"; fi
  if [ "${rc}" -ne 0 ]; then
    if [ "${MADE_TRUST}" = 1 ]; then untrust "${WORKBENCH}" || true; fi
    if [ "${MADE_ATTACH}" = 1 ]; then
      docker network disconnect -f "${NAME}" "${WORKBENCH}" > /dev/null 2>&1 || true
    fi
    if [ "${MADE_CONTAINER}" = 1 ]; then docker rm -f "${NAME}" > /dev/null 2>&1 || true; fi
    if [ "${MADE_NETWORK}" = 1 ]; then docker network rm "${NAME}" > /dev/null 2>&1 || true; fi
  fi
  exit "${rc}"
}

up() {
  local workbench="${1:?usage: git-server.sh up <workbench-container>}"
  local token scratch

  WORKBENCH="${workbench}"
  trap up_exit EXIT
  # A fresh mode-0700 directory, so no other host user can reach the private key
  # while it exists; it is deleted as soon as the files are inside the container.
  scratch=$(mktemp -d)
  SCRATCH_DIR="${scratch}"
  # The certs directory is world-readable so Gitea's user can read the copy inside the
  # container; the mode-0700 parent is what keeps it private on the host.
  mkdir -m 755 "${scratch}/certs"
  openssl req -x509 -newkey rsa:2048 -nodes -days 2 \
    -keyout "${scratch}/certs/key.pem" -out "${scratch}/certs/cert.pem" \
    -subj "/CN=${GIT_HOST}" -addext "subjectAltName=DNS:${GIT_HOST}" 2>/dev/null
  # Gitea runs as an unprivileged user inside the container and has to read both.
  chmod 644 "${scratch}/certs/key.pem" "${scratch}/certs/cert.pem"

  docker network create --label "${OWNER_LABEL}=${NAME}" "${NAME}" > /dev/null
  MADE_NETWORK=1
  docker create --name "${NAME}" --label "${OWNER_LABEL}=${NAME}" --network "${NAME}" --network-alias "${GIT_HOST}" \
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
  MADE_CONTAINER=1
  # Copied in rather than bind-mounted, so it works with a remote or VM-backed Docker daemon.
  docker cp "${scratch}/certs" "${NAME}:/certs"
  docker start "${NAME}" > /dev/null

  # Each probe is capped, so a server that accepts the connection and never answers
  # cannot stall the loop; at most 60 attempts, about two minutes plus the caps.
  for i in $(seq 1 60); do
    if docker exec "${NAME}" curl -skf --connect-timeout 2 --max-time 5 \
      "https://localhost:${GIT_PORT}/api/healthz" > /dev/null 2>&1; then
      break
    fi
    if [ "${i}" -eq 60 ]; then
      echo "Git server did not become healthy after ${i} attempts" >&2
      docker logs --tail 50 "${NAME}" >&2 || true
      exit 1
    fi
    sleep 2
  done

  # Only the token is used, so Gitea picks the password and its output is dropped.
  docker exec -u git "${NAME}" gitea admin user create --admin \
    --username "${GIT_USER}" --random-password \
    --email "${GIT_USER}@example.com" --must-change-password=false > /dev/null
  token=$(docker exec -u git "${NAME}" gitea admin user generate-access-token \
    --username "${GIT_USER}" --token-name vip --scopes all --raw)

  # A repository with one commit, so a clone has a branch to check out. curl reads the
  # Authorization header from stdin, so the token is in no process's arguments.
  printf 'header = "Authorization: token %s"\n' "${token}" | docker exec -i "${NAME}" \
    curl -skf --config - --max-time 30 -X POST "https://localhost:${GIT_PORT}/api/v1/user/repos" \
    -H "Content-Type: application/json" \
    -d "{\"name\":\"${GIT_REPO}\",\"auto_init\":true,\"default_branch\":\"main\",\"private\":true}" > /dev/null

  # Reach the server by name from the Workbench container and trust its certificate.
  # An existing file or symlink at that path is not ours to replace.
  if docker exec "${workbench}" sh -c 'test -e "$1" || test -L "$1"' _ "${CERT_PATH}" > /dev/null 2>&1; then
    echo "${CERT_PATH} already exists in ${workbench}; refusing to overwrite it" >&2
    exit 1
  fi
  docker network connect "${NAME}" "${workbench}"
  MADE_ATTACH=1
  # The marker comes first (noclobber refuses an existing one), so a failure at any later
  # point leaves a certificate that `untrust` recognises and removes.
  if ! docker exec "${workbench}" sh -c 'umask 077; set -C; : > "$1"' _ "${OWNER_MARK}"; then
    echo "could not create ${OWNER_MARK} in ${workbench}" >&2
    exit 1
  fi
  MADE_TRUST=1
  docker cp "${scratch}/certs/cert.pem" "${workbench}:${CERT_PATH}"
  docker exec "${workbench}" update-ca-certificates > /dev/null

  echo "GIT_CLONE_URL=https://${GIT_HOST}:${GIT_PORT}/${GIT_USER}/${GIT_REPO}.git"
  echo "GIT_TOKEN=${token}"
}

down() {
  local workbench="${1:?usage: git-server.sh down <workbench-container>}"
  local rc=0
  untrust "${workbench}" || rc=1
  if owned container; then
    docker rm -f "${NAME}" > /dev/null 2>&1 || true
  elif docker container inspect "${NAME}" > /dev/null 2>&1; then
    echo "left the container ${NAME} alone; this script did not create it" >&2
  fi
  if owned network; then
    docker network disconnect -f "${NAME}" "${workbench}" > /dev/null 2>&1 || true
    if ! docker network rm "${NAME}" > /dev/null 2>&1; then
      echo "could not remove the network ${NAME}; a container is still attached" >&2
      rc=1
    fi
  elif docker network inspect "${NAME}" > /dev/null 2>&1; then
    echo "left the network ${NAME} alone; this script did not create it" >&2
  fi
  return "${rc}"
}

case "${1:-}" in
  up) shift; up "$@" ;;
  down) shift; down "$@" ;;
  *) echo "usage: git-server.sh up <workbench-container> | down <workbench-container>" >&2; exit 2 ;;
esac
