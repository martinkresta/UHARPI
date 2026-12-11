"""Content of uha_status.json: link state, counters, age of every variable, nodes, VARS2 stream state.

Similar to UhaGate6's status file, but not identical: a node's LastEvent is LastLogEvent, variables without a name
in the old table are not listed, and all values come from VARS2 (old 0x221 packets are only counted as ignored).
"""
import os
from typing import TYPE_CHECKING

from . import VERSION
from .legacy_table import NAME_TO_ID

if TYPE_CHECKING:                      # only for the type hint, avoids a circular import
    from .gateway import Gateway


def _age(now: float, then: float) -> int:
    return int(now - then)


def rss_kb() -> int:
    """Current resident memory of this process [kB], -1 where /proc is not available (PC tests)."""
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
    except (OSError, ValueError, IndexError, AttributeError):
        return -1


def build(g: "Gateway", unix_time: int, mono: float, raw: dict) -> dict:
    """`raw` = Store.snapshot(), the values just published (so they are not computed twice)."""
    store = g.store
    parser = g.parser
    c = g.counters
    uptime = mono - g.start_mono

    # ---- link ----
    link = {
        "Port": g.link.path,
        "State": "down" if not g.link.is_open else ("up" if g.receiving else "silent"),
        "SinceUnix": g.link_change_unix,
        "Reconnects": g.reconnects,
        "LastPacketAgeS": None if g.last_packet_mono < 0 else _age(mono, g.last_packet_mono),
    }
    if not g.link.is_open and g.last_open_error:
        link["LastError"] = g.last_open_error

    counters = {
        "RxBytes": parser.rx_bytes, "RxPackets": parser.packets,
        "TunnelPackets": c.tunnel_packets, "LogPackets": c.log_packets, "IgnoredOldPackets": c.ignored_old_packets,
        "UnknownIds": c.unknown_packets,
        "TunnelDropped": dict(c.tunnel_drops), "WrongProducer": c.wrong_producer,
        "ChecksumErrors": parser.checksum_errors, "LengthErrors": parser.length_errors,
        "DiscardedBytes": parser.discarded_bytes, "ClampedToInt16": store.clamped,
        "TxPackets": c.tx_packets, "TxErrors": c.tx_errors, "RtcSyncSent": c.rtc_sent,
        "WriteErrors": c.write_errors, "EventLogErrors": c.event_log_errors,
        "RssKb": rss_kb(),
    }

    # ---- every old variable (as in UhaGate6), value and age from VARS2 ----
    variables = {}
    for name, var_id in NAME_TO_ID.items():
        v2 = store.v2.get(var_id)
        variables[name] = {
            "Id": var_id, "Value": raw[name],
            "AgeS": None if v2 is None else _age(mono, v2.mono), "LastRxUnix": None if v2 is None else v2.unix,
            "Count": v2.count if v2 else 0,
        }

    # ---- nodes: the VARS2 tunnel names the producer, log messages carry the node id ----
    nodes = {}
    for node_id, name in sorted(g.defs.node_names.items()):
        tunnel = g.tunnel_nodes.get(node_id)
        logs = g.log_nodes.get(node_id)
        seen = [x for x in (tunnel, logs) if x is not None]
        last = max((x.last_mono for x in seen), default=None)
        nodes[name] = {
            "Id": node_id,
            "LastSeenUnix": max((x.last_unix for x in seen), default=None),
            "AgeS": None if last is None else _age(mono, last),
            "TunnelPackets": tunnel.packets if tunnel else 0,
            # average since the first tunnel packet of this node (not since start: the tunnel may start later)
            "TunnelAvgPerS": round(tunnel.packets / max(mono - tunnel.first_mono, 1.0), 2) if tunnel else 0,
            "LogMessages": logs.packets if logs else 0,
            "LastLogEvent": logs.last_event if logs else None,
            # no variable of the node changed for a while: data is stale even if it keeps arriving
            "Frozen": g.watch.is_frozen(name, mono),
            "QuietS": int(g.watch.quiet_s(name, mono)) if name in g.watch.nodes else None,
            "FrozenLimitS": int(g.watch.threshold_s(name)),
        }

    health = store.vars2_health(mono)
    vars2 = {"Fresh": len(health["fresh"]), "Invalid": health["invalid"], "Stale": health["stale"],
             "NeverReceived": health["never"]}

    c = g.counters
    control = {"Defined": len(g.defs.commands), "Sent": c.commands_sent, "RateLimited": c.commands_rate_limited,
               "LinkDown": c.commands_link_down, "Last": g.last_command or None,
               "Api": g.api.status() if g.api else None}

    return {
        "Version": VERSION, "UnixTime": unix_time, "StartUnix": g.start_unix, "UptimeS": int(uptime),
        "Yaml": {"Version": g.defs.version, "Sha": g.defs.sha, "Variables": len(g.defs.by_id)},
        "Link": link, "Counters": counters, "Vars2": vars2, "DbLog": g.db.status(), "Db": g.db.db_status(),
        "Nodes": nodes,
        "Commands": control,
        "Vars": variables,
    }
