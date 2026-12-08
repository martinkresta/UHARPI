# Loads model: Axpert losses from a model, not from the Axpert's own battery current

Repo UHARPI (`UHA/UhaGatePy/loads.yaml`, `uhagatepy/loads_model.py` only if the formula language needs it).
Lightweight mode, **deploy to production** and check live, short report. Branch `feature/axpert-loss-model`.
No firmware change.

## Why (measurements 2026-12-01 and 2026-12-04, Claude Sheet "UHA – měření světel", sheets "Axpert", "Kontroly")

- The Axpert reports its battery current about **3 % too low** (clamp 76.3 A vs Axpert 74 A at 3.8 kW AC; 75 vs
  73 A on 12-01). That is almost exactly its own loss, so today's row "Axpert part of invloss =
  `AXPERT_LOAD_W − POW_AXPERT_W`" comes out ≈ 0 at night and jumps around by day (1 A steps ≈ 50 W, 2 s refresh).
- Night measurement, PV = 0 (battery → AC), DC input by clamp vs AC meter:

| AC [W] | DC in [W] | loss [W] |
|---|---|---|
| 0 (AC breaker off) | 62 | 62 |
| 1250 | 1297 | 47 |
| 1936 | 1995 | 59 |
| 2960 | 3050 | 90 |
| 3765 | 3922 | 157 |
| 5113 | 5289 | 176 |

  Datasheet: inverter efficiency 90–93 %, self-consumption < 70 W. The clamp accuracy (±2–3 % at ~100 A) is of the
  same order as the loss, so the parameters are provisional — Martin will cross-check (LVDC disconnected, BMS1 as the
  reference). Keep them as constants that are easy to change.
- BMS1 current checked: clamp 13.7 A = monitoring 13.7 A. LVDC estimate: clamp 11.5 A vs estimate 12–13 A — fine.

## Change

In `loads.yaml`, the Axpert part of row 14 (`invloss`):

- Old: `AXPERT_LOAD_W − POW_AXPERT_W`.
- New: `axpert_idle_w × on(ST_AC_AXPERT) + axpert_load_k × POW_AXPERT_W`
  with constants `axpert_idle_w: 60` and `axpert_load_k: 0.025` (comment: "night measurement 2026-12-04, battery →
  AC, clamp; provisional; datasheet says 90–93 % and < 70 W"). `on()` as for the other inverters (any
  InverterState item except Off).
- This covers the battery → AC path only. The **MPPT / DC-DC part by day (PV → 400 V → AC or → battery) is not
  modelled yet** — it stays in "Zbytek" until Martin measures it by day. Say so in the comment and in the panel
  description of the inverter-losses row if there is one.
- The other inverters (300 W, 3 kW, 5 kW, Victron) stay as they are.
- `AXPERT_LOAD_W` is no longer used by the model — leave the variable itself (still logged, still on the web Axpert
  block); in the web Axpert block, if it shows "losses today" computed from the Axpert's own current, label it
  "podle Axpertu" so it is not taken for the model value, or drop that line — say which.

## Deploy & check

- Deploy UhaGatePy (`deploy.sh`, restart allowed for this task, journal clean); Grafana / web need no change unless
  they hard-code the formula (check).
- Live: at night with the Axpert AC on and little load, the inverter-losses row shows ≥ 60 W from the Axpert part;
  Σ loads = `LOAD_W` still holds (2 samples); "Zbytek" moved by about the change.
- Report: diff, the checks with numbers.
