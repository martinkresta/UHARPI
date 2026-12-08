# Monitoring GUI: compact pages, energy scheme text, Loads card order

Repo UHARPI, web only (`WS/`). **Layout and text only — no change to functions, formulas or computed values.**
Branch `feature/gui-compact` from what runs on the Pi (`feature/axpert-loss-model`). Lightweight mode, deploy the web
(`WS/`) to the Pi and check it live (desktop and phone width ~400 px, Czech and English), short report at the end.

## 1. Energy scheme (`uha-energy-scheme.html`)

- Smaller font for the texts in the boxes; in English the texts overflow the boxes now. Check both languages: no text
  may leave its box.
- Do not repeat HOUSE / WORKSHOP inside the boxes (box titles like "PV house", "Load workshop"): the column headings
  already say it. Box titles become just the kind (Production / Storage / Consumption, from the dictionary).
- Production and consumption boxes show the same items: **current power + today's energy**. The consumption box has
  only the power now. Today's energy for it: see "Open point" below.
- Boxes may be taller where needed.

## 2. All monitoring pages (`uha.html` and the other `uha-*.html`)

- Remove the page title and the description at the top (`U.pageHead` title + sub). Martin sees what is on the page.
- Navigation links (Solar, Storage, …): keep, but compact (one short row, small buttons, no extra vertical space).
- Goal: as much data as possible visible without scrolling. Explanatory notes at the bottom of the pages stay.
- Keep the hamburger menu and the rest of the page frame as they are.

## 3. Loads page (`uha-loads.html`)

- Move the Axpert card (`mon.energy.axpert`) to the very end of the page, after all other cards.

## Open point — today's energy in the consumption box

The scheme's consumption power is link-corrected (`load()`), but the existing daily values `LLOAD1_CONS_WH` /
`LLOAD2_CONS_WH` are **not** corrected for the LVDC link (comment in the code), so they would not match the power
shown. A correct per-side daily value would be a new calculation, which this task must not add.
→ **Martin's decision (2026-12-08): show `LLOAD1_CONS_WH` / `LLOAD2_CONS_WH` as they are** (local balance; over the
day they can differ by the energy that flowed through the LVDC link). Same layout as the production box
("Today …"). No new calculation.

## Rules

- No change to formulas, `loads.yaml`, UhaGatePy, Grafana or firmware. Dictionary texts only via
  `WS/i18n/texts_pending.json` (+ regenerate `texts.json`), as before.
- Pi: only copy the web files (as the previous web deploys); no restart, no installs, nginx untouched.
- Bump the `uha-common.js?v=` cache tag on all pages if `uha-common.js` or CSS changes.
- Commit on the branch, do not merge to main. Never overwrite Martin's uncommitted files.

## Report (fill in)

- What changed per point, files, screenshots or notes for phone width, anything that did not fit without scrolling:
