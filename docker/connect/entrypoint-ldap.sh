#!/bin/bash
set -euo pipefail
# Hand a license file to the stock image's startup.sh as a file, then start Connect.
#
# The stock image's startup.sh activates via `license-manager activate
# $PCT_LICENSE` when PCT_LICENSE is set -- that expects a short activation *key*,
# not a PEM license *file*'s contents, which is what the CONNECT_LICENSE secret
# holds (see docker/connect/entrypoint-oidc.sh). Write it to a file and point
# startup.sh at it via PCT_LICENSE_FILE_PATH instead.

# An activation key is left in PCT_LICENSE for startup.sh; only PEM contents are converted.
if [[ "${PCT_LICENSE:-}" == -----BEGIN* ]]; then
  printf '%s' "${PCT_LICENSE}" > /etc/rstudio-connect/license.lic
  export PCT_LICENSE_FILE_PATH=/etc/rstudio-connect/license.lic
  unset PCT_LICENSE
fi

exec "$@"
