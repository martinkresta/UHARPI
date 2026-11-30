# Loads model in UhaGatePy: one list of loads, power + today's energy, same on the web and in Grafana

Repo UHARPI (UhaGatePy, Grafana generator, `WS/`); read UHA_FW `UHA_COMMON/VarDefs/uha_vars.yaml` and
`UHA_COMMON/VarDefs/ENERGY_TOPOLOGY.md`. Lightweight mode: implement, **deploy to production** (UhaGatePy, Grafana,
web) and check live, short report. Branch `feature/loads-model`. No firmware change.

## Goal (Martin)

- **One list of loads** ("Spotřebiče" / "Loads", no AC/DC split, no "circuits"), the same everywhere: the web card
  with power now and today's energy, and Grafana (Loads power, Loads per day, Statistics).
- **The sum of the loads always equals the measured total consumption** (`LOAD_W`, today `CONS_TODAY_WH`) — the
  last row "Zbytek" (remainder) makes it so.
- Inverters are a separate view (load, overload) and are **never** part of the sum.
- The model is computed **once**, in UhaGatePy; the web and Grafana only show its results.

## 1. `UHA/UhaGatePy/loads.yaml` (new, deployed with UhaGatePy)

The list in display order, each load with a key, the formula for its power, the source of today's energy, and the
constants — the only place to change a number later. Text keys for names (`mon.loads.<key>`, CZ/EN in
`texts_pending.json`). Content:

| # | key | CZ / EN | Power now [W] | Today [Wh] |
|---|---|---|---|---|
| 1 | fridge | Lednice / Fridge | `POW_FRIDGE_W` | `CONS_FRIDGE_WH` |
| 2 | techroom | Technická místnost / Technical room | `POW_TECHM_W` | `CONS_TECHM_WH` |
| 3 | kitchen | Kuchyně / Kitchen | `POW_KITCHEN_W` | `CONS_KITCHEN_WH` |
| 4 | washer | Pračka / Washing machine | `POW_WASCHMACHINE_W` | `CONS_WASCHMACHINE_WH` |
| 5 | sockets | Zásuvky / Sockets | `POW_AC5KW_W + POW_AC3KW_W − POW_KITCHEN_W − POW_WASCHMACHINE_W` | same with the `CONS_*` counters |
| 6 | waterheater | Ohřev vody / Water heater | `EL_HEATER_CURRENT_A × STRG1_VOLTAGE_V` | `EL_HEATER_CONS_WH` |
| 7 | lights | Světla / Lights | Σ lights `ST_LIGHT_*` % / 100 × `power_w` (uha_vars.yaml) / `dcdc_eff` | integrated |
| 8 | recu | Rekuperace / Recuperation | P_fan(`RECU_FAN_F`) + P_fan(`RECU_FAN_WASTE`), P_fan(p) = 2.38 + 69.7 × (p/100)^2.54, P_fan(0) = 0 | integrated |
| 9 | it | IT / IT | constant `it_w` = **30** (always) | integrated |
| 10 | workshop | Dílna / Workshop | `POW_AXPERT_W − POW_EVSE_W` | `CONS_AXPERT_WH − CONS_EVSE_WH` |
| 11 | evse | Nabíječka auta / EV charger | `POW_EVSE_W` | `CONS_EVSE_WH` |
| 12 | aircon | Klimatizace dílna / Workshop air conditioner | `POW_WS_HEATING_W` | `CONS_WS_HEATING_WH` |
| 13 | packheater | Ohřev akupacku / Pack heater | `pack_heater_w` = **15** × `ST_AKUPACK_HEATER` | integrated |
| 14 | invloss | Ztráty měničů / Inverter losses | see below | integrated |
| 15 | rest | Zbytek / Rest | `LOAD_W` − rows 1–14 | `CONS_TODAY_WH` − rows 1–14 |

Constants: `dcdc_eff: 0.90`, `inv_eff: 0.90`, `it_w: 30`, `pack_heater_w: 15`, inverter idle powers
`AC300: 10`, `AC3KW: 50`, `AC5KW: 70`, `VICTRON: 25` (W, Martin's first estimates — he will measure more exactly).

**Inverter losses (row 14)** = Axpert + the other four:
- Axpert: from its reported currents, as today: `AXPERT_LOAD_W − POW_AXPERT_W` (DC input − AC output). No idle floor.
- 300 W / 3 kW / 5 kW / Victron: `idle_w × on + (1 / inv_eff − 1) × AC power`, where `on` = its state
  (`ST_AC_300W`, `ST_AC_3KW`, `ST_AC_5KW`, `ST_AC_VICTRON`, enum InverterState: on = any item except Off) and AC power
  = `POW_AC300_W`, `POW_AC3KW_W`, `POW_AC5KW_W`, `POW_WS_HEATING_W` (the Victron has no own meter yet).

Today's energy: rows with counters use the node counters (exact, they match the total's counters); the others are
integrated by UhaGatePy every second from their power. So "Zbytek" today closes the sum exactly.

## 2. UhaGatePy module `loads_model.py`

- Simple and readable (Martin is not fluent in Python), comments where it matters.
- Every second: evaluate the powers from the newest values. An input that is invalid/missing makes that load
  invalid: shown as "–", counted as 0 in the sum (the rest absorbs it). No clamping (the rest may go briefly negative
  while S0 meters lag — accepted).
- Integrate the "integrated" rows into per-day Wh, reset at **local midnight**. Keep them across a restart of the
  gateway: save to a small state file every minute, load it at start if it is from the same local day.
- Publish:
  - `uha2.json`: a new section `Loads` — for each load `{key, power_w, today_wh, valid}` in list order, plus the
    totals; the web reads only this.
  - DB: log each load as a virtual variable — power (avg, every 10 s) and today's energy (`agg: delta`, every 60 s)
    — so Grafana can use the existing helpers. Use an id range that cannot collide with the YAML (e.g. ≥ 10000) or a
    separate table — your choice, explain it in the report and in the UhaGatePy README.
- Journal: one line at start (list loaded, constants), no per-second logging.

## 3. Web — Loads page

- **Top card "Spotřebiče" / "Loads"**: the list from `uha2.json` `Loads`: name, power now, today kWh, share of today
  in %, and a total row (= `LOAD_W` / `CONS_TODAY_WH`). Optional small bar per row (today), consumption red.
- Below: the Axpert block, then **the inverters card at the bottom** (load %, rated power; not summed).
- Remove the old circuits table and the duplicate "Topení dílna" row; the Victron stays in the inverters card.
- Texts via `texts.json`; new keys to `texts_pending.json` and the report.

## 4. Grafana

- "Loads power" (stacked) and "Loads per day" (stacked bars), Statistics (period table, monthly stack): **the same
  15 rows in the same order and colors**, from the logged virtual variables. The stack top equals the total.
- Remove the old SQL-side category computations (lights, recu, losses, workshop, other). The breakdown starts with
  the deployment; older days are not recomputed (say so in the panel description).
- Inverter panels stay separate.

## Deploy & check (production)

- Deploy UhaGatePy (`deploy.sh`, restart, journal clean), Grafana (`deploy_grafana.sh`), web (backup, copy, version
  query bump). UhaGatePy must keep running if `loads.yaml` is missing or broken: log the error, publish no `Loads`.
- Live checks: Σ loads power = `LOAD_W` (show 3 samples); after ≥ 15 min Σ today = `CONS_TODAY_WH`; switch one light
  via ctrl and see Lights move (back to the previous state after); restart UhaGatePy and see the integrated rows keep
  their today values.
- Report: what changed, the checks with numbers, where the constants live, new dictionary keys.
