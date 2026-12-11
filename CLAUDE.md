# UHARPI — Raspberry Pi UHA Gateway

## What This Is

A Raspberry Pi C++ application that acts as a gateway between the STM32 CAN nodes (UHA_FW) and the local web dashboard. It receives variable updates from all CAN nodes over a serial link, stores them in a flat array, and periodically writes JSON files that the web dashboard reads.

---

## Folder Structure

```
UHARPI/
├── UHA/
│   ├── UHA/ UHA2/ UHA3/ UHA4/   (legacy versions)
│   ├── UhaGatePy/               ← PRODUCTION since 2026-11-01: Python gateway + VARS2 tunnel
│   │   ├── uhagatepy/           ← the program (small modules), start: python3 -m uhagatepy
│   │   ├── tests/ tools/        ← unittest, golden test vs UhaGate6, fake_elecon.py
│   │   ├── *.sh / uhatest.py    ← deploy, test window, switch/rollback, tmpfs links
│   │   └── README.md            ← plan, design, test results
│   ├── UHA6/                    ← backup: UhaGate6 (production 2026-11-01 until 09:32, see "UhaGate6" below)
│   │   ├── src/                 ← sources, CMake target UhaGate6, unit + golden tests
│   │   ├── *.sh / uhatest.py    ← deploy, test window, switch/rollback, tmpfs links
│   │   └── README.md            ← Pi findings, design, test results
│   └── UHA5/                    ← previous version, backup (disabled since 2026-11-01)
│       ├── src/                 ← source files (if reorganised on Pi)
│       ├── Main.cpp
│       ├── UHA.h / UHA.cpp      ← main logic + VAR defines
│       ├── rpiserp.h / rpiserp.c ← serial protocol
│       ├── LOG.h / LOG.cpp      ← event log
│       ├── cJSON.h / cJSON.c    ← JSON library
│       └── CMakeLists.txt       ← target: UhaGate5
│   └── service/
│       ├── uhagate4.service     (legacy)
│       └── uhagate5.service     ← current systemd unit
├── BMS/            (standalone BMS monitoring, separate app)
└── WS/             ← web dashboard
    ├── index.html  ← entry point (uses uha.js)
    └── js/
        ├── uha.js  ← ACTIVE: reads uha.json, all 3 BMS packs
        └── bms.js  ← kept as fallback (reads bms.json, BMS1 only)
```

---

## RPISERP Protocol

Serial port: `/dev/ttyUSB0`  
Packet framing: `0x7F 0xAA | len | id_hi id_lo | data(len-2 B, ≤8) | checksum` — `len` = 2 + data length,
checksum = 8-bit sum of all preceding frame bytes (from `0x7F`).

| ID | Direction | Meaning |
|----|-----------|---------|
| `0x221` (`CMD_TM_VAR_VALUE`) | STM32 → RPi | Variable update: 2B var-id + 2B value (int16_t) |
| `0x620` (`CMD_LOG_MSG`) | STM32 → RPi | 8-byte log event (node-id, event-type, data) |
| `0x50` (`CMD_RPI_VAR_VALUE`) | RPi → STM32 | Send a variable value to nodes |
| `0x51` (`CMD_RPI_RTC_SYNC`) | RPi → STM32 | 4 B big-endian local time = unix + 3600 (+3600 in DST), every minute change |
| `0x52` (`CMD_RPI_COMMAND`) | RPi → ELECON | command from the control web: target, cmd id u16 LE, value 4 B LE, seq (UhaGatePy 0.5.0, `CMD_spec.md`) |

A background pthread (`RPISERP_Start`) reads serial continuously. `UHA_ProcessMessage()` drains the buffer in a tight loop in `Main.cpp`.

---

## Variable Array

`UHA.cpp` maintains `short mVars[NUM_OF_VARS]` indexed by `VAR_*` constants in `UHA.h`.  
These IDs **must match** `VARS.h` in `UHA_COMMON` — same ID space shared over CAN/serial.

**UHA5: `NUM_OF_VARS = 400`** (bumped from 350 to cover BMS3 cell IDs up to 381).

---

## BMS Variables

| VAR namespace | VAR IDs (summary) | VAR IDs (cells) | Physical pack |
|---------------|-------------------|-----------------|---------------|
| BMS1 | 20–24 | 180–211 | Workshop 251 Ah — published by ASW_ELECON_D (node 7) |
| BMS2 | 30–34 | 220–251 | House 220 Ah — published by ASW_ELECON (node 4) |
| BMS3 | 35–39 | 350–381 | House 80 Ah — published by ASW_ELECON (node 4) |

All three packs are handled in UHA5 (`UHA.h` + `UHA.cpp`).

---

## JSON Outputs

Written to `/home/pi/Web/` on the Raspberry Pi:

| File | Written by | Content |
|------|-----------|---------|
| `uha.json` | `UHA_CreateUhaJson()` | Flat key-value of all ~400 VAR_* variables |
| `bms.json` | `UHA_CreateBmsJson()` | Legacy format — BMS1 only, kept for fallback |
| `log.txt` | `LOG_InsertMsg()` | Timestamped events from all nodes |

### uha.json format (flat, all VAR_* as keys)
```json
{
  "VAR_SOLAR_POWER_W": 1200,
  "VAR_BAT_SOC": 76,
  "VAR_BAT_VOLTAGE_V10": 532,
  "VAR_BMS1_CELL1_MV": 3305,
  "VAR_BMS2_CELL1_MV": 3300,
  "VAR_BMS3_CELL1_MV": 3295,
  "UnixTime": 1637179541,
  ...
}
```

Unit conventions in uha.json: `_V10` → raw/10 = V, `_A10` → raw/10 = A, `_A100` → raw/100 = A, `_MV` → raw/1000 = V, `_10WH` → raw/100 = kWh.

---

## Main Loop (Main.cpp)

```
UHA_Init()           → open /dev/ttyUSB0, start RX thread
loop (1000ms tick):
    UHA_CreateUhaJson()
    UHA_CreateBmsJson()
    if (60s elapsed): UHA_SendRTC()
    while packets pending: UHA_ProcessMessage()
```

---

## Build & Deploy

Service files are installed to `/lib/systemd/system/` (not `/etc/systemd/system/`).

```bash
# Build on Pi (sources optionally in src/ subfolder)
cd /home/pi/UHA5
cmake src/ && make        # if sources are in src/
# or: cmake . && make     # if sources are flat in UHA5/
# Binary: UhaGate5

# Install and start service
sudo cp uhagate5.service /lib/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable uhagate5
sudo systemctl start uhagate5
sudo systemctl status uhagate5

# Switch from v4 to v5
sudo systemctl stop uhagate4
sudo systemctl disable uhagate4
sudo systemctl start uhagate5
```

---

## UhaGate6 (UHA/UHA6)

Same protocol and outputs as UhaGate5 (`uha.json`/`bms.json` byte-identical, verified by
`src/tests/compare_with_v5.sh` against the UHA5 sources), plus `uha_status.json`
(per-variable age, node last-seen from log messages, link state, counters).
Single-threaded `poll()` loop (no busy-wait), serial reconnect, atomic JSON writes,
journald logging (`journalctl -u uhagate6`). Fixes the UhaGate5 `cJSON_Print` memory leak
(UhaGate5 is OOM-killed every 2–3 days).

- Config: `/home/pi/UHA6/uhagate6.conf` (key = value, same keys as `UhaGate6 --help`).
  Port via `/dev/serial/by-id/...CP2102...`, JSON written to `/dev/shm`.
- tmpfs: `/home/pi/Web/{uha,bms,uha_status}.json` are symlinks to `/dev/shm/...`
  (`tmpfs_links.sh install|remove|status`). UhaGate5 also writes through these links.
  Files in `/dev/shm` must be owned by root (`fs.protected_regular=2` on the Pi).
- Binary `/home/pi/UHA6/UhaGate6`, unit `/lib/systemd/system/uhagate6.service`
  (`Conflicts=uhagate5.service`, `MemoryMax=64M`).

```bash
./UHA/UHA6/deploy.sh                       # PC (Git Bash): copy, build, test, install unit (not enabled)
sudo /home/pi/UHA6/test_window.sh 10       # Pi: v6 for N≤15 min, v5 always restored
sudo /home/pi/UHA6/switch_to_v6.sh         # Pi: production -> v6 (auto-rollback if v6 fails to start)
sudo /home/pi/UHA6/rollback_to_v5.sh       # Pi: production -> v5
```

SSH from the PC: host alias `uharpi` (key `~/.ssh/id_ed25519_uharpi`).

---

## UhaGatePy (UHA/UhaGatePy) — next gateway, Python

In production since 2026-11-01 09:32 (`sudo /home/pi/UhaGatePy/rollback_to_v6.sh` returns to UhaGate6, which stays as backup). Same outputs, plus the **VARS2 tunnel** from
ELECON (`VARS2_spec.md` §7 in the UHA_FW repo): RPISERP packets `0x180..0x18F` carry the 8 data bytes
of a VARS2 CAN frame (var id u16 LE, value 4 B LE float32/int32/uint32 by the YAML type, flags bit0 VALID).
Variables are defined in `UHA_FW/UHA_COMMON/VarDefs/uha_vars.yaml` (copied to the Pi by `deploy.sh`,
not stored in this repo). VARS2 ids equal the old `VAR_*` ids.

- **Since 0.2.0 (2026-11-13) VARS2 only**: old `0x221` packets are ignored (counted as `IgnoredOldPackets`), the
  old-vs-VARS2 comparison is removed. `uha.json`/`bms.json` get the last VARS2 value converted back with
  `round(value * legacy_scale)`, 0 for ids not in the YAML; same keys/format as UhaGate6
  (golden test `tests/test_golden_uhagate6.py` compiles the real UhaGate6 builders and compares).
  UhaGate6 (rollback) reads only `0x221`: no live data once the nodes stop the old format.
- New outputs: `uha2.json` (YAML names, physical units, valid = fresh) and extended `uha_status.json`
  (nodes seen from the tunnel, `Vars2` fresh/stale/invalid/never). VARS2 stream summary in the journal every 10 min.
- Python 3.11 with `python3-serial`, `python3-yaml` (apt). Service `uhagatepy.service` (`Conflicts=` v5/v6).
- `tools/fake_elecon.py` feeds the gateway through a pseudo-terminal (no production port needed).
- Test window `sudo /home/pi/UhaGatePy/test_window.sh 10` stops the production gateway for ≤ 15 min and always restores it.

Frozen-node watch (`node_watch.py`): a node none of whose variables changed for `frozen-after-s` (120 s, adaptive per node) is
reported in the journal (`node X FROZEN`), in `uha_status.json` (`Nodes.<X>.Frozen`) and on `WS/uha-status.html`. Needed because
ELECON re-sends stale values of a dead node as fresh.

**0.3.0 (branch `feature/vars2-logging`, prepared 2026-11-14, not yet in production): VARS2 log into SQLite**
(`db_log.py`, writer thread) at `/var/lib/uhalog/uha_log.db` for the variables with `log_s` / `agg` in the YAML;
config `log-db`, `log-raw-days`, `log-max-mb`, `log-min-free-mb`. Grafana 13 (`https://uha.mkresta.cz/grafana/`)
reads it; config and dashboards in `UHA/Grafana/` (`make_dashboards.py`, `deploy_grafana.sh`, README).
Since 2026-12-11 `/var/lib/uhalog` is its own SD partition `mmcblk0p3` (16 GB, fstab `nofail`, immutable folder under the
mount point), `log-raw-days = 365`, `log-max-mb = 13000`. Backup of the DB before the move on the NAS (`rpi4nas`):
`/srv/dev-disk-by-uuid-ab4b…/martin/uha-backup/db/`. Sizes / forecast: `tasks/reports/db_size_report.md`.
**0.7.0 (2026-12-11):** raw rows committed every 10 min (`log-commit-s`, SD card wear), clean-up vacuum fixed,
`uha_status.json` key `Db` + section "Databáze" on `WS/uha-status.html`, nightly `uha-dbcheck.timer` (`db_check.py`,
quick_check + table sizes -> `/var/lib/uhalog/db_check.json`); backup status read from `/var/lib/uhalog/backup_status.json`
(format in the UhaGatePy README, written by `uha_backup.py`).

**0.6.0 (2026-11-30): loads model** (`loads_model.py`, list + formulas + constants in `UHA/UhaGatePy/loads.yaml`): one list of
loads (power + today's energy, last row "rest" = `LOAD_W` / `CONS_TODAY_WH` - all others) in `uha2.json` `Loads` and in the
DB as virtual variables `LOADS_<KEY>_W` / `_WH` (ids >= 10000). The web Loads page and Grafana (Loads power / per day,
Statistics) only show it.

Known label mismatch: the gateway's old table (`UHA.h`) calls id 49 `VAR_MPPT_ENERGY_TODAY_WH`, the firmware
`VAR_MPPT_TEMP_C` (a temperature). The `uha.json` key keeps the old name for compatibility.

---

## Backup (2026-12-11, `UHA/backup/`)

Nightly restic backup of the Pi (log DB consistent via read lock on an empty WAL, Grafana DB, configuration) to the NAS
`rpi4nas`: `uha-backup.timer` 02:30 on the Pi -> `restic-rest-server` on the NAS (`:8000`, TLS, login, **append-only**:
the Pi cannot delete backups). Thinning out + check only on the NAS (`uha-restic-prune.timer`, Sunday 05:15).
Status in `/var/lib/uhalog/backup_status.json` -> section "Databáze" of `uha-status.html`. Passwords and restore:
`UHA/backup/README.md` (the repository password must also be kept outside Pi and NAS).

## Pi hardening (2026-11-17, `UHA/hardening/`)

SSH key only (`/etc/ssh/sshd_config.d/10-uha-hardening.conf`), nftables host firewall (`/etc/nftables.conf`:
incoming drop, SSH only from the LAN, 80/443 public), `unattended-upgrades` without automatic reboot.
Changing the firewall: always with the 5-min auto-revert from `UHA/hardening/README.md`. A new incoming port
(e.g. a new service reachable from the PC) must be added to `UHA/hardening/nftables.conf`.

---

## Public HTTPS (2026-11-17, `UHA/nginx/`)

`https://uha.mkresta.cz` (dashboard + `/grafana/`) and `https://ctrl.uha.mkresta.cz` (control page, step 3a),
IPv6 only (AAAA → `2a00:1028:83d2:4216::10`), Let's Encrypt cert via `certbot certonly --nginx`
(auto-renew, reloads nginx). Separate site `uha-public`; the LAN site `default` (`http://192.168.1.10/`) is unchanged.

**Control (step 3a, 2026-11-17):** `ctrl.uha.mkresta.cz` requires a client certificate of the own CA (`UHA/ca/`,
CA key in `~/uha-ca` on the PC, never in the repo; only `ca.crt` + `crl.pem` on the Pi). Page `WS/control/` →
`/home/pi/Web/control/`; `/api/` → UhaGatePy 0.5.0 API on `127.0.0.1:8091` (`api.py`, `api-port`), which sends
RPISERP `0x52` (`UHA_FW/UHA_COMMON/VarDefs/CMD_spec.md`) and logs every command (journal + DB table `commands`).
Commands are defined in the YAML section `commands:` (owned by the FW side).

---

## Known Issues

Open problems of the whole UHA system (also gateway / dashboard ones) are kept in the UHA_FW repo: `UHA_FW/UHA_COMMON/KnownIssues/` (index `README.md`).

---

## Web Dashboard (WS/)

Static files served by nginx from `/home/pi/Web/`. `uha.json` is written to the same folder by the C++ app, so no path issues.

**Active script: `js/uha.js`** (reads `uha.json`). `bms.js` kept as fallback.

### Local testing
AJAX does not work over `file://`. Use a local server:
```bash
cd WS/
python -m http.server 8080   # then open http://localhost:8080
```
Put a sample `uha.json` in the `WS/` folder for testing.

### uha.js — data flow
1. AJAX GET `./uha.json` every 3 seconds
2. `UpdateDashboard(resp)` — fills 4 top cards (Solar, Battery, Load, Weather)
3. `UpdateCells(resp)` — fills voltage + temperature tables for all 3 packs
4. `DrawCellChart(getCells(resp, selectedPack))` — redraws bar chart for selected pack

### Key unit conversions in uha.js
| VAR suffix | JS conversion |
|-----------|--------------|
| `_V10` | `/ 10.0` |
| `_A10` | `/ 10.0` |
| `_A100` | `/ 100.0` |
| `_MV` (cell voltages) | `/ 1000.0` |
| `_10WH` (energy today) | `/ 100.0` → kWh |

### Dashboard features
| Section | Content |
|---------|---------|
| Solar card | Power W, charging A, daily kWh, panel voltage |
| Battery card | SOC %, available kWh, voltage, current, today diff kWh |
| Load card | Power W, daily kWh, discharge A |
| Weather card | Temperature (from VAR_BMS2_CELL4_C) |
| Cell voltage chart | Bar chart for selected pack — tabs: BMS1 Workshop 251Ah / BMS2 House 220Ah / BMS3 House 80Ah |
| Cell voltages table | 16 rows × 3 packs (V, 3 decimal places) |
| Cell temperatures table | 16 rows × 3 packs (°C) |

### getCells helper
Builds a 16-element array from flat VAR_* keys:
```javascript
getCells(resp, packNum)  // packNum = 1, 2, or 3
// reads VAR_BMSx_CELLy_MV and VAR_BMSx_CELLy_C
// returns [{VoltageV, TemperatureC}, ...]
```
