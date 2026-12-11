"""Nightly check of the log database + the helpers the gateway uses to show the DB state.

Run by the systemd timer uha-dbcheck.timer (low priority, read-only):
    python3 -m uhagatepy.db_check --db /var/lib/uhalog/uha_log.db

What it does (one pass each, so it may take minutes on a big file - it never blocks the logger, WAL readers do not
block the writer):
  - PRAGMA quick_check
  - dbstat: bytes and rows of every table (the real cost per row, for the forecast)
  - page_count / freelist_count, and a short history of the used size (the measured growth per day)
Result: db_check.json next to the database (written atomically). The gateway (db_log.py) reads it every 10 min.

The gateway also reads backup_status.json next to the database. It is written by the backup script (restic, later):
    {"time_utc": 1765440000, "result": "ok" | "error", "message": "...", "snapshot": "...", "repo_mb": 123}
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from typing import Optional

CHECK_FILE = "db_check.json"
BACKUP_FILE = "backup_status.json"
HISTORY_KEEP = 10            # daily entries of the used size kept in db_check.json
GROWTH_MIN_DAYS = 0.9        # measured growth needs entries at least this far apart
GROWTH_DAYS = 7              # ... and uses the entries of the last 7 days


def read_json(path: str) -> Optional[dict]:
    """Small JSON file -> dict; None when it does not exist. A broken file raises ValueError / OSError."""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def write_json(path: str, data: dict) -> None:
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.chmod(temp, 0o644)
    os.replace(temp, path)


def measured_growth(history: list) -> Optional[float]:
    """Bytes per day from the used-size history (the newest entry against the oldest of the last 7 days)."""
    if not history:
        return None
    last = history[-1]
    window = [h for h in history if last["Unix"] - h["Unix"] <= GROWTH_DAYS * 86400 + 3600]
    first = window[0]
    days = (last["Unix"] - first["Unix"]) / 86400
    if days < GROWTH_MIN_DAYS:
        return None
    return (last["UsedBytes"] - first["UsedBytes"]) / days


def forecast(check: Optional[dict], raw_rows_day: float, agg_rows_day: float, raw_days: int,
             limit_bytes: float, now: float) -> Optional[dict]:
    """When will the database reach `limit_bytes`?

    Model from the real cost per row (dbstat of the nightly check) and the rows per day of today's variables:
    raw grows by raw_rows_day until the window of raw_days is full, then stays; agg_15min grows forever.
    None without a usable check (no dbstat numbers yet)."""
    if not check:
        return None
    tables = check.get("Tables") or {}
    raw, agg = tables.get("raw"), tables.get("agg_15min")
    used = check.get("UsedBytes")
    if not raw or not agg or not raw.get("Rows") or not agg.get("Rows") or used is None or raw_rows_day <= 0:
        return None
    raw_bpr = raw["Bytes"] / raw["Rows"]
    agg_bpr = agg["Bytes"] / agg["Rows"]
    raw_rate = raw_rows_day * raw_bpr                       # bytes per day
    agg_rate = max(agg_rows_day * agg_bpr, 1.0)
    raw_b, agg_b = raw["Bytes"], agg["Bytes"]
    other = max(used - raw_b - agg_b, 0)                    # events, commands, vars, ptrmap pages ...
    raw_full = raw_rows_day * (raw_days + 1) * raw_bpr      # the clean-up runs once a day: up to days + 1
    if raw_b < raw_full:                                    # raw window still filling
        t_full = (raw_full - raw_b) / raw_rate
        at_full = other + raw_full + agg_b + agg_rate * t_full
        if at_full >= limit_bytes:
            days = (limit_bytes - other - raw_b - agg_b) / (raw_rate + agg_rate)
        else:
            days = t_full + (limit_bytes - at_full) / agg_rate
        raw_full_unix = check["Unix"] + t_full * 86400
    else:
        days = (limit_bytes - other - raw_b - agg_b) / agg_rate
        raw_full_unix = None
    days = max(days - (now - check["Unix"]) / 86400, 0.0)   # counted from now, not from the check
    filling = raw_full_unix is not None and raw_full_unix > now
    return {
        "ModelMbPerDay": round((raw_rate + agg_rate if filling else agg_rate) / 1e6, 2),
        "AggMbPerYear": round(agg_rate * 365.25 / 1e6, 1),
        "RawFullMb": round(raw_full / 1e6),
        "RawFullUnix": int(raw_full_unix) if filling else None,
        "LimitDays": round(days, 1),
        "RawBytesPerRow": round(raw_bpr, 1), "AggBytesPerRow": round(agg_bpr, 1),
    }


def run_check(db: str) -> dict:
    """quick_check + dbstat on a read-only connection."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    try:
        result = [row[0] for row in con.execute("PRAGMA quick_check(20)")]
        tables = {}
        try:                                                # dbstat is missing in some SQLite builds
            # rows = cells of the leaf pages; a WITHOUT ROWID table (an index B-tree) has rows in its inner pages too
            no_rowid = {name for name, sql in con.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                        if sql and "WITHOUT ROWID" in sql.upper()}
            rows = con.execute("SELECT name, SUM(pgsize), SUM(CASE WHEN pagetype = 'leaf' THEN ncell ELSE 0 END), "
                               "SUM(CASE WHEN pagetype = 'internal' THEN ncell ELSE 0 END) "
                               "FROM dbstat GROUP BY name").fetchall()
            for name, size, leaf, inner in rows:
                tables[name] = {"Bytes": int(size), "Rows": int(leaf + (inner if name in no_rowid else 0))}
        except sqlite3.Error as e:
            print(f"db_check: no table sizes: {e}", file=sys.stderr)
        page_size = con.execute("PRAGMA page_size").fetchone()[0]
        page_count = con.execute("PRAGMA page_count").fetchone()[0]
        freelist = con.execute("PRAGMA freelist_count").fetchone()[0]
    finally:
        con.close()
    return {"QuickCheck": "ok" if result == ["ok"] else "; ".join(result), "Ok": result == ["ok"],
            "PageSize": page_size, "PageCount": page_count, "FreelistPages": freelist,
            "UsedBytes": (page_count - freelist) * page_size, "Tables": tables}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="db_check", description="nightly check of the UHA log database")
    parser.add_argument("--db", default="/var/lib/uhalog/uha_log.db")
    parser.add_argument("--out", help="result file (default: db_check.json next to the database)")
    args = parser.parse_args(argv)
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.db)), CHECK_FILE)

    history = []
    try:
        history = (read_json(out) or {}).get("History") or []
    except (OSError, ValueError):
        pass
    start = time.time()
    try:
        if not os.path.exists(args.db):
            raise OSError(f"{args.db} does not exist (partition not mounted?)")
        result = run_check(args.db)
    except (sqlite3.Error, OSError) as e:
        result = {"QuickCheck": None, "Ok": False, "Error": str(e)}
    result["Unix"] = int(start)
    result["DurationS"] = round(time.time() - start, 1)
    if result.get("UsedBytes") is not None:
        history = (history + [{"Unix": int(start), "UsedBytes": result["UsedBytes"]}])[-HISTORY_KEEP:]
    result["History"] = history
    growth = measured_growth(history)
    result["MeasuredMbPerDay"] = None if growth is None else round(growth / 1e6, 2)
    try:
        write_json(out, result)
    except OSError as e:
        print(f"db_check: cannot write {out}: {e}", file=sys.stderr)
        return 2
    sizes = ", ".join(f"{k} {v['Rows']} rows {v['Bytes'] / 1e6:.1f} MB" for k, v in result.get("Tables", {}).items()
                      if k in ("raw", "agg_15min", "events"))
    print(f"db_check: quick_check {result['QuickCheck'] or result.get('Error')}, {result['DurationS']} s; {sizes}")
    return 0 if result["Ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
