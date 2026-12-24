#!/bin/sh
# Data made by the earlier Debian image sorts text by other rules (glibc, not musl). Opening it
# here could silently break its indexes, so refuse it and leave it as it is.
set -eu
if [ -s "$PGDATA/PG_VERSION" ] && [ ! -e "$PGDATA/buddy-musl-data" ]; then
  echo "This database was made by another PostgreSQL image. Nothing was changed." >&2
  echo "Export it with the image that made it, then import it into an empty volume." >&2
  exit 78
fi
exec docker-entrypoint.sh "$@"
