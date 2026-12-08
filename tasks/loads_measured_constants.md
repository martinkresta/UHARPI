# Loads model: measured constants (Infrastructure, pack heater, workshop lights)

Repos UHARPI (`UHA/UhaGatePy/loads.yaml`, texts) and UHA_COMMON (`VarDefs/uha_vars.yaml`, two `power_w`).
Lightweight mode, **deploy to production** and check live, short report. Branch `feature/loads-measured` in both.
**Do not touch Martin's uncommitted files** in UHA_COMMON (`KnownIssues/…`, `VarDefs/ENERGY_TOPOLOGY.md`): commit
only what this task changes. No firmware change, nothing to flash.

Source: Martin's measurements 2026-12-01 (Claude Sheet "UHA – měření světel", sheets "Světla" and "Klidová
spotřeba"). Powers from the 48 V side are taken at **53 V** (typical battery voltage: ~53.5 V by day, ~52.5 V at
night).

## 1. `uha_vars.yaml` — workshop lights (24 V, measured at the DC/DC output)

- `ST_LIGHT_SKLEP` `power_w` 24.0 → **17.6** (0.733 A × 24 V)
- `ST_LIGHT_KOLARNA` `power_w` 24.0 → **14.9** (0.621 A × 24 V)

Validator; only `power_w` changes, no id/period → no generator output for the nodes changes; no rebuild.

## 2. `loads.yaml`

- `pack_heater_w: 15` → **21.6** — akupack heater 0.81 A × 24 V = 19.4 W at the 24 V DC/DC output, / 0.9 = 21.6 W from
  the battery (the formula applies no efficiency, so the constant is the battery-side power).
- Row `it` → **Infrastructure** ("Infrastruktura" / "Infrastructure"): the always-on base consumption that keeps the
  internet and the home automation running. Rename the key to `infra` (keep the same DB id 10090 so the logged
  history continues — or, if the id must change with the key, say why) and replace `it_w: 30` by **`infra_w: 31.2`**
  with this comment block (all measured at the 48 V side, × 53 V):
  - house 12 V DC/DC input, lights off: 0.305 A → 16.2 W (CETIN optical converter, both Wi-Fi routers — the
    workshop one via PoE —, switch, PoE adapters, RPi, all control boards on the 12 V branch, converter loss)
  - workshop base: ELECON_D + 12 V and 24 V DC/DC idle: 0.096 A → 5.1 W
  - work desk at night (PC hibernating, monitor supplies on): 0.099 A → 5.2 W
  - TV standby (Odroid N2 + 14 V DC/DC): 0.088 A → 4.7 W
  - total 31.2 W. When the desk or the TV are in use, the extra power goes to "Zbytek".
- Texts: `mon.loads.it` → `mon.loads.infra` (CZ "Infrastruktura", EN "Infrastructure") in `texts.json` /
  `texts_pending.json`; list it in the report for the dictionary.
- Web and Grafana take the row name and order from `loads.yaml` already — check that the renamed row shows up in
  both (web Loads card, Grafana Loads power / Loads per day / Statistics) and that no "IT" label is left.

## Deploy & check

- Deploy the YAML and UhaGatePy (`deploy.sh`, restart, journal clean), regenerate + deploy Grafana if the
  dashboards hold the row names, deploy the web texts.
- Live: Σ loads power = `LOAD_W` (2 samples); the Infrastructure row shows 31.2 W; with the akupack heater on (if it
  happens during the check) its row shows 21.6 W; the "Zbytek" row went down by about the change.
- Report: diff summary, the checks, dictionary keys.
