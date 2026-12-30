#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

# One-time, non-starting preparation for the isolated V3 publisher.
# Does not start the collector, enable the timer, publish data, or change Caddy.
[[ "$EUID" -eq 0 && "$#" -eq 0 ]] || { echo "Run with sudo and no arguments." >&2; exit 2; }
for bin in setfacl getfacl systemctl install; do command -v "$bin" >/dev/null || { echo "Missing required tool: $bin" >&2; exit 1; }; done
id binance-v3-research >/dev/null
getent group binance-v3-research >/dev/null
getent group caddy >/dev/null
[[ -d /opt/binance-v3-research/backend && ! -L /opt/binance-v3-research/backend ]]
[[ -d /var/lib/binance-v3-research && ! -L /var/lib/binance-v3-research ]]
[[ -d /var/www/paperharbor/research && ! -L /var/www/paperharbor/research ]]
[[ ! -e /var/lib/binance-v3-publish-input && ! -L /var/lib/binance-v3-publish-input ]]
[[ ! -e /var/www/paperharbor/research/v3 && ! -L /var/www/paperharbor/research/v3 ]]
[[ ! -e /etc/systemd/system/binance-v3-public-publisher.service ]]
[[ ! -e /etc/systemd/system/binance-v3-public-publisher.timer ]]
! id binance-v3-publisher >/dev/null 2>&1
! getent group binance-v3-publisher >/dev/null

# Verify the expected V2.2 webroot ACL baseline before adding execute-only traversal.
python3 - <<'PY'
import os, stat
for path, owner, group, mode in [
    ("/var/www/paperharbor", "root", "caddy", 0o750),
    ("/var/www/paperharbor/research", "root", "caddy", 0o770),
    ("/opt/binance-v3-research", "root", "binance-v3-research", 0o750),
    ("/opt/binance-v3-research/backend", "root", "binance-v3-research", 0o750),
]:
    s=os.lstat(path)
    if not stat.S_ISDIR(s.st_mode) or stat.S_IMODE(s.st_mode) != mode:
        raise SystemExit("Unexpected directory type or mode: "+path)
    import pwd, grp
    if (s.st_uid,s.st_gid)!=(pwd.getpwnam(owner).pw_uid,grp.getgrnam(group).gr_gid):
        raise SystemExit("Unexpected directory owner/group: "+path)
PY

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_SOURCE="$ROOT/deploy/systemd/binance-v3-public-publisher.service"
TIMER_SOURCE="$ROOT/deploy/systemd/binance-v3-public-publisher.timer"
[[ -f "$SERVICE_SOURCE" && ! -L "$SERVICE_SOURCE" && -f "$TIMER_SOURCE" && ! -L "$TIMER_SOURCE" ]]

groupadd --system binance-v3-publisher
useradd --system --gid binance-v3-publisher --home-dir /nonexistent --shell /usr/sbin/nologin binance-v3-publisher

# Collector owns the stage; publisher receives read/traverse only.
install -d -o binance-v3-research -g binance-v3-research -m 0750 /var/lib/binance-v3-publish-input
setfacl -m u:binance-v3-publisher:r-x /var/lib/binance-v3-publish-input
setfacl -d -m u:binance-v3-publisher:r-- /var/lib/binance-v3-publish-input

# Publisher receives execute-only traversal on both webroot ancestors; it cannot list or modify V2.2 paths.
setfacl -m u:binance-v3-publisher:--x /var/www/paperharbor
setfacl -m u:binance-v3-publisher:--x /var/www/paperharbor/research
install -d -o binance-v3-publisher -g caddy -m 2750 /var/www/paperharbor/research/v3

# Grant read-only access to reviewed application code, never to the private data directory.
setfacl -m u:binance-v3-publisher:r-x /opt/binance-v3-research
setfacl -R -m u:binance-v3-publisher:r-X /opt/binance-v3-research/backend

install -o root -g root -m 0644 "$SERVICE_SOURCE" /etc/systemd/system/binance-v3-public-publisher.service
install -o root -g root -m 0644 "$TIMER_SOURCE" /etc/systemd/system/binance-v3-public-publisher.timer
systemctl daemon-reload

echo "V3_PUBLISHER_PREPARATION_OK"
echo "Publisher account and isolated paths created; timer remains disabled and collector unchanged."
