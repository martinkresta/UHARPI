# Log DB: size diagnostics, sizing forecast and a DB status section on the web

Repo: **UHARPI** (UhaGatePy, `WS/`). RPi only, no firmware change. Monitoring only.

## Why

The VARS2 log (`db_log.py`, `/var/lib/uhalog/uha_log.db`, SD card, limit `log-max-mb = 2048`) has been running for
about a month. Martin wants to know, from real numbers:

- how big the DB is and how fast it grows,
- whether `agg_15min` for **10 years** (Grafana must show the whole history from the local DB on the Pi) plus the
  raw window fits into 2 GB on the SD card, or whether the DB should move to a USB flash drive (e.g. 128 GB),
- and he wants to see the DB state on the web at a glance from now on.

Backups of the DB will be done later with **restic** to the home NAS (`rpi4nas`). That is a separate task; do not
design or test other backup tools (no Litestream). This task only prepares the backup status display (Phase B).

## Working mode

- Lightweight mode as in the previous RPi tasks: no new PC test suites, no reviewer agent; existing UhaGatePy tests
  must keep passing (`deploy.sh` runs them). Simple, readable Python with a few comments.
- **Two phases. Stop after Phase A**, show Martin the report and the planned Phase B, and wait for his OK.
- Pi rules as in `CLAUDE.md` (SSH alias `uharpi`, no reboot, no network changes, nftables only with auto-revert).
  apt: only `sqlite3` CLI if missing. Anything else: ask first.
- Git: feature branch `feature/db-status`. Commit, Martin pushes. Bump UhaGatePy `VERSION` in Phase B.

## Phase A — measure and forecast (read-only)

Do not change the DB, the config or the services. Heavy queries: run them on a **copy** of the DB
(`sqlite3 … ".backup /tmp/…"` only if there is space; otherwise read-only queries with `nice`/`ionice`,
never a long write lock on the live file).

Find out and report:

1. **Basics:** DB file size, `-wal` size, free space on the file system, SD card size; `page_size`, `page_count`,
   `freelist_count`, `auto_vacuum`, `journal_mode`. Since when logging runs (first `ts` in `agg_15min`) and whether
   there were gaps (restarts, the size guard stopping writes — check the journal).
2. **Per table** (`raw`, `agg_15min`, `vars`, `counter_state`, events, `commands`, loads virtual variables, any other):
   rows, bytes (`dbstat` if available, otherwise from the page counts), oldest and newest `ts`.
3. **Real cost per row** for `raw` and `agg_15min` (bytes/row incl. the primary key B-tree).
4. **Growth per day** for each table, from the last 7 full days.
5. **Retention:** is the daily raw clean-up running (journal `DB log: clean-up`), does the file stop growing after
   it (incremental vacuum works), what is the raw window really.
6. **Forecast table** — DB size after 1, 2, 5 and 10 years for:
   - `log-raw-days` 30 and 60,
   - `agg_15min` as today; and for comparison a 1-hour tier for data older than e.g. 1 year (only as an option,
     do not implement).
   Say clearly: does 10 years fit into 2 GB on the SD card, when would the limit be hit, and what happens then
   (the size guard stops writing).
7. **Recommendation** in a few sentences: stay on SD with 2 GB, change raw days, add a coarser tier, or move the DB
   to a USB flash drive (and what to watch with flash: wear, quality, power from the Pi 3).

Rough expectation to verify, not to trust: ~176 logged variables + loads → `agg_15min` ≈ 6 M rows/year ≈
100–200 MB/year; `raw` ≈ 0.9 M rows/day ≈ 15–25 MB/day → 30 days ≈ 0.5–0.8 GB. If that holds, 10 years of
aggregates plus 30 days of raw are right at the 2 GB limit.

**Output:** report in `tasks/reports/db_size_report.md` (numbers, forecast table, recommendation) + a short summary
for Martin in Czech. Then the Phase B plan with status of the steps. **Stop.**

## Phase B — DB status on the web (after Martin's OK)

Add a **"Databáze"** section to the existing status page `WS/uha-status.html`, fed from `uha_status.json`
(new key `Db`). Look and style as the rest of the page; Czech texts.

Show:

- DB size (file + WAL), the limit (`log-max-mb`) and % used, free space on the disk (and `log-min-free-mb`),
- whether logging is writing right now or stopped by the size guard / waiting for NTP,
- history stored: oldest and newest `ts` of `raw` and of `agg_15min` (as dates and as "N days" / "N years"),
- growth per day (last 7 days) and a simple estimate "limit reached in about N months" at the current rate,
- last raw clean-up: time, deleted rows, duration,
- last integrity check: time and result (see below),
- **last backup:** from `/var/lib/uhalog/backup_status.json` if it exists, otherwise "Záloha zatím není nastavená".
  Define the format now (the future restic script will write it), e.g.
  `{"time_utc": 1765440000, "result": "ok" | "error", "message": "...", "snapshot": "...", "repo_mb": 123}`.
  Show a warning when the last OK backup is older than 2 days.

Rules:

- **Cheap.** The numbers are computed in the logger's writer thread or a small periodic job at most every 10 min
  (history range and growth can be hourly) and cached; the page only reads JSON. No `COUNT(*)` over `raw` on
  every refresh; per-variable `MIN/MAX(ts)` over the primary key is fine.
- **Integrity check** (`PRAGMA quick_check`) once a day at night as a separate low-priority job
  (systemd timer, `nice`/`ionice`), read-only, result in a small JSON file the status reads. It must not block
  the logger.
- Errors in the statistics must never affect the gateway or the logging (catch and log, rate-limited).
- README / `CLAUDE.md`: short note on the new section, the `Db` keys and the `backup_status.json` format.

Final report: what was done, version, screenshot or text dump of the section, open problems.
