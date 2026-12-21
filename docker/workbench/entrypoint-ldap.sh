#!/bin/bash
set -euo pipefail
# Point Workbench's PAM stack at the LDAP directory, then hand off to the stock
# image's own entrypoint (supervisord, which also starts sssd).
#
# The stock image has no cont-init.d/s6 pre-start hook (see Dockerfile.ldap), so
# this overrides ENTRYPOINT the same way docker/workbench/entrypoint-oidc.sh does.

# sssd refuses a config that is not root-owned and mode 0600, which a bind mount
# from the checkout is not, so install a copy.
install -m 0600 -o root -g root /usr/local/share/vip/sssd-ldap.conf /etc/sssd/sssd.conf

# The directory supplies the account, not its home directory, and rserver needs
# one to start a session. The UID/GID match docker/ldap/glauth.cfg.
VIP_USER="${VIP_TEST_USERNAME:-vip_test}"
install -d -m 0755 -o 5001 -g 5501 "/home/${VIP_USER}"

exec "$@"
