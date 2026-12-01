#!/bin/sh
# Run LocalNVR as PUID:PGID (default 1000:1000) so files in the mounted
# /data and /exports folders belong to your user, not root.
set -e
if [ "$(id -u)" = "0" ]; then
  mkdir -p "$LOCALNVR_DATA" "$LOCALNVR_EXPORTS"
  chown -R "$PUID:$PGID" "$LOCALNVR_DATA"
  chown "$PUID:$PGID" "$LOCALNVR_EXPORTS"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
