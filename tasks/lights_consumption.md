# Lights and recuperation consumption: measured powers, "Lights" and "Recuperation" categories in Grafana and on the web

Repos UHA_COMMON (YAML only) and UHARPI (UhaGatePy YAML reader, Grafana generator, `WS/`). Lightweight mode, short
report. Branch `feature/lights-consumption` in both. No firmware change, no node flashing.
Reference: UHA_FW `UHA_COMMON/VarDefs/ENERGY_TOPOLOGY.md` (consumption breakdown rules: the breakdown adds up to
the consumption, inverters are never mixed in).

## 1. YAML — measured light powers (Martin, 2026-11-30)

Set `power_w` of the light states to the **power of the light at 100 %** (measured at the DC/DC output, 12.2 V for
the 12 V lights, 24 V for the workshop lights; it already includes the wiring and fuse losses). Update the YAML
header comment of `power_w`: "power of the light at 100 % in W, measured; used by Grafana/web for the lights
consumption".

| State | power_w |
|---|---|
| ST_LIGHT_LOFT_WEST | 22.2 |
| ST_LIGHT_LOFT_EAST_1 | 17.6 |
| ST_LIGHT_LOFT_EAST_2 | 18.3 |
| ST_LIGHT_BEDROOM_SOUTH | 7.6 |
| ST_LIGHT_BEDROOM_NORTH | 8.9 |
| ST_LIGHT_BATHROOM | 17.1 |
| ST_LIGHT_STAIRS | 0 (output disconnected) |
| ST_LIGHT_STAIR_STEPS | 25.6 |
| ST_LIGHT_HALLWAY | 20.3 |
| ST_LIGHT_LIVING_ROOM | 8.5 |
| ST_LIGHT_DINING_ROOM | 7.2 |
| ST_LIGHT_KITCHEN | 10.2 |
| ST_LIGHT_WASHBASIN | 8.0 |
| ST_LIGHT_KITCHEN_COUNTER | 30.5 |
| ST_LIGHT_SKLEP | 24.0 |
| ST_LIGHT_KOLARNA | 24.0 |
| ST_LIGHT_EXTERIOR_WS | 0 (photocell-switched, not counted) |
| ST_LIGHT_EXTERIOR_HOUSE | 0 (photocell-switched, not counted) |

Run the validator. Deploy the YAML to the Pi the UhaGatePy `deploy.sh` way (only `power_w` and a comment change —
no id/period change, so no node needs a new table and nothing needs flashing).

Note: the stairs names were swapped in IOBOARD_U FW (`ASW_IOBOARD_U/tasks/ioboard_u_stairs_names.md`); events before
that FW was flashed have STAIRS / STAIR_STEPS swapped — accepted, do not correct history.

## 2. One place for the parameters

In the Grafana generator and in `WS/js/uha-common.js` (one shared definition each, no copies): light power from the
YAML `power_w` (UhaGatePy `vars_def` must read `power_w`; expose it in `uha2.json` per variable if the web needs it
— or generate a small json with the light powers, your choice, say which), and **DC/DC efficiency 0.90** (one
constant, both the 12 V and the 24 V converter). Energy from the battery = Σ (on-time × brightness % / 100 ×
power_w) / 0.90. Lights with `power_w` 0 are left out.

## 3. Grafana

- **UHA Energy, "Loads per day"**: new category **Lights** (from the state events: per local day the time-weighted
  brightness × power_w / 0.90). "Other" shrinks by it (it stays the remainder, so the stack still equals the
  consumption bar — check 3 days in the report).
- **UHA Energy, "Loads power"**: Lights as a series (time-weighted brightness × power / 0.90 per bucket); "Other"
  = load − all categories incl. lights.
- **UHA Statistics**: Lights in the period breakdown table and in the monthly stack (same category list — it is one
  list in the generator already; just add Lights there).
- **UHA States**:
  - Lights timeline and "Light on-time per day": **leave out the photocell-switched exterior lights**
    (`ST_LIGHT_EXTERIOR_HOUSE`, `ST_LIGHT_EXTERIOR_WS`) from every states panel, and the disconnected
    `ST_LIGHT_STAIRS`.
  - **Put `ST_LIGHT_STAIR_STEPS` back** into the on-time chart (it was excluded while the names were swapped).
  - One exclusion list in the generator, used by all panels.
  - New panel next to the on-time chart: **Light energy per day** (kWh, stacked by light, from the battery, i.e.
    with the 0.90).

## 4. Web (`WS/`)

- **Loads page**: a "Lights" row with the current power from the battery (Σ state % × power_w / 0.90 of the lights
  that are on) and today's energy is not available on the web (no history) — show power only, say so in the note.
- **Energy scheme / Home**: no change.
- Texts via `texts.json`; new `mon.*` keys into `texts_pending.json` and into the report.

## 5. Recuperation fans (same approach, in the same task)

The RECU fans are 48 V BLDC fans on the house DC bus, not measured. Martin measured earlier (battery 53.1 V, both
fans at the same PWM, total current of both fans):

| PWM % | 10 | 15 | 20 | 25 | 30 | 35 | 40 | 45 | 50 | 55 | 60 | 65 | 70 | 75 | 80 | 85 | 90 | 95 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Both fans [mA] | 81 | 102 | 145 | 178 | 228 | 290 | 355 | 435 | 530 | 648 | 790 | 950 | 1130 | 1350 | 1590 | 1870 | 2200 | 2300 |

- Use a **formula** fitted to the table (no lookup table): power of one fan at PWM p (0–100 %)
  `P_fan(p) = 2.38 + 69.7 × (p / 100)^2.54` W, and `P_fan(0) = 0` (fan stopped). The two fans are identical, so
  P = P_fan(`RECU_FAN_F`) + P_fan(`RECU_FAN_WASTE`). Fit error vs the table: under ~1 W up to 60 %, a few W at the top.
  Directly from the 48 V bus, no DC/DC efficiency. The RECU electronics are not included (not measured).
- Constants in one place each (Grafana generator, `uha-common.js`) with a comment where they come from (Martin's
  measurement at 53.1 V, both fans at the same PWM).
- `RECU_FAN_F` / `RECU_FAN_WASTE` are logged every 60 s (avg) — good enough for energy: per 15 min / day integrate
  P(avg %). (Exact would be avg of P, not P of avg; accepted.)
- New category **Recuperation** everywhere Lights is added: Loads per day, Loads power, Statistics (period table,
  monthly stack), web Loads page (current power). "Other" shrinks by it.
- Check: both fans at 30 % → 11.3 W, 50 % → 28.8 W, 80 % → 83.9 W (formula; the table says 12.1 / 28.1 / 84.4 W).

## Check

- Validator OK, YAML deployed, UhaGatePy restarted cleanly (journal).
- Grafana: 24 h / 7 d / 30 d without errors; Loads per day stack = Consumption for 3 days (numbers in the report);
  Lights energy for one day checked by hand from the events of 2–3 lights.
- Recuperation: the formula check values of part 5, and one day's Recuperation energy against the logged fan %
  (rough hand check); the Loads per day stack still equals Consumption with both new categories.
- Web Loads page shows the lights power; switch one light via ctrl and see it move (lights only, back to the
  previous state after).
- Report: what changed, the 3-day sum check, the hand check, new dictionary keys.
