#!/usr/bin/env python3
"""Nightly restic backup of the UHA Pi to the NAS (uha-backup.timer, as root). Read UHA/backup/README.md.

What: the log database (consistent, see below), the Grafana database (SQLite snapshot) and the configuration needed
to rebuild the Pi (PATHS). Where: rest-server on the NAS, append-only (this Pi can add backups, never delete them).
Result: /var/lib/uhalog/backup_status.json, shown by the "Databáze" section of uha-status.html:
    {"time_utc", "result": "ok" | "error", "message", "snapshot", "repo_mb", "last_ok_utc"}

Consistent copy of the log DB without a second copy on the disk (the DB may be ~10 GB, the partition 15 GB):
the WAL is checkpointed completely and then a read transaction is held while restic reads the file. A reader that
starts with an empty WAL uses SQLite's read lock 0, which stops every checkpoint from writing into the database
file, so the file stays exactly as it was at that moment. The gateway keeps logging meanwhile (into the WAL).
"""
import json
import os
import sqlite3
import subprocess
import sys
import time

LOG_DB = "/var/lib/uhalog/uha_log.db"
STATUS = "/var/lib/uhalog/backup_status.json"
GRAFANA_DB = "/var/lib/grafana/grafana.db"
STAGING = "/var/tmp/uha-backup"                    # small snapshots (Grafana DB)
SECRETS = "/etc/uha-restic"                        # repo.pass, http.pass, nas.crt (not backed up)
REPO_HOST = "rpi4nas.lan:8000"
REPO_USER = "uharpi"

PATHS = [
    LOG_DB, "/var/lib/uhalog/db_check.json",
    STAGING,                                           # grafana.db snapshot
    "/var/lib/grafana/dashboards",
    "/home/pi/UhaGatePy", "/home/pi/Web", "/home/pi/UHA6/uhagate6.conf",
    "/home/pi/mmcblk0-parttable-2026-12-11.sfdisk",
    "/etc/nginx", "/etc/letsencrypt", "/etc/grafana", "/etc/nftables.conf", "/etc/ssh/sshd_config.d", "/etc/fstab",
    "/etc/systemd/system/uhagatepy.service.d", "/etc/systemd/system/grafana-server.service.d",
    "/lib/systemd/system/uhagatepy.service", "/lib/systemd/system/uha-dbcheck.service",
    "/lib/systemd/system/uha-dbcheck.timer", "/lib/systemd/system/uha-backup.service",
    "/lib/systemd/system/uha-backup.timer", "/usr/local/sbin/uha_backup.py",
    "/etc/apt/apt.conf.d/20auto-upgrades", "/var/spool/cron/crontabs",
]
EXCLUDES = ["/home/pi/UhaGatePy/backup", "**/__pycache__"]


def log(message: str) -> None:
    print(message, flush=True)                     # -> journal (journalctl -u uha-backup)


def restic(*args, capture=True) -> subprocess.CompletedProcess:
    with open(os.path.join(SECRETS, "http.pass")) as f:
        http = f.read().strip()
    env = dict(os.environ, RESTIC_REPOSITORY=f"rest:https://{REPO_USER}:{http}@{REPO_HOST}/{REPO_USER}/",
               RESTIC_PASSWORD_FILE=os.path.join(SECRETS, "repo.pass"), RESTIC_CACHE_DIR="/var/cache/uha-restic")
    return subprocess.run(["restic", "--cacert", os.path.join(SECRETS, "nas.crt"), *args], env=env,
                          capture_output=capture, text=True)


def snapshot_grafana() -> None:
    """Grafana keeps its settings in SQLite: copy it with the backup API (consistent, small)."""
    os.makedirs(STAGING, mode=0o700, exist_ok=True)
    source = sqlite3.connect(f"file:{GRAFANA_DB}?mode=ro", uri=True, timeout=30)
    target = sqlite3.connect(os.path.join(STAGING, "grafana.db"))
    source.backup(target)
    target.close()
    source.close()


def freeze_log_db(tries: int = 20) -> sqlite3.Connection:
    """Checkpoint the WAL completely and open a read transaction on the empty WAL (read lock 0: the database file
    does not change until this connection is closed). Retries while readers (Grafana) or a commit get in the way."""
    con = sqlite3.connect(LOG_DB, timeout=30, isolation_level=None)
    wal = LOG_DB + "-wal"
    for attempt in range(tries):
        busy, _, _ = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy == 0 and _size(wal) == 0:
            con.execute("BEGIN")
            con.execute("SELECT count(*) FROM vars").fetchone()      # the read transaction starts here
            if _size(wal) == 0:                                       # no commit in between: read lock 0
                return con
            con.execute("ROLLBACK")
        time.sleep(3)
    con.close()
    raise RuntimeError(f"log DB: no moment with an empty WAL after {tries} tries (busy readers?)")


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def read_status() -> dict:
    try:
        with open(STATUS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_status(status: dict) -> None:
    temp = STATUS + ".tmp"
    with open(temp, "w") as f:
        json.dump(status, f, indent=1)
    os.chmod(temp, 0o644)
    os.replace(temp, STATUS)


def run() -> dict:
    start = time.time()
    snapshot_grafana()
    con = freeze_log_db()
    try:
        args = ["backup", "--json", "--host", "uharpi", "--tag", "uha"]
        for pattern in EXCLUDES:
            args += ["--exclude", pattern]
        result = restic(*args, *[p for p in PATHS if os.path.exists(p)])
    finally:
        con.close()                                    # the database file may change again
    summary = None
    for line in result.stdout.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get("message_type") == "summary":
            summary = message
    if result.returncode not in (0, 3) or summary is None:  # 3 = some files could not be read (snapshot exists)
        raise RuntimeError(f"restic backup exit {result.returncode}: {result.stderr.strip()[-300:]}")
    warning = " (some files unreadable)" if result.returncode == 3 else ""
    stats = restic("stats", "--json", "--mode", "raw-data")
    repo_mb = None
    if stats.returncode == 0:
        try:
            repo_mb = round(json.loads(stats.stdout)["total_size"] / 1e6, 1)
        except (ValueError, KeyError):
            pass
    message = (f"added {summary['data_added'] / 1e6:.1f} MB, processed {summary['total_bytes_processed'] / 1e6:.0f} MB "
               f"in {summary['total_files_processed']} files, {time.time() - start:.0f} s{warning}")
    return {"snapshot": summary["snapshot_id"][:8], "repo_mb": repo_mb, "message": message}


def main() -> int:
    now = int(time.time())
    previous = read_status()
    try:
        done = run()
    except Exception as e:                             # any failure: status "error", the last OK time is kept
        message = f"{type(e).__name__}: {e}"[:400]
        log(f"uha-backup: ERROR {message}")
        write_status({"time_utc": now, "result": "error", "message": message, "snapshot": None,
                      "repo_mb": previous.get("repo_mb"), "last_ok_utc": previous.get("last_ok_utc")})
        return 1
    log(f"uha-backup: ok, snapshot {done['snapshot']}, {done['message']}, repository {done['repo_mb']} MB")
    write_status({"time_utc": now, "result": "ok", "message": done["message"], "snapshot": done["snapshot"],
                  "repo_mb": done["repo_mb"], "last_ok_utc": now})
    return 0


if __name__ == "__main__":
    sys.exit(main())
