# Log DB — size diagnostics and forecast (Phase A)

Measured 2026-12-11 on the Pi (UhaGatePy 0.6.x, `/var/lib/uhalog/uha_log.db`). Read-only on the live file; the heavy
queries ran on a copy made with a single-step online backup (`/tmp/dbcopy`, deleted afterwards).
MB = 10^6 bytes, as the size guard counts (`log-max-mb = 2048` → 2048 × 10^6 B; the guard counts DB + WAL).

## 1. Basics

| Item | Value |
|---|---|
| DB file / WAL / SHM | 514.1 MB / 5.8 MB / 32 kB |
| `page_size` / `page_count` / `freelist_count` | 4096 / 125 516 / 0 |
| `auto_vacuum` / `journal_mode` | 2 (incremental) / wal |
| SD card | SanDisk "SH32G", 32 GB, manufactured 01/2022 |
| Root partition | **15.1 GB only** (`mmcblk0p2`; ~16 GB of the card is not allocated), 5.9 GB free |
| Config | `log-raw-days 30`, `log-max-mb 2048`, `log-min-free-mb 1024` |
| Logging since | 2026-11-15 07:42 (first `agg_15min` window 07:30) |
| Variables | 211 logged (100 every 10 s, 111 every 60 s; 30 of them loads virtual ids ≥ 10000), 50 event variables |

**Gaps:** none worth mentioning. Raw has exactly the expected rows per day (181 vars: 872 640/day; 211 vars since
2026-12-01: 1 023 840/day = 100·8640 + 111·1440), `agg_15min` exactly 96 rows per variable per day. Restarts: 16 service
restarts (deploys) and 2 boots (2026-11-17 11:44 and 2026-12-01 10:51, both waited ~1 min for NTP); 2026-12-01 lost
~2000 raw rows (~2 min). The size guard has **never** stopped writing (no `NOT WRITING` in the journal). One slow write
(2026-12-10 06:41, 711 rows took 11.3 s), nothing lost.

## 2. Per table

| Table | Rows | Bytes (dbstat) | Unused in pages | Oldest | Newest |
|---|---:|---:|---:|---|---|
| `raw` | 24 434 757 | 502.9 MB | 10.5 % | 2026-11-15 07:42 | 2026-12-11 11:48 |
| `agg_15min` | 484 993 | 10.2 MB | 12.7 % | 2026-11-15 07:30 | 2026-12-11 11:30 |
| `events` | 18 297 | 0.30 MB | 15.9 % | 2026-11-15 22:06 | 2026-12-11 11:48 |
| `vars` | 342 | 16 kB | | | |
| `commands` | 268 | 12 kB | | 2026-11-17 12:46 | 2026-12-11 10:50 |
| `counter_state` | 36 | 4 kB | | | |
| ptrmap (auto_vacuum) | | 0.6 MB | | | |

Loads virtual variables (ids ≥ 10000, since 2026-11-30): 30 variables, 1.61 M raw rows (6.6 %), 30 630 agg rows.

## 3. Real cost per row (incl. the primary key B-tree, interior pages and free space in pages)

| Table | Bytes / row |
|---|---:|
| `raw` | **20.6** |
| `agg_15min` | **21.1** |
| `events` | 16.3 |

`WITHOUT ROWID` + integer-valued REALs stored compactly: there is little left to save per row.

## 4. Growth per day (last 7 full days, 2026-12-04 .. 12-10)

| Table | Rows / day | MB / day | MB / year |
|---|---:|---:|---:|
| `raw` | 1 023 840 | **21.07** | (window only) |
| `agg_15min` | 20 256 | 0.43 | **156** |
| `events` | ~610 | 0.01 | 3.6 |
| `commands` | ~10 | — | — |

The journal confirms it: DB 468.4 → 489.5 → 510.8 MB at the daily clean-ups 12-09/10/11 (+21.1 / +21.3 MB/day).
Before the loads model (181 vars) it was +18.6 MB/day.

Per extra logged variable: +0.74 MB/year in `agg_15min`; +5.3 MB (10 s) or +0.9 MB (60 s) in a 30-day raw window.
The variable count went 176 → 211 within the first month: the forecast below is for **today's 211**.

## 5. Retention

- The daily clean-up runs (journal `DB log: clean-up`, every 24 h after the start, last 2026-12-11 08:10), but it has
  **not deleted a single row yet**: the oldest raw row is from 2026-11-15 07:42, so the first deletions come on
  **2026-12-15** and the window becomes a real 30 days from 2026-12-16. The raw window today is 26 days.
- Tested on the copy: deleting one day per variable over the primary key (the production code path) = 872 k rows
  in **6.5 s**; frees ~4400 pages (18 MB).
- **Bug found:** `incremental_vacuum` does not work from Python. `con.execute("PRAGMA incremental_vacuum").fetchall()`
  steps the statement once and frees **one page** (measured: freelist 4413 → 4412). The production clean-up will
  therefore not shrink the file. With `con.executescript("PRAGMA incremental_vacuum;")` all 4412 pages were freed in
  10.4 s and the file shrank by 18 MB.
  - Effect in steady state is small: the freed pages go to the freelist and new raw rows reuse them, so the file
    stops growing by raw anyway. But the file never shrinks (e.g. after lowering `log-raw-days`), and the
    log line "N free pages returned" is wrong. One-line fix, planned for Phase B.

## 6. Forecast (211 variables, today's rates)

Size counted like the guard (DB + WAL), raw window at its peak (days + 1, the clean-up runs once a day),
`agg_15min` + `events` accumulating from 2026-11-15.

| Raw days | Tier | 1 year | 2 years | 5 years | 10 years | 2048 MB reached after |
|---|---|---:|---:|---:|---:|---|
| 30 | `agg_15min` as today | 820 MB | 980 MB | 1 459 MB | **2 259 MB** | **8.7 years** (~2035) |
| 60 | `agg_15min` as today | 1 452 MB | 1 612 MB | 2 092 MB | 2 891 MB | **4.7 years** (~2031) |
| 30 | option: 1 h tier for data > 1 year | 820 MB | 863 MB | 991 MB | 1 204 MB | never in 10 years |
| 60 | option: 1 h tier for data > 1 year | 1 452 MB | 1 495 MB | 1 623 MB | 1 836 MB | never in 10 years |

**10 years of `agg_15min` + 30 days raw do not fit into 2 GB**: the limit is reached after about 8.7 years with
today's variables, sooner with every variable added (+50 variables, half 10 s / half 60 s → about 6 years). With 60 raw days already after
4.7 years.

**What happens at the limit:** `_space_ok()` returns False before every batch, the writer skips the batch
(`NOT WRITING - database too big`, warning every `SPACE_WARN_S`) — **everything** stops: raw, `agg_15min`, events,
commands, `counter_state`. The daily clean-up still deletes old raw rows, but (because of the vacuum bug) the file does
not shrink, so the guard never lets writing resume. With the bug fixed, writing would resume after each clean-up
and stop again before the next one, losing a growing part of every day. Grafana keeps showing the old history; the gateway itself (JSON, web, control) is not affected.

## 7. SD card writes (the bigger issue)

Measured by the kernel's per-process counters (`/proc/<pid>/io`, `write_bytes` = bytes sent to the block device):

| Source | Measurement | Per day |
|---|---|---:|
| UhaGatePy process, since its start 2026-12-08 08:04 (3.17 days) | 10.89 GB | **3.4 GB** |
| UhaGatePy, sample 10 min (2026-12-11 ~12:00) | 22.8 MB | 3.3 GB |
| systemd-journald, same sample | 5.3 MB | 0.76 GB |
| ext4 journal (jbd2), same sample | 2.2 MB | 0.3 GB |
| Grafana, same sample | 1.4 MB | 0.2 GB |
| whole root partition since boot (10 days, `/proc/diskstats`) | 54 GB | 5.4 GB |

The gateway writes **~3.4 GB/day to the SD card to store ~21 MB/day of data** (amplification ~160×).
The JSON files go to `/dev/shm` and do not count; the rest is SQLite. Cause: a batch is committed every 60 s and the raw primary key
is `(var_id, ts)`, so the ~710 rows of one batch go to ~211 different leaf pages (one per variable). Every commit
writes ~211 whole 4 kB pages to the WAL (~0.9 MB), and the checkpoint writes them again into the DB file. That means
~1.2 TB/year from the gateway, ~2 TB/year for the whole card. A 32 GB consumer card has no published endurance figure.
At this rate wear-out within a few years is a real risk, **regardless of the DB size**. The same applies to a cheap
USB flash drive: its wear levelling is usually worse than that of a good SD card.

Ways to cut it (not done, for the decision):
- **Commit less often:** keep raw rows in memory and write every 10 min instead of every 60 s. Each leaf page is then
  written once per 10 min instead of 10×, so the expected cut is ~5–10×. Cost: up to 10 min of raw values lost on a power
  cut or crash (`agg_15min` is computed from raw, so the same applies to that one window).
- Larger `wal_autocheckpoint` (fewer rewrites of the same page by checkpoints): small gain.
- Primary key `(ts, var_id)` (append-only, near-ideal writes): makes the per-variable Grafana queries slower and needs
  a migration. Not recommended.

## 8. Recommendation

1. **Stay on the SD card and keep `log-raw-days = 30`.** 2 GB is enough until ~2035 with today's variables. 60 raw days would hit
   the limit after ~4.7 years.
2. **For the full 10 years, raise `log-max-mb` instead of adding a tier.** For example, 3000 MB covers 10 years with 30 raw days and
   ~50 more variables. The root partition has 5.9 GB free, and ~16 GB of the card is not even allocated. A 1-hour tier
   (~1.2 GB after 10 years) is the fallback if the variable count grows a lot. Grafana would then need two tables, so
   don't build it now. Decide around 2030 with the numbers from the new status section.
3. **Reduce the write volume first.** The SD card's lifetime, not the size, is the real risk. A 10-minute commit
   interval is a small change in `db_log.py`. Proposed as a separate step; needs Martin's OK because of the possible
   loss of up to 10 min of data.
4. **Move to USB only for wear, and only to a USB SSD (not a cheap flash stick).** The Pi 3 gives all USB ports together
   1.2 A over USB 2.0 shared with Ethernet. That is fast enough for this load, but an SSD needs a good power supply or a
   powered hub. If the writes are cut as in point 3, the SD card is fine. The restic backups to `rpi4nas` cover a card
   failure in any case.
5. Fix the `incremental_vacuum` bug (Phase B), so the file really shrinks after the clean-up and the size on the web is
   correct.

Side notes: journald writes ~0.76 GB/day (check `Storage=` / log volume later); the first real raw clean-up is on
2026-12-15. Check that day that it logs ~870 k deleted rows and a write time of a few seconds.

## Phase B plan (waiting for Martin's OK)

| # | Step | Status |
|---|---|---|
| B1 | `db_log.py`: fix `incremental_vacuum` (`executescript`), log the real number of pages returned | planned |
| B2 | `db_log.py`: cached DB statistics in the writer thread. Every 10 min: file + WAL size, free disk space, state (writing / no space / waiting for NTP). Every hour: oldest/newest `ts` of `raw` and `agg_15min` (per-variable `MIN/MAX` over the PK), growth per day from the size history, "limit in about N months". Last clean-up: time, deleted rows, duration. Errors caught and rate-limited | planned |
| B3 | `uha_status.json`: new key `Db` (format documented in README / `CLAUDE.md`) | planned |
| B4 | Integrity check: script + systemd timer at night, `nice`/`ionice`, read-only `PRAGMA quick_check` → `/var/lib/uhalog/integrity_status.json`. Unit files in the repo, installed by `deploy.sh` | planned |
| B5 | Backup status: read `/var/lib/uhalog/backup_status.json` (format `{"time_utc", "result", "message", "snapshot", "repo_mb"}`), missing → "Záloha zatím není nastavená", warning when the last OK backup is > 2 days old | planned |
| B6 | `WS/uha-status.html`: section "Databáze" (Czech, same style), `?v=` bump | planned |
| B7 | Tests pass (`deploy.sh`), `VERSION` bump to 0.7.0, deploy with Martin's OK for the restart, check the section live | planned |
| — | 10-min commit interval against the SD card writes (section 7) | **proposal only, separate decision** |

## Decision and change 2026-12-11 (after the report)

Martin wants 10+ years of `agg_15min` and up to 1 year of raw; no USB flash drive and no SSD for now.

- Backup of the DB before the change: `rpi4nas:/srv/dev-disk-by-uuid-ab4b458d-9bc7-421a-a4fa-ff9b98540997/martin/uha-backup/db/uha_log-2026-12-11.db.gz`
  (consistent online backup, `quick_check` ok, SHA-256 of the unpacked file checked on the NAS).
- New partition `mmcblk0p3` in the unused 16.3 GB of the card (ext4, label `uhalog`, `-m 1`, 15 GiB), mounted on
  `/var/lib/uhalog` (fstab `nofail`, `x-systemd.device-timeout=30s`). Partition table before the change:
  `/home/pi/mmcblk0-parttable-2026-12-11.sfdisk`. The empty folder under the mount point is immutable (`chattr +i`).
  Drop-in `uhagatepy.service.d/uhalog-mount.conf`: `After=var-lib-uhalog.mount`.
- Config: `log-raw-days = 365`, `log-max-mb = 13000` (repo `uhagatepy.conf` too, `deploy.sh` copies it).
- Gateway + Grafana stopped for 109 s for the copy (checked by SHA-256). The old folder is still at
  `/var/lib/uhalog.old-sd` (515 MB on the root partition): delete after a few days of normal running.
- Not tested: a reboot (no reboot by the rules). The fstab line was checked by `mount` after `daemon-reload`.

Forecast with 365 raw days (211 variables): raw window ~7.7 GB (reached 2027-12), + `agg_15min` 0.16 GB/year
→ ~9.3 GB after 10 years, ~11.5 GB with 50 more variables. The 13 000 MB limit leaves 1 GB+ free on the partition.
The size guard checks the free space of the partition the DB is on, so `log-min-free-mb` now protects `p3`, no longer the root.

## Phase B deployed 2026-12-11 13:03 (UhaGatePy 0.7.0, commits 0e04b0e + fix)

- Running, all 107 tests passed on the Pi; backups: `/home/pi/UhaGatePy/backup/uhagatepy-0.6.0-2026-12-11.tgz`,
  `/home/pi/web-backup-2026-12-11-dbstatus.tgz`.
- Commit every 10 min works (13:13: 7010 rows in one batch, 384 ms). **Gateway writes to the SD card: 13 MB in the
  first 20 min after the start = ~0.9 GB/day (before 3.3–3.4 GB/day), about 3.7× less.** The window included the start-up
  clean-up and checkpoint; recheck with the process counter after a day (`/proc/<pid>/io` `write_bytes` / uptime).
- Nightly check run by hand twice: `quick_check` ok, ~200 s at idle I/O priority; raw 24.49 M rows / 504 MB = 20.6 B/row.
- Seen: the start-up clean-up took 30 s because it waited for the reader of the manual check (`wal_checkpoint(TRUNCATE)`
  waits for readers up to the 30 s busy timeout). Harmless (batches wait in the queue); a long Grafana query can do the
  same. Option: PASSIVE checkpoint instead of TRUNCATE.
