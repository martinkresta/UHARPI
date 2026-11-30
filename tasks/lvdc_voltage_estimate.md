# LVDC link estimate from the voltage difference (2026-11-30)

Branch `feature/lvdc-voltage` (from `feature/lights-consumption`, which is what runs on the Pi). Deployed: web
(`WS/`) and Grafana (`energy.json`). Agreed with Martin; clamp-meter check of the link current planned for 2026-12-01.

## Why

"Spotřeba dílna" on the energy scheme jumped 30-200 W every second. Workshop load = `LPV2 − STRG2 + P_link` with
`P_link = (BMS1_CURRENT_A − AXPERT_BAT_CURRENT_A) × U2 + Victron / 0.9`: the BMS current cancels out, so the load was
`AXPERT_SOLAR_W − AXPERT_BAT_CURRENT_A × U + Victron / 0.9`. The Axpert battery current comes in **whole amps** and
toggled 0 / 1 / 2 A (sd 0.82 A ≈ 44 W) while the BMS showed a steady ~1 A. House load got the same noise (− P_link).
The faster Axpert polling (UHA_FW `feature/energy-1s`) made it more visible.

## New estimate

```
I_link = (STRG1_VOLTAGE_V − STRG2_VOLTAGE_V − 0.0161 + 0.0045·BMS2_CURRENT_A + 0.0029·BMS3_CURRENT_A
          − 0.0007·BMS1_CURRENT_A) / 0.0381        [A, + = house -> workshop]
P_link = I_link × U2 (workshop end; house end × U1 for the house load)
```

- Least squares on 15 days of minute means from the log DB (2026-11-15..30, 21 120 minutes, 1 292 with |I| > 10 A),
  reference = the old balance formula (minute means, the Axpert 1 A steps average out):
  `dU = R·I_link + r220·I220 + r80·I80 + rWs·Iws + offset`.
  - **R_link = 0.0381 Ω** (0.0383 with |I| > 10 A only). Cable alone 0.028 Ω; ENERGY_TOPOLOGY.md said ~0.05.
  - offset 16 mV = calibration difference of the two BMS (≈ 0.4 A); drifts ±0.5 A between days.
  - pack terms: BMS measure at the pack, not at the bus (r220 4.5 mΩ, r80 2.9 mΩ, rWs 0.7 mΩ).
  - residual vs the old formula: sd 1.4 A (night 0.7 A, sunny hours ~2 A). Which one is off by day is unknown
    → clamp meter.
- Voltage resolution (FW): house BMS (`UHA_COMMON/Src/BMS.c`) total 5 mV, workshop JK-BMS (`JKBMS.c`, reg 0x83)
  10 mV → quantisation ≤ ±0.2 A (≈ ±10 W). Cell sums not used: house cells 5 mV and one cell per frame (mixed in
  time), workshop cells 1 mV would gain only a few W.
- Validity: BMS2 (220 Ah) invalid → no estimate (`STRG1_VOLTAGE_V` is that BMS's voltage and freezes, KI-004;
  ~5 % of the time). BMS3 (80 Ah) invalid → its term 0 (< ~1.5 A error; ~3 %).
- The Victron term is gone: the workshop load now contains everything on the workshop bus (Axpert incl. losses,
  Victron, DC lights, pack heater).

## Changed

- `WS/js/uha-common.js`: `U.LVDC` constants, `U.LVDC_NAMES`, `U.lvdcA`, `U.lvdcW(U, side)`.
- `WS/uha-energy-scheme.html`: load per side uses the power at its own end. All pages `uha-common.js?v=20261130c`.
- `WS/i18n/texts_pending.json` (+ regenerated `texts.json`): `mon.scheme.energy_note`, `mon.storage.lvdcnote`.
- `UHA/Grafana/make_dashboards.py` (+ `dashboards/energy.json`): "Storages power" → "LVDC link ≈" same formula
  (`COALESCE` for BMS3).

## Next

- 2026-12-01 Martin measures the link current with a clamp meter (2-3 points, ideally 10-20 A by day) → adjust
  `R` / `OFF_V` in both places (`U.LVDC`, `LVDC_A`).
- If the offset drifts a lot: re-fit periodically, or measure the link current (shunt) for good.
