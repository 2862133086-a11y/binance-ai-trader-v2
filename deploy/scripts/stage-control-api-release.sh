#!/usr/bin/env bash
set -Eeuo pipefail
umask 022

readonly EXPECTED_BRANCH="feat/isolated-control-api"
readonly TARGET="/opt/binance-ai-trader-v2"
readonly SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"

STAGE_DIR=""
RELEASE_PUBLISHED=0
cleanup() {
    local status=$?
    if [[ "$RELEASE_PUBLISHED" -eq 1 && -d "$TARGET" && ! -L "$TARGET" && -f "$TARGET/RELEASE_COMMIT" && "$(cat "$TARGET/RELEASE_COMMIT")" == "$RELEASE_SHA" ]]; then
        rm -rf -- "$TARGET"
    fi
    if [[ -n "$STAGE_DIR" && -d "$STAGE_DIR" && ! -L "$STAGE_DIR" ]]; then
        case "$STAGE_DIR" in
            /opt/.binance-ai-trader-v2.stage.*) rm -rf -- "$STAGE_DIR" ;;
            *) echo "Refusing cleanup outside the private staging prefix." >&2 ;;
        esac
    fi
    exit "$status"
}
trap cleanup EXIT

fail() { echo "release staging: $*" >&2; exit 1; }

[[ "$EUID" -eq 0 ]] || fail "run with sudo/root."
[[ "$#" -eq 1 ]] || fail "usage: sudo deploy/scripts/stage-control-api-release.sh <full-commit-sha>"
readonly RELEASE_SHA="$1"
[[ "$RELEASE_SHA" =~ ^[0-9a-f]{40}$ ]] || fail "commit SHA must be exactly 40 lowercase hexadecimal characters."
[[ -d /opt && ! -L /opt ]] || fail "/opt must be an existing real directory."
[[ "$(stat -c '%U' /opt)" == "root" ]] || fail "/opt must be owned by root."
OPT_MODE="$(stat -c '%a' /opt)"
(( (8#$OPT_MODE & 0022) == 0 )) || fail "/opt must not be group- or world-writable."
[[ ! -e "$TARGET" && ! -L "$TARGET" ]] || fail "$TARGET already exists; refusing to overwrite or adopt it."
[[ -d "$SOURCE_DIR/.git" && ! -L "$SOURCE_DIR/.git" ]] || fail "source must be a normal Git working tree."
[[ "$SOURCE_DIR" != "$TARGET" ]] || fail "source and release target must be different."

SOURCE_OWNER="$(stat -c '%U' "$SOURCE_DIR")"
[[ "$SOURCE_OWNER" != "root" && "$SOURCE_OWNER" != "nobody" ]] || fail "source repository must be owned by a non-root deployment user."
SOURCE_GROUP="$(id -gn "$SOURCE_OWNER")"
SOURCE_HOME="$(getent passwd "$SOURCE_OWNER" | cut -d: -f6)"
[[ -n "$SOURCE_HOME" && -d "$SOURCE_HOME" ]] || fail "deployment user home directory is unavailable."
command -v runuser >/dev/null 2>&1 || fail "runuser is required."
[[ "$(runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME" git -C "$SOURCE_DIR" rev-parse --show-toplevel)" == "$SOURCE_DIR" ]] || fail "source Git root mismatch."
command -v git >/dev/null 2>&1 || fail "git is required."
command -v tar >/dev/null 2>&1 || fail "tar is required."
command -v python3 >/dev/null 2>&1 || fail "python3 is required."
command -v npm >/dev/null 2>&1 || fail "npm is required."
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' || fail "Python 3.12 or newer is required."
node --version >/dev/null 2>&1 || fail "Node.js is required."

# Fetch only the named feature branch as the unprivileged repository owner.
runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME" git -C "$SOURCE_DIR" fetch --no-tags origin "refs/heads/$EXPECTED_BRANCH"
runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME" git -C "$SOURCE_DIR" cat-file -e "$RELEASE_SHA^{commit}" 2>/dev/null || fail "requested commit is not present after fetch."
runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME" git -C "$SOURCE_DIR" merge-base --is-ancestor "$RELEASE_SHA" FETCH_HEAD || fail "requested commit is not contained in the fetched feature branch."

STAGE_DIR="$(mktemp -d /opt/.binance-ai-trader-v2.stage.XXXXXXXX)"
[[ -d "$STAGE_DIR" && ! -L "$STAGE_DIR" ]] || fail "could not create a private staging directory."
chmod 0700 "$STAGE_DIR"

# Export exactly the reviewed commit; untracked files in the source checkout are excluded.
runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME" git -C "$SOURCE_DIR" archive --format=tar "$RELEASE_SHA" | tar --extract --no-same-owner --no-same-permissions --directory "$STAGE_DIR"
printf '%s\n' "$RELEASE_SHA" > "$STAGE_DIR/RELEASE_COMMIT"

[[ -f "$STAGE_DIR/requirements.txt" ]] || fail "requirements.txt is missing from the selected commit."
[[ -f "$STAGE_DIR/frontend/package-lock.json" ]] || fail "frontend package-lock.json is missing from the selected commit."
[[ -f "$STAGE_DIR/frontend/package.json" ]] || fail "frontend package.json is missing from the selected commit."
if find "$STAGE_DIR" -type l -print -quit | grep -q .; then
    fail "source archive contains symlinks; refusing an ambiguous release tree."
fi

# Run dependency installation and build hooks as the locked-down nobody account,
# never as root or the repository owner (which may have access to SSH credentials).
BUILD_USER="nobody"
BUILD_GROUP="$(id -gn "$BUILD_USER")"
BUILD_HOME="$STAGE_DIR/.build-home"
install -d -o "$BUILD_USER" -g "$BUILD_GROUP" -m 0700 "$BUILD_HOME"
chown -R "$BUILD_USER:$BUILD_GROUP" "$STAGE_DIR"
runuser -u "$BUILD_USER" -- env HOME="$BUILD_HOME" python3 -m venv "$STAGE_DIR/.venv"
runuser -u "$BUILD_USER" -- env HOME="$BUILD_HOME" "$STAGE_DIR/.venv/bin/python" -m pip install --disable-pip-version-check --no-input -r "$STAGE_DIR/requirements.txt"
runuser -u "$BUILD_USER" -- env HOME="$BUILD_HOME" bash -c 'cd "$1/frontend" && npm ci --no-audit --no-fund && npm run build' _ "$STAGE_DIR"
[[ -s "$STAGE_DIR/frontend/dist/index.html" ]] || fail "frontend build did not produce dist/index.html."
runuser -u "$BUILD_USER" -- rm -rf -- "$STAGE_DIR/frontend/node_modules" "$BUILD_HOME"
if find "$STAGE_DIR" -path "$STAGE_DIR/.venv" -prune -o -type l -print -quit | grep -q .; then
    fail "build output contains symlinks outside the virtualenv; refusing an ambiguous release tree."
fi

# Service account is read-only; never copy the old /home virtualenv.
chown -R root:root "$STAGE_DIR"
find "$STAGE_DIR" -type d -exec chmod 0755 {} +
find "$STAGE_DIR" -type f -exec chmod go-w {} +
[[ ! -e "$TARGET" && ! -L "$TARGET" ]] || fail "release target appeared during build; refusing to replace it."

# Same-filesystem rename publishes the fully built tree atomically.
mv -T -- "$STAGE_DIR" "$TARGET"
RELEASE_PUBLISHED=1
# Rewrite venv scripts and activation files that embed the temporary path.
python3 - "$TARGET/.venv/bin" "$STAGE_DIR/.venv" "$TARGET/.venv" <<'PY'
from pathlib import Path
import sys

bin_dir, old_venv, new_venv = map(Path, sys.argv[1:])
old_prefix = str(old_venv).encode()
new_prefix = str(new_venv).encode()
for entry in bin_dir.iterdir():
    if entry.is_symlink() or not entry.is_file():
        continue
    data = entry.read_bytes()
    updated = data.replace(old_prefix, new_prefix)
    if updated != data:
        entry.write_bytes(updated)
PY
if ! (cd "$TARGET" && "$TARGET/.venv/bin/python" -c 'import fastapi, uvicorn, backend.api.control_server, sys; assert sys.prefix == sys.argv[1]' "$TARGET/.venv"); then
    mv -T -- "$TARGET" "$STAGE_DIR"
    RELEASE_PUBLISHED=0
    fail "post-move virtualenv verification failed; staged files will be cleaned."
fi
RELEASE_PUBLISHED=0
STAGE_DIR=""
echo "Release staged at $TARGET for commit $RELEASE_SHA."
echo "No systemd unit, credential, Caddy configuration, or service was changed."
