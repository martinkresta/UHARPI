"""Loads model: one list of loads with power now and today's energy (loads.yaml, tasks/loads_model.md).

Every second (Gateway._on_tick -> tick):
  - the power of each load is computed from the newest variable values (formula in loads.yaml),
  - today's energy comes from the node day counters (formula over CONS_*_WH) or, for loads without a meter, is
    integrated here from the power (`integrate`, reset at local midnight),
  - the last load `rest` = measured total - all other loads, so the sum of the loads always equals the total.
A load whose formula uses an invalid (not fresh) variable is invalid: published as null, counted as 0 (rest absorbs it).
No clamping: rest may go briefly negative while the meters lag behind each other.

The integrated values survive a restart: they are saved to a small JSON file every minute (and at stop) and loaded
at start if the file is from the same local day.

Published:
  uha2.json   "Loads": {"items": [{key, power_w, today_wh, valid, color}, ...], "total": {...}} (as_json)
  DB          two virtual variables per load (db_vars / db_values): LOADS_<KEY>_W (id, mean every 10 s) and
              LOADS_<KEY>_WH (id + 1, today's energy, logged as a day counter every 60 s). The ids are >= 10000, so
              they never collide with uha_vars.yaml; they are written into the `vars` table like the YAML variables,
              so Grafana uses them by name like any other variable.
"""
import ast
import json
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import yaml

from .log import log
from .vars_def import VarsFile

FIRST_ID = 10000          # DB ids of the virtual variables start here (uha_vars.yaml ids are far below)
MAX_STEP_S = 5.0          # integration step limit: a longer gap (gateway stalled) counts as this long
SAVE_PERIOD_S = 60        # how often the integrated values are saved
FUNCTIONS = {"lights": 0, "fan": 1, "on": 1, "interp": -1}   # function name -> number of arguments (-1 = see _check)


class LoadsError(Exception):
    pass


class _Invalid(Exception):
    """Raised while evaluating a formula when an input is invalid: the whole load is invalid."""


@dataclass(frozen=True)
class DbVar:
    """A virtual variable for db_log (same fields db_log reads from a YAML VarDef)."""
    id: int
    name: str
    unit: str
    log_s: int
    agg: str
    daily_reset: bool = False     # agg delta: the counter starts again from 0 at local midnight


class Formula:
    """A formula from loads.yaml, checked once at load time and evaluated every second."""

    def __init__(self, text: str, model: "LoadsModel", where: str) -> None:
        self.text = " ".join(str(text).split())
        try:
            self.tree = ast.parse(self.text, mode="eval").body
        except SyntaxError as e:
            raise LoadsError(f"{where}: cannot read the formula '{self.text}': {e.msg}")
        self.model = model
        self._check(self.tree, where)

    def _check(self, node, where: str) -> None:
        m = self.model
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return
        if isinstance(node, ast.Name):
            if node.id not in m.constants and node.id not in m.var_by_name:
                raise LoadsError(f"{where}: '{node.id}' is neither a constant nor a variable of uha_vars.yaml")
            return
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
            self._check(node.left, where)
            self._check(node.right, where)
            return
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            self._check(node.operand, where)
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "interp":
            self._check_interp(node, where)
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS:
            if node.keywords or len(node.args) != FUNCTIONS[node.func.id]:
                raise LoadsError(f"{where}: {node.func.id}() needs {FUNCTIONS[node.func.id]} argument(s)")
            for arg in node.args:
                self._check(arg, where)
            return
        raise LoadsError(f"{where}: not allowed in a formula: '{ast.unparse(node)}'")

    def _check_interp(self, node, where: str) -> None:
        """interp(x, x1, y1, x2, y2, ...): at least 2 points, the points are numbers, x1 < x2 < ... ."""
        args = node.args
        if node.keywords or len(args) < 5 or len(args) % 2 == 0:
            raise LoadsError(f"{where}: interp() needs x and at least 2 points: interp(x, x1, y1, x2, y2, ...)")
        self._check(args[0], where)
        try:
            pts = [float(ast.literal_eval(a)) for a in args[1:]]
        except (ValueError, TypeError, SyntaxError):
            raise LoadsError(f"{where}: interp() points must be numbers")
        xs = pts[0::2]
        if any(b <= a for a, b in zip(xs, xs[1:])):
            raise LoadsError(f"{where}: interp() point x values must increase")
        node.points = list(zip(xs, pts[1::2]))

    def value(self, read) -> Optional[float]:
        """The result, or None when an input is invalid. read(name) = value of a variable or None."""
        try:
            return self._eval(self.tree, read)
        except (_Invalid, ZeroDivisionError, OverflowError):
            return None

    def _eval(self, node, read) -> float:
        if isinstance(node, ast.Constant):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id in self.model.constants:
                return self.model.constants[node.id]
            x = read(node.id)
            if x is None:
                raise _Invalid()
            return x
        if isinstance(node, ast.UnaryOp):
            x = self._eval(node.operand, read)
            return -x if isinstance(node.op, ast.USub) else x
        if isinstance(node, ast.BinOp):
            a, b = self._eval(node.left, read), self._eval(node.right, read)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.Div):
                return a / b
            return float(a ** b)
        # function call
        name = node.func.id
        if name == "lights":
            return self.model.lights_w(read)
        if name == "interp":
            return _interp(self._eval(node.args[0], read), node.points)
        x = self._eval(node.args[0], read)
        if name == "fan":
            c = self.model.constants
            return c["fan_a"] + c["fan_b"] * (x / 100) ** c["fan_c"] if x > 0 else 0.0
        return 1.0 if x != 0 else 0.0          # on(x)


def _interp(x: float, pts: List[Tuple[float, float]]) -> float:
    """Piecewise linear through pts; below the first point its y, above the last point the last slope continues."""
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    (x0, y0), (x1, y1) = pts[-2], pts[-1]
    return y1 + (y1 - y0) * (x - x1) / (x1 - x0)


@dataclass
class Load:
    key: str
    id: int
    color: str
    power: Optional[Formula]      # None = rest
    today: Optional[Formula]      # None = integrate or rest (see `kind`)
    kind: str                     # "counter" | "integrate" | "rest"
    power_w: Optional[float] = None       # current values (None = invalid)
    today_wh: Optional[float] = None


@dataclass
class LoadsModel:
    path: str
    state_path: str
    defs: VarsFile
    constants: Dict[str, float] = field(default_factory=dict)
    var_by_name: Dict[str, object] = field(default_factory=dict)
    loads: List[Load] = field(default_factory=list)
    total_power: Optional[Formula] = None
    total_today: Optional[Formula] = None
    lights: List[Tuple[str, float]] = field(default_factory=list)    # (variable, power_w) of the counted lights

    # state
    day: str = ""                                                  # local date of the integrated values
    integrated: Dict[str, float] = field(default_factory=dict)     # key -> Wh today (loads with today: integrate)
    total_w: Optional[float] = None
    total_wh: Optional[float] = None
    _last_mono: Optional[float] = None
    _next_save_mono: float = 0.0

    # ---- loading --------------------------------------------------------------------------

    def load(self) -> None:
        """Read loads.yaml; raises LoadsError with the reason if anything is wrong."""
        try:
            with open(self.path, encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except (OSError, yaml.YAMLError) as e:
            raise LoadsError(f"cannot read {self.path}: {e}")
        if not isinstance(data, dict) or not isinstance(data.get("loads"), list) or not data["loads"]:
            raise LoadsError(f"{self.path}: needs 'constants', 'total' and a non-empty 'loads' list")
        self.var_by_name = {d.name: d for d in self.defs.by_id.values()}
        try:
            self.constants = {str(k): float(v) for k, v in (data.get("constants") or {}).items()}
        except (TypeError, ValueError) as e:
            raise LoadsError(f"{self.path}: constants must be numbers ({e})")
        for name in ("dcdc_eff", "fan_a", "fan_b", "fan_c"):        # used by lights() and fan()
            if name not in self.constants:
                raise LoadsError(f"{self.path}: constant '{name}' is missing")
        clash = [n for n in self.constants if n in self.var_by_name]
        if clash:
            raise LoadsError(f"{self.path}: constants with the name of a variable: {', '.join(clash)}")
        self.lights = [(d.name, d.power_w) for d in sorted(self.defs.by_id.values(), key=lambda d: d.id)
                       if d.power_w]
        total = data.get("total") or {}
        self.total_power = Formula(total.get("power", ""), self, "total.power")
        self.total_today = Formula(total.get("today", ""), self, "total.today")

        keys, ids = set(), set()
        for number, item in enumerate(data["loads"], 1):
            if not isinstance(item, dict):
                raise LoadsError(f"{self.path}: load {number} is not a mapping")
            key = str(item.get("key", ""))
            where = f"load {key or number}"
            if not key.isidentifier() or key in keys:
                raise LoadsError(f"{where}: key missing, not a simple name or used twice")
            load_id = item.get("id")
            if not isinstance(load_id, int) or load_id < FIRST_ID or load_id in ids or load_id + 1 in ids \
                    or load_id - 1 in ids:
                raise LoadsError(f"{where}: id must be a number >= {FIRST_ID}, the id and id + 1 not used by another load")
            power, today = str(item.get("power", "")).strip(), str(item.get("today", "")).strip()
            if (power == "rest") != (today == "rest"):
                raise LoadsError(f"{where}: power and today must both be 'rest'")
            if power == "rest":
                kind = "rest"
            elif today == "integrate":
                kind = "integrate"
            else:
                kind = "counter"
            keys.add(key)
            ids.add(load_id)
            self.loads.append(Load(key, load_id, str(item.get("color", "#9e9e9e")),
                                   None if kind == "rest" else Formula(power, self, where + " power"),
                                   Formula(today, self, where + " today") if kind == "counter" else None, kind))
        if sum(1 for x in self.loads if x.kind == "rest") > 1:
            raise LoadsError(f"{self.path}: only one load can be 'rest'")
        self._load_state()

    def describe(self) -> str:
        """One line for the start-up log."""
        names = ", ".join(f"{x.key}({x.kind[0]})" for x in self.loads)
        consts = ", ".join(f"{k}={v:g}" for k, v in self.constants.items())
        return (f"loads model: {len(self.loads)} loads from {self.path} [{names}] (c = day counter, i = integrated, "
                f"r = rest); {len(self.lights)} lights counted; constants {consts}")

    # ---- every second ---------------------------------------------------------------------

    def tick(self, store, mono: float, now: float) -> None:
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if day != self.day:
            if self.day:
                log.info("loads model: new day %s, integrated values reset (%s)", day, ", ".join(
                    f"{k} {v:.0f} Wh" for k, v in self.integrated.items()))
            self.day = day
            self.integrated = {}
        step = 0.0 if self._last_mono is None else min(max(mono - self._last_mono, 0.0), MAX_STEP_S)
        self._last_mono = mono

        cache: Dict[str, Optional[float]] = {}

        def read(name: str) -> Optional[float]:
            if name not in cache:
                reading = store.reading(self.var_by_name[name], mono)
                cache[name] = float(reading.value) if reading.valid and reading.value is not None else None
            return cache[name]

        self.total_w = self.total_power.value(read)
        self.total_wh = self.total_today.value(read)
        sum_w = sum_wh = 0.0
        rest = None
        for load in self.loads:
            if load.kind == "rest":
                rest = load
                continue
            load.power_w = load.power.value(read)
            if load.kind == "integrate":
                if load.power_w is not None:
                    self.integrated[load.key] = self.integrated.get(load.key, 0.0) + load.power_w * step / 3600
                load.today_wh = self.integrated.get(load.key, 0.0)
            else:
                load.today_wh = load.today.value(read)
            sum_w += load.power_w or 0.0
            sum_wh += load.today_wh or 0.0
        if rest is not None:
            rest.power_w = None if self.total_w is None else self.total_w - sum_w
            rest.today_wh = None if self.total_wh is None else self.total_wh - sum_wh

        if mono >= self._next_save_mono:
            self._next_save_mono = mono + SAVE_PERIOD_S
            self.save_state()

    def lights_w(self, read) -> float:
        """Battery power of all counted lights (power_w > 0 in uha_vars.yaml); invalid if any of them is."""
        total = 0.0
        for name, power_w in self.lights:
            x = read(name)
            if x is None:
                raise _Invalid()
            total += x / 100 * power_w
        return total / self.constants["dcdc_eff"]

    # ---- outputs --------------------------------------------------------------------------

    def as_json(self) -> dict:
        """The "Loads" section of uha2.json, in list order."""
        def r(x):
            return None if x is None else round(x, 1)
        items = [{"key": x.key, "power_w": r(x.power_w), "today_wh": r(x.today_wh),
                  "valid": x.power_w is not None and x.today_wh is not None, "color": x.color} for x in self.loads]
        return {"items": items, "total": {"power_w": r(self.total_w), "today_wh": r(self.total_wh),
                                          "valid": self.total_w is not None and self.total_wh is not None},
                "day": self.day}

    def db_vars(self) -> List[DbVar]:
        """The virtual DB variables: power (mean every 10 s) and today's energy (day counter every 60 s)."""
        out = []
        for x in self.loads:
            name = "LOADS_" + x.key.upper()
            out.append(DbVar(x.id, name + "_W", "W", 10, "avg"))
            out.append(DbVar(x.id + 1, name + "_WH", "Wh", 60, "delta", daily_reset=True))
        return out

    def db_values(self) -> List[Tuple[int, float, bool]]:
        """(DB id, value, valid) of every virtual variable, for DbLog.on_value."""
        out = []
        for x in self.loads:
            out.append((x.id, x.power_w or 0.0, x.power_w is not None))
            out.append((x.id + 1, x.today_wh or 0.0, x.today_wh is not None))
        return out

    # ---- integrated values across a restart ------------------------------------------------

    def save_state(self) -> None:
        if not self.state_path:
            return
        data = {"day": self.day, "unix": int(time.time()),
                "today_wh": {k: round(v, 3) for k, v in self.integrated.items()}}
        temp = self.state_path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(temp, self.state_path)
        except OSError as e:
            log.warning("loads model: cannot save %s: %s", self.state_path, e)

    def _load_state(self) -> None:
        if not self.state_path or not os.path.exists(self.state_path):
            return
        today = time.strftime("%Y-%m-%d")
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("day") != today:
                log.info("loads model: saved values are from %s, starting today from 0", data.get("day"))
                return
            known = {x.key for x in self.loads if x.kind == "integrate"}
            self.integrated = {k: float(v) for k, v in data.get("today_wh", {}).items() if k in known}
            self.day = today
            log.info("loads model: today's integrated values continue from %s: %s",
                     time.strftime("%H:%M:%S", time.localtime(data.get("unix", 0))),
                     ", ".join(f"{k} {v:.0f} Wh" for k, v in self.integrated.items()) or "none")
        except (OSError, ValueError, TypeError, AttributeError) as e:
            log.warning("loads model: cannot read %s (%s), starting today from 0", self.state_path, e)


def create(path: str, state_path: str, defs: VarsFile) -> Optional[LoadsModel]:
    """The model, or None (logged) when loads.yaml is off, missing or broken: the gateway runs on without it."""
    if not path:
        log.info("loads model: off (loads-yaml not set)")
        return None
    model = LoadsModel(path, state_path, defs)
    try:
        model.load()
    except LoadsError as e:
        log.error("loads model: %s - running without it (no Loads in uha2.json)", e)
        return None
    except Exception:
        log.exception("loads model: cannot load %s - running without it", path)
        return None
    log.info("%s", model.describe())
    return model
