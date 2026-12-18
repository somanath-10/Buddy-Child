#!/bin/sh
# Executed only inside a fresh disposable PostgreSQL fixture container.
set -eu
case "$P13_RESTORE_POINT" in
  p13_*) ;;
  *) exit 3 ;;
esac
case "$P13_RESTORE_POINT" in
  *[!a-z0-9_]*) exit 3 ;;
esac
[ "$PGDATA" = /var/lib/postgresql/data ]
[ ! -e "$PGDATA/PG_VERSION" ]
[ -f /tmp/p13-input/base/base.tar ]
[ -f /tmp/p13-input/base/pg_wal.tar ]
mkdir -p "$PGDATA" "$PGDATA/pg_wal"
tar -xf /tmp/p13-input/base/base.tar -C "$PGDATA"
tar -xf /tmp/p13-input/base/pg_wal.tar -C "$PGDATA/pg_wal"
cat >> "$PGDATA/postgresql.auto.conf" <<EOF
restore_command = 'cp /tmp/p13-input/wal/%f %p'
recovery_target_name = '$P13_RESTORE_POINT'
recovery_target_action = 'promote'
EOF
touch "$PGDATA/recovery.signal"
chown -R postgres:postgres "$PGDATA"
chmod 0700 "$PGDATA"
chmod 0755 /tmp/p13-input /tmp/p13-input/wal
chmod 0644 /tmp/p13-input/wal/*
exec gosu postgres postgres -c 'listen_addresses=*'
