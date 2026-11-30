"""Loads the variable definitions from uha_vars.yaml (single source of truth, lives in UHA_FW).

Only what the gateway needs is read: ids, names, types, scales, timeouts and producers.
Rules (see VARS2_spec.md section 3 and the header of uha_vars.yaml):
  - a group has either `vars:` (list of variables) or `subgroups:` (name -> {producer?, vars}), one level only.
    Both layouts are read: the old flat one (only `vars:`) and the new one with subgroups.
  - a variable inherits `producer` from its subgroup, else from its group (old files: also on the variable)
    and the other missing keys from `defaults:`
  - `log_s` (10 | 60) and `agg` (avg | delta) select the variables stored in the database (db_log.py);
    missing log_s = not logged. `agg: event` (no log_s): one row per change into the events table (States)
  - `legacy` is optional: a variable without it (all States) is only in uha2.json, not in uha.json
  - `send` (periodic | on_change, inherited from the group / subgroup) is read but not used by the gateway
  - keys the gateway does not need (`struct`, `validity`, `field`, `receivers`, ...) are ignored
  - `timeout_ms: auto` means 3 x period_ms
  - `count: n` makes an array: ids id .. id+n-1, names NAME_1 .. NAME_n and the legacy
    name 'VAR_BMS1_CELL{1..16}_MV' becomes VAR_BMS1_CELL1_MV .. VAR_BMS1_CELL16_MV
  - `commands:` (optional, CMD_spec.md section 5): requests the web sends to a node. Checked like the FW generator
    does: unique id / name (CMD_ prefix), id in the target's range (node id x 100 .. +99), target a node but not
    RPI, known type, min <= max, `state` a variable produced by the target. Missing section = no commands.
A broken file raises VarsDefError with the reason - the gateway then refuses to start.
"""
import hashlib
import re
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Tuple

import yaml

from .legacy_table import NAME_TO_ID

_ID_TO_NAME = {var_id: name for name, var_id in NAME_TO_ID.items()}

TYPES = ("float", "int32", "uint32", "bool", "enum")
CATEGORIES = ("light", "blind", "heating", "inverter", "ventilation")   # commands: category (UI grouping)
_RANGE = re.compile(r"\{(\d+)\.\.(\d+)\}")


class VarsDefError(Exception):
    pass


@dataclass(frozen=True)
class VarDef:
    id: int
    name: str            # YAML name, e.g. BAT_SOC or BMS1_CELL_V_3
    legacy: str          # old define, e.g. VAR_BAT_SOC
    type: str            # float | int32 | uint32 | bool | enum
    enum: str            # enum name when type is enum, else ""
    unit: str
    legacy_scale: float  # old raw int16 = physical value * legacy_scale
    producer: str        # node name
    period_ms: int
    timeout_ms: int
    on_can: bool         # False: only forwarded over the serial link
    log_s: int = 0       # database log period in s (10 or 60), 0 = not logged
    agg: str = "avg"     # avg: mean over log_s | delta: counter, the increment is stored | event: row per change
    send: str = "periodic"   # periodic | on_change (firmware TX mode; not used by the gateway)
    power_w: Optional[float] = None   # light power at 100 % in W (YAML power_w), None = not given; uha2.json


@dataclass(frozen=True)
class CmdDef:
    id: int              # command id (CMD_spec section 5: target node id x 100 .. +99)
    name: str            # CMD_...
    target: str          # node name
    target_id: int       # node id (byte 0 of the 0x52 packet)
    type: str            # float | int32 | uint32 | bool | enum
    enum: str            # enum name when type is enum, else ""
    min: float
    max: float
    unit: str
    state: str           # VARS2 state variable (feedback), produced by the target
    desc: str
    step: float = 0.0    # UI hint for the number input (0 = none); not used by the gateway or the FW
    category: str = ""   # UI grouping (CATEGORIES), "" = none


@dataclass
class VarsFile:
    version: int
    sha: str                          # first 8 hex digits of the file hash, to see which file runs
    nodes: Dict[str, int]             # name -> node id
    node_names: Dict[int, str]        # node id -> name
    enums: Dict[str, Dict[int, str]]  # enum name -> {number: name}
    by_id: Dict[int, VarDef]          # VARS2 id == old variable id
    warnings: List[str] = field(default_factory=list)   # harmless differences to the old table, to be logged
    commands: Dict[str, CmdDef] = field(default_factory=dict)   # name -> command, in file order


def _fail(message: str) -> None:
    raise VarsDefError(message)


def load(path: str) -> VarsFile:
    try:
        with open(path, "rb") as f:
            raw = f.read()
        data = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError) as e:
        raise VarsDefError(f"{path}: {e}")
    if not isinstance(data, dict):
        _fail(f"{path}: top level must be a mapping")
    try:
        return _build(data, hashlib.sha256(raw).hexdigest()[:8])
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise VarsDefError(f"{path}: malformed definition ({type(e).__name__}: {e})")


def _var_lists(groups: dict, default_send: str) -> Iterator[Tuple[str, Optional[str], str, list]]:
    """(group path, producer, send, variable list) of every group and subgroup, in file order."""
    for group_name, group in groups.items():
        group_send = group.get("send", default_send)
        if "vars" in group:
            yield group_name, group.get("producer"), group_send, group["vars"]
        elif "subgroups" in group:
            for sub_name, sub in group["subgroups"].items():
                if "vars" not in sub:
                    _fail(f"subgroup {group_name}.{sub_name} has no 'vars'")
                yield (f"{group_name}.{sub_name}", sub.get("producer", group.get("producer")),
                       sub.get("send", group_send), sub["vars"])
        else:
            _fail(f"group {group_name} has neither 'vars' nor 'subgroups'")


def _build(data: dict, sha: str) -> VarsFile:
    nodes = {str(name): int(number) for name, number in data["nodes"].items()}
    enums = {name: {int(k): str(v) for k, v in entries.items()} for name, entries in (data.get("enums") or {}).items()}
    defaults = data.get("defaults") or {}
    by_id: Dict[int, VarDef] = {}
    names = set()
    warnings: List[str] = []

    for group_path, group_producer, group_send, entries in _var_lists(data["groups"],
                                                                      defaults.get("send", "periodic")):
        for entry in entries:
            item = dict(defaults)
            item.update(entry)
            producer = entry.get("producer", group_producer)
            if producer not in nodes:
                _fail(f"variable {entry.get('name')} ({group_path}): producer '{producer}' is not in nodes")
            vtype = item.get("type", "float")
            if vtype not in TYPES:
                _fail(f"variable {entry['name']}: unknown type '{vtype}'")
            if vtype == "enum" and item.get("enum") not in enums:
                _fail(f"variable {entry['name']}: unknown enum '{item.get('enum')}'")
            scale = item.get("legacy_scale", 1)
            if not isinstance(scale, (int, float)) or isinstance(scale, bool) or scale <= 0:
                _fail(f"variable {entry['name']}: legacy_scale must be a positive number")
            period = int(item["period_ms"])
            timeout = 3 * period if item.get("timeout_ms", "auto") == "auto" else int(item["timeout_ms"])
            log_s = int(item.get("log_s") or 0)
            if log_s not in (0, 10, 60):
                _fail(f"variable {entry['name']}: log_s must be 10 or 60")
            agg = str(item.get("agg", "avg"))
            if agg not in ("avg", "delta", "event"):
                _fail(f"variable {entry['name']}: agg must be avg, delta or event")
            if agg == "event" and log_s:
                _fail(f"variable {entry['name']}: agg event must not have log_s")
            send = str(entry.get("send", group_send))       # read for completeness, the gateway ignores it
            if send not in ("periodic", "on_change"):
                _fail(f"variable {entry['name']}: send must be periodic or on_change")
            power_w = item.get("power_w")
            if power_w is not None and (not isinstance(power_w, (int, float)) or isinstance(power_w, bool)
                                        or power_w < 0):
                _fail(f"variable {entry['name']}: power_w must be a number >= 0")
            count = int(item.get("count") or 1)
            is_array = "count" in entry

            for index in range(count):
                name = f"{entry['name']}_{index + 1}" if is_array else entry["name"]
                legacy = _expand_legacy(item["legacy"], index) if item.get("legacy") else ""
                var_id = int(entry["id"]) + index
                if var_id in by_id:
                    _fail(f"duplicate id {var_id} ({name})")
                if name in names:
                    _fail(f"duplicate name {name}")
                known_id = NAME_TO_ID.get(legacy) if legacy else None
                if known_id is not None and known_id != var_id:
                    _fail(f"{name}: id {var_id} does not match the old variable {legacy} "
                          f"(id {known_id}) - VARS2 and old ids must be equal")
                if legacy and known_id is None:
                    # The id is what counts. Only the label differs, e.g. the gateway's old table calls
                    # id 49 VAR_MPPT_ENERGY_TODAY_WH but the firmware VAR_MPPT_TEMP_C.
                    warnings.append(f"{name} (id {var_id}): old name {legacy} is not in the gateway's table"
                                    + (f", it calls this id {_ID_TO_NAME[var_id]}" if var_id in _ID_TO_NAME else ""))
                names.add(name)
                by_id[var_id] = VarDef(
                    id=var_id, name=name, legacy=legacy, type=vtype, enum=item.get("enum") or "",
                    unit=str(item.get("unit", "")), legacy_scale=float(scale), producer=producer,
                    period_ms=period, timeout_ms=timeout, on_can=bool(item.get("on_can", True)),
                    log_s=log_s, agg=agg, send=send,
                    power_w=None if power_w is None else float(power_w))

    commands = _commands(data.get("commands"), nodes, enums, by_id)
    return VarsFile(version=int(data.get("version", 0)), sha=sha, nodes=nodes,
                    node_names={number: name for name, number in nodes.items()}, enums=enums, by_id=by_id,
                    warnings=warnings, commands=commands)


_INT_LIMITS = {"int32": (-2 ** 31, 2 ** 31 - 1), "uint32": (0, 2 ** 32 - 1), "bool": (0, 1),
               "enum": (-2 ** 31, 2 ** 31 - 1)}


def _number(value, what: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        _fail(f"{what} must be a number")
    return float(value)


def _commands(section, nodes: Dict[str, int], enums: Dict[str, Dict[int, str]],
              by_id: Dict[int, VarDef]) -> Dict[str, CmdDef]:
    """The `commands:` list (CMD_spec.md section 5)."""
    if section is None:
        return {}
    if not isinstance(section, list):
        _fail("commands must be a list")
    producers = {d.name: d.producer for d in by_id.values()}
    commands: Dict[str, CmdDef] = {}
    ids = set()
    for entry in section:
        if not isinstance(entry, dict):
            _fail("every entry of commands must be a mapping")
        name = str(entry.get("name", ""))
        where = f"command {name or entry.get('id')}"
        if not name.startswith("CMD_"):
            _fail(f"{where}: name must start with CMD_")
        cmd_id = entry.get("id")
        if not isinstance(cmd_id, int) or isinstance(cmd_id, bool):
            _fail(f"{where}: id must be an integer")
        if cmd_id in ids or name in commands:
            _fail(f"{where}: duplicate command id {cmd_id} or name")
        target = entry.get("target")
        if target not in nodes or target == "RPI":
            _fail(f"{where}: target '{target}' must be a node from nodes (not RPI)")
        node_id = nodes[target]
        if not node_id * 100 <= cmd_id <= node_id * 100 + 99:
            _fail(f"{where}: id {cmd_id} is outside the range of {target} ({node_id * 100}..{node_id * 100 + 99})")
        ctype = entry.get("type")
        if ctype not in TYPES:
            _fail(f"{where}: unknown type '{ctype}'")
        enum = entry.get("enum") or ""
        if ctype == "enum" and enum not in enums:
            _fail(f"{where}: unknown enum '{enum}'")
        if ctype == "bool":
            low, high = _number(entry.get("min", 0), f"{where}: min"), _number(entry.get("max", 1), f"{where}: max")
        elif ctype == "enum" and "min" not in entry and "max" not in entry:
            low, high = float(min(enums[enum])), float(max(enums[enum]))
        else:
            low, high = _number(entry.get("min"), f"{where}: min"), _number(entry.get("max"), f"{where}: max")
        if low > high:
            _fail(f"{where}: min {low:g} > max {high:g}")
        if ctype in _INT_LIMITS:
            lo, hi = _INT_LIMITS[ctype]
            if low < lo or high > hi or low != int(low) or high != int(high):
                _fail(f"{where}: min / max must be whole numbers in {lo}..{hi} for type {ctype}")
        state = entry.get("state")
        if state not in producers:
            _fail(f"{where}: state '{state}' is not a variable")
        if producers[state] != target:
            _fail(f"{where}: state {state} is produced by {producers[state]}, not by the target {target}")
        step = 0.0
        if "step" in entry:
            step = _number(entry["step"], f"{where}: step")
            if step <= 0:
                _fail(f"{where}: step must be > 0")
        category = entry.get("category") or ""
        if category and category not in CATEGORIES:
            _fail(f"{where}: unknown category '{category}' (allowed: {', '.join(CATEGORIES)})")
        ids.add(cmd_id)
        commands[name] = CmdDef(id=cmd_id, name=name, target=target, target_id=node_id, type=ctype, enum=enum,
                                min=low, max=high, unit=str(entry.get("unit", "")), state=state,
                                desc=str(entry.get("desc", "")), step=step, category=str(category))
    return commands


def _expand_legacy(legacy: str, index: int) -> str:
    """'VAR_BMS1_CELL{1..16}_MV', 2 -> 'VAR_BMS1_CELL3_MV'."""
    match = _RANGE.search(legacy)
    if not match:
        return legacy
    return legacy[:match.start()] + str(int(match.group(1)) + index) + legacy[match.end():]
