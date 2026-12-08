"""Loads model (loads_model.py): formulas, rest, integration, midnight, state file, broken files, DB day counters."""
import os
import tempfile
import time
import unittest

from uhagatepy import config, loads_model, vars_def
from uhagatepy.db_log import DbLog
from uhagatepy.store import Reading

from .helpers import REAL_YAML

VARS = """
nodes: {ELECON: 4, IOBOARD_U: 2, RPI: 15}
defaults: {type: float, timeout_ms: auto, on_can: true}
enums:
  InverterState: {0: 'Off', 1: 'On', 3: KeepOn}
groups:
  Meters:
    producer: ELECON
    vars:
      - {id: 15, name: CONS_TODAY_WH, unit: Wh, period_ms: 3000}
      - {id: 17, name: LOAD_W, unit: W, period_ms: 1000}
      - {id: 60, name: CONS_A_WH, unit: Wh, period_ms: 3000}
      - {id: 61, name: CONS_B_WH, unit: Wh, period_ms: 3000}
      - {id: 70, name: POW_A_W, unit: W, period_ms: 1000}
      - {id: 71, name: POW_B_W, unit: W, period_ms: 1000}
      - {id: 72, name: FAN_PCT, unit: '%', period_ms: 1000}
  States:
    producer: IOBOARD_U
    vars:
      - {id: 400, name: ST_LIGHT_1, type: uint32, unit: '%', power_w: 18, period_ms: 20000, agg: event}
      - {id: 401, name: ST_LIGHT_2, type: uint32, unit: '%', power_w: 9, period_ms: 20000, agg: event}
      - {id: 402, name: ST_LIGHT_OUT, type: uint32, unit: '%', power_w: 0, period_ms: 20000, agg: event}
      - {id: 410, name: ST_INV, type: enum, enum: InverterState, period_ms: 20000, agg: event}
"""

LOADS = """
constants: {dcdc_eff: 0.9, inv_eff: 0.9, idle_w: 10, it_w: 30, fan_a: 2.38, fan_b: 69.7, fan_c: 2.54}
total: {power: LOAD_W, today: CONS_TODAY_WH}
loads:
  - {key: a, id: 10010, color: '#111111', power: POW_A_W, today: CONS_A_WH}
  - {key: amb, id: 10020, power: POW_A_W - POW_B_W, today: CONS_A_WH - CONS_B_WH}
  - {key: lights, id: 10030, power: lights(), today: integrate}
  - {key: fan, id: 10040, power: fan(FAN_PCT), today: integrate}
  - {key: it, id: 10050, power: it_w, today: integrate}
  - {key: inv, id: 10060, power: "idle_w * on(ST_INV) + (1 / inv_eff - 1) * POW_B_W", today: integrate}
  - {key: rest, id: 10070, power: rest, today: rest}
"""


class FakeStore:
    """Store.reading() over a plain dict: name -> value (None = invalid)."""

    def __init__(self, values):
        self.values = values

    def reading(self, definition, mono):
        x = self.values.get(definition.name)
        return Reading(x, x is not None, 0.0, None)


def local_midnight(days_from_now=1):
    t = time.localtime(time.time() + 86400 * days_from_now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


class LoadsModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vars_path = self._write("v.yaml", VARS)
        self.defs = vars_def.load(self.vars_path)
        self.loads_path = self._write("loads.yaml", LOADS)
        self.state = os.path.join(self.tmp.name, "state.json")
        self.values = {"LOAD_W": 500.0, "CONS_TODAY_WH": 3000.0, "POW_A_W": 100.0, "POW_B_W": 40.0,
                       "CONS_A_WH": 800.0, "CONS_B_WH": 300.0, "FAN_PCT": 50.0, "ST_LIGHT_1": 100,
                       "ST_LIGHT_2": 50, "ST_LIGHT_OUT": 100, "ST_INV": 3}

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def _model(self, loads_text=None, state=None):
        path = self.loads_path if loads_text is None else self._write("other.yaml", loads_text)
        return loads_model.create(path, self.state if state is None else state, self.defs)

    def _by_key(self, model):
        return {x["key"]: x for x in model.as_json()["items"]}

    def test_powers_and_rest_close_the_sum(self):
        m = self._model()
        m.tick(FakeStore(self.values), 100.0, time.time())
        items = self._by_key(m)
        fan = 2.38 + 69.7 * 0.5 ** 2.54
        self.assertEqual(items["a"]["power_w"], 100.0)
        self.assertEqual(items["amb"]["power_w"], 60.0)
        self.assertAlmostEqual(items["lights"]["power_w"], round((18 + 4.5) / 0.9, 1))   # ST_LIGHT_OUT (0 W) not counted
        self.assertAlmostEqual(items["fan"]["power_w"], round(fan, 1))
        self.assertEqual(items["it"]["power_w"], 30.0)
        self.assertAlmostEqual(items["inv"]["power_w"], round(10 + 40 / 9, 1))
        self.assertEqual(items["amb"]["today_wh"], 500.0)
        powers = [x.power_w for x in m.loads]
        self.assertAlmostEqual(sum(powers), 500.0)                   # rest closes the sum exactly
        self.assertAlmostEqual(sum(x.today_wh for x in m.loads), 3000.0)
        self.assertEqual(m.as_json()["total"], {"power_w": 500.0, "today_wh": 3000.0, "valid": True})
        self.assertEqual([x["key"] for x in m.as_json()["items"]], ["a", "amb", "lights", "fan", "it", "inv", "rest"])
        self.assertEqual(items["a"]["color"], "#111111")

    def test_interp(self):
        m = self._model()
        f = loads_model.Formula("interp(POW_A_W, 0, 0, 20, 40, 100, 80)", m, "test")
        for x, want in [(-5, 0), (0, 0), (10, 20), (20, 40), (60, 60), (100, 80), (200, 130)]:   # above: last slope
            self.assertAlmostEqual(f.value(lambda n: x), want)
        self.assertIsNone(f.value(lambda n: None))                              # invalid input -> invalid

    def test_inverter_off_and_fan_stopped(self):
        self.values.update(ST_INV=0, FAN_PCT=0.0)
        m = self._model()
        m.tick(FakeStore(self.values), 100.0, time.time())
        items = self._by_key(m)
        self.assertAlmostEqual(items["inv"]["power_w"], round(40 / 9, 1))
        self.assertEqual(items["fan"]["power_w"], 0.0)

    def test_invalid_input_makes_the_load_invalid_and_rest_absorbs_it(self):
        self.values["ST_LIGHT_2"] = None
        self.values["CONS_B_WH"] = None
        m = self._model()
        m.tick(FakeStore(self.values), 100.0, time.time())
        items = self._by_key(m)
        self.assertIsNone(items["lights"]["power_w"])
        self.assertFalse(items["lights"]["valid"])
        self.assertEqual(items["amb"]["power_w"], 60.0)
        self.assertIsNone(items["amb"]["today_wh"])
        self.assertAlmostEqual(sum(x.power_w or 0 for x in m.loads), 500.0)
        self.assertAlmostEqual(sum(x.today_wh or 0 for x in m.loads), 3000.0)
        # total invalid: rest invalid too
        self.values["LOAD_W"] = None
        m.tick(FakeStore(self.values), 101.0, time.time())
        self.assertIsNone(self._by_key(m)["rest"]["power_w"])
        self.assertFalse(m.as_json()["total"]["valid"])

    def test_integration_midnight_and_state_file(self):
        midnight = local_midnight()
        m = self._model()
        store = FakeStore(self.values)
        start = midnight - 3600
        for s in range(3601):                       # one hour before midnight, a tick every second
            m.tick(store, 1000.0 + s, start + s - 0.5)
        self.assertAlmostEqual(m.integrated["it"], 30.0, places=6)          # 30 W x 1 h
        self.assertAlmostEqual(self._by_key(m)["it"]["today_wh"], 30.0)
        m.tick(store, 1000.0 + 3601, midnight + 0.5)                        # new local day: reset
        self.assertAlmostEqual(m.integrated["it"], 30.0 / 3600, places=6)
        for s in range(2, 601):
            m.tick(store, 1000.0 + 3600 + s, midnight + s - 0.5)
        self.assertAlmostEqual(m.integrated["it"], 5.0, places=6)           # 10 min after midnight
        # a gap is counted as at most MAX_STEP_S
        m.tick(store, 1000.0 + 3600 + 700, midnight + 700)
        self.assertAlmostEqual(m.integrated["it"], 5.0 + 30 * loads_model.MAX_STEP_S / 3600, places=6)

    def test_state_survives_a_restart_on_the_same_day_only(self):
        m = self._model()
        store = FakeStore(self.values)
        for s in range(121):
            m.tick(store, 50.0 + s, time.time())
        m.save_state()
        it_wh = m.integrated["it"]
        self.assertAlmostEqual(it_wh, 1.0, places=6)                      # 30 W x 120 s
        again = self._model()
        self.assertAlmostEqual(again.integrated["it"], it_wh)
        again.tick(store, 10.0, time.time())                               # first tick after the start: step 0
        self.assertAlmostEqual(self._by_key(again)["it"]["today_wh"], round(it_wh, 1))
        with open(self.state, encoding="utf-8") as f:
            text = f.read()
        with open(self.state, "w", encoding="utf-8") as f:
            f.write(text.replace(time.strftime("%Y-%m-%d"), "2001-01-01"))
        self.assertEqual(self._model().integrated, {})
        with open(self.state, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(self._model().integrated, {})

    def test_broken_or_missing_file_gives_no_model(self):
        bad = [
            LOADS.replace("POW_A_W, today: CONS_A_WH}", "POW_X_W, today: CONS_A_WH}"),        # unknown variable
            LOADS.replace("power: it_w,", "power: it_w +,"),                                  # syntax
            LOADS.replace("power: it_w,", "power: __import__(1),"),                           # not allowed
            LOADS.replace("power: it_w,", "power: fan(),"),                                   # wrong arguments
            LOADS.replace("power: it_w,", "power: interp(POW_A_W, 0, 0),"),                   # one point only
            LOADS.replace("power: it_w,", "power: interp(POW_A_W, 0, 0, 0, 5),"),              # x not increasing
            LOADS.replace("power: it_w,", "power: interp(POW_A_W, 0, 0, it_w, 5),"),           # point not a number
            LOADS.replace("id: 10020", "id: 10011"),                                          # id clash (10010 + 1)
            LOADS.replace("id: 10020", "id: 20"),                                             # below 10000
            LOADS.replace("key: amb", "key: a"),                                              # key twice
            LOADS.replace("power: rest, today: rest", "power: rest, today: integrate"),
            LOADS.replace("dcdc_eff: 0.9, ", ""),                                             # constant missing
            "loads: []",
            "{not yaml",
        ]
        for text in bad:
            with self.subTest(text=text[-80:]), self.assertLogs("uhagatepy", "ERROR"):
                self.assertIsNone(self._model(text))
        with self.assertLogs("uhagatepy", "ERROR"):
            self.assertIsNone(loads_model.create(os.path.join(self.tmp.name, "missing.yaml"), "", self.defs))
        self.assertIsNone(loads_model.create("", "", self.defs))                             # off

    def test_db_vars_and_values(self):
        m = self._model()
        names = [(v.id, v.name, v.log_s, v.agg, v.daily_reset) for v in m.db_vars()]
        self.assertEqual(names[:2], [(10010, "LOADS_A_W", 10, "avg", False), (10011, "LOADS_A_WH", 60, "delta", True)])
        self.values["POW_A_W"] = None
        m.tick(FakeStore(self.values), 1.0, time.time())
        values = dict((i, (v, ok)) for i, v, ok in m.db_values())
        self.assertEqual(values[10010], (0.0, False))
        self.assertEqual(values[10011], (800.0, True))


class DbDayCounterTest(unittest.TestCase):
    """db_log: a virtual day counter starts from 0 at local midnight (and at its very first value)."""

    def test_increments_add_up_to_each_day(self):
        d = loads_model.DbVar(10011, "LOADS_A_WH", "Wh", 60, "delta", daily_reset=True)
        db = DbLog(config.Config(), vars_def.VarsFile(1, "x", {}, {}, {}, {}), [d])
        midnight = int(local_midnight())
        deltas = []
        # day 1: 100 at the first value, rises to 400, falls to 150 (allowed: rest can go down); day 2: 30, 90
        for ts, value in ((midnight - 300, 100), (midnight - 240, 400), (midnight - 120, 150),
                          (midnight, 30), (midnight + 60, 90)):
            db._last[d.id] = value
            deltas.append(db._counter_delta(d, ts))
        self.assertEqual(deltas, [100, 300, -250, 30, 60])
        self.assertEqual(sum(deltas[:3]), 150)          # day 1 = its last value
        self.assertEqual(sum(deltas[3:]), 90)           # day 2 = its last value
        self.assertIn(d, db.logged)


@unittest.skipUnless(os.path.exists(REAL_YAML), "real uha_vars.yaml not available")
class RealFilesTest(unittest.TestCase):
    def test_repo_loads_yaml_loads_with_the_real_variables(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        defs = vars_def.load(REAL_YAML)
        m = loads_model.create(os.path.join(here, "loads.yaml"), "", defs)
        self.assertIsNotNone(m)
        self.assertEqual([x.key for x in m.loads][-1], "rest")
        self.assertEqual(len(m.loads), 15)
        ids = {v.id for v in m.db_vars()}
        self.assertFalse(ids & set(defs.by_id))
        self.assertTrue(all(i >= loads_model.FIRST_ID for i in ids))


if __name__ == "__main__":
    unittest.main()
