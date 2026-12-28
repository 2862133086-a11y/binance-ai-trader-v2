# Read-only VPS dispatcher upgrade

## Scope

This one-time operation upgrades only `/usr/local/libexec/vps_admin_dispatcher.py` so the fixed `research-snapshot-diagnostics` operation is available. It reads only `/var/www/paperharbor/research/altcoin-research.json`, caps reads at 256 KiB, rejects symlinks and non-regular files, and returns aggregate counters, timestamps, score distributions, fixed V2.2 component statistics, direction counts, and full-scan alert count only. It does not alter the SSH daemon, authorized keys, Linux accounts, sudoers, Caddy, application services, environment files, databases, or trading configuration.

## Preconditions

- Use the exact reviewed `main` revision containing the current backend preflight metadata operation.
- The existing dispatcher must be a regular non-symlink file owned by root:root with mode 0755.
- `/var/backups` must be a real root-owned directory.
- The supplied dispatcher must match the pinned SHA-256 in the upgrade script.
- The script must be run locally by an administrator with sudo/root access; the existing `vps-admin-ro` SSH identity cannot perform this operation.

## Transaction behavior

1. Verify root, exact argument count, source file type, current target type/ownership/mode, and backup directory.
2. Verify the source SHA-256 and Python syntax.
3. Copy the current dispatcher into a new mode-0700 root-owned backup directory and verify the backup.
4. Install the new file to a temporary path in the same filesystem and atomically rename it over the target.
5. Verify final owner, mode, digest, and syntax.
6. If a post-replacement check fails, atomically restore the saved prior dispatcher. The backup is retained on success and failure.

The script intentionally refuses unexpected host state instead of attempting repairs. It does not run the dispatcher as a service; each SSH invocation loads the file afresh.

## Execution

After the one-time VPS administrator approval, transfer the reviewed dispatcher and this script from the exact main commit to the VPS, inspect their checksums, then run the script with the dispatcher path as its sole argument. Keep the backup until a separate verified rollback window has passed.

## Post-upgrade verification

Use the existing fixed GitHub Issue #189 command `/vps-research-diagnostics`. Expected output contains only snapshot timestamps, freshness, displayed-result count, aggregate V2.2 counters, fixed grade/status maps, raw/final score distributions, fixed-weight component statistics, direction counts, alert count, and arithmetic consistency checks. It must not contain symbols, per-symbol rows, raw scan records, file contents, or secrets. Use `/vps-paths` only if path metadata needs rechecking.
