"""The gateway: one asyncio event loop that

  - reads the serial port when data arrives and sorts the packets (VARS2 tunnel, log; old 0x221 packets are only counted),
  - once per second writes the JSON files, sends the RTC sync every minute and checks the link,
  - logs start-up, link changes and periodic summaries (never one line per second),
  - sends the commands of the control web (api.py hands them into the loop) as RPISERP packet 0x52.

Everything runs in one thread, so the stores need no locks (the API threads only hand requests over).
"""
import asyncio
import os
import signal
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Set, Tuple

from . import VERSION, commands, config, event_log, loads_model, outputs, rpiserp, rtc, status, tunnel
from .api import ApiServer
from .db_log import DbLog
from .node_watch import NodeWatch
from .log import log
from .serial_link import LinkError, SerialLink
from .store import Store
from .vars_def import VarsFile

PACKET_OLD_VARIABLE = 0x221      # old format, replaced by VARS2: ignored, only counted
PACKET_LOG = 0x620               # ELECON -> RPi: node log message, 8 bytes


@dataclass
class Counters:
    ignored_old_packets: int = 0      # old 0x221 packets (until the firmware stops sending them)
    tunnel_packets: int = 0
    log_packets: int = 0
    unknown_packets: int = 0          # packet ids we do not know
    wrong_producer: int = 0           # tunnel packet from a node that is not the variable's producer
    tx_packets: int = 0
    tx_errors: int = 0
    rtc_sent: int = 0
    write_errors: int = 0             # output files
    event_log_errors: int = 0         # log.txt
    tunnel_drops: Dict[str, int] = field(default_factory=lambda: {"length": 0, "unknown_id": 0, "bad_value": 0})
    commands_sent: int = 0
    commands_rate_limited: int = 0    # 429
    commands_link_down: int = 0       # 503: serial link down or the write failed


@dataclass
class NodeStats:
    packets: int = 0
    first_mono: float = 0.0
    last_mono: float = 0.0
    last_unix: int = 0
    last_event: str = ""


class Gateway:
    def __init__(self, cfg: config.Config, defs: VarsFile) -> None:
        self.cfg = cfg
        self.defs = defs
        self.link = SerialLink(cfg.port)
        self.parser = rpiserp.Parser()
        self.store = Store(defs)
        self.watch = NodeWatch(cfg.frozen_after_s)       # nodes whose data stopped changing
        # loads model (loads.yaml): None when off or broken - the gateway runs on without it
        self.loads = loads_model.create(cfg.loads_yaml, cfg.loads_state, defs)
        self.db = DbLog(cfg, defs, self.loads.db_vars() if self.loads else [])   # VARS2 log into SQLite (own thread)
        self.counters = Counters()
        self.tunnel_nodes: Dict[int, NodeStats] = {}   # node id -> tunnel packets from that producer
        self.log_nodes: Dict[int, NodeStats] = {}      # node id -> log messages from that node
        self.api = (ApiServer(cfg.api_port, defs, self.execute_command, cfg.api_origin, cfg.log_db)
                    if cfg.api_port else None)
        self.rate = commands.RateLimit()
        self.cmd_seq = 0                               # byte 7 of packet 0x52, wraps at 256
        self.last_command: Dict[str, object] = {}      # for uha_status.json

        self.start_mono = time.monotonic()
        self.start_unix = int(time.time())
        self.link_change_mono = self.start_mono        # when the link last went up or down
        self.link_change_unix = self.start_unix
        self.reconnects = 0
        self.had_link = False
        self.receiving = False            # a packet arrived since the link went up (or since a silence warning)
        self.silence_warned = False
        self.last_packet_mono = -1.0
        self.last_open_error = ""
        self._last_open_error_log = -1e9
        self._open_attempts = 0
        self._next_reopen_mono = 0.0
        self._last_rtc_slot = -1

        self._logged: Set[str] = set()    # error messages already logged in this summary period
        self._reported: Dict[str, int] = {}
        self._next_error_summary = self.start_mono + cfg.error_summary_s
        self._next_vars2_summary = self.start_mono + cfg.vars2_summary_s
        self._next_hourly = self.start_mono + 3600
        self._loop: asyncio.AbstractEventLoop = None  # type: ignore[assignment]
        self._stop: asyncio.Event = None              # type: ignore[assignment]

    # ---- run -------------------------------------------------------------------------------

    async def run(self) -> int:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            self._loop.add_signal_handler(sig, self._on_stop_signal, sig)
        self._loop.add_signal_handler(signal.SIGHUP, lambda: log.info("SIGHUP ignored (restart the service to reload)"))

        log.info("UhaGatePy %s starting (pid %d)", VERSION, os.getpid())
        log.info("%s", config.describe(self.cfg))
        log.info("variables: %d from %s (yaml version %d, sha %s)", len(self.defs.by_id), self.cfg.vars_yaml,
                 self.defs.version, self.defs.sha)
        for warning in self.defs.warnings:
            log.warning("variable definitions: %s", warning)
        if not os.access(self.cfg.out_dir, os.W_OK):
            log.error("output folder %s is not writable", self.cfg.out_dir)

        self._start_db_log()
        self._open_link()
        self._start_api()
        ticker = asyncio.create_task(self._tick_loop())
        await self._stop.wait()
        ticker.cancel()
        if self.api:
            self.api.stop()
        self._close_link()
        if self.loads:
            self.loads.save_state()
        self.db.stop()
        log.info("UhaGatePy stopped")
        return 0

    def _start_db_log(self) -> None:
        try:
            self.db.start()
        except Exception:                                  # logging is optional, the gateway runs without it
            log.exception("DB log: cannot start, running without it")
            self.db.enabled = False

    def _start_api(self) -> None:
        if self.api is None:
            log.info("API: off (api-port not set), %d commands in the YAML", len(self.defs.commands))
            return
        try:
            if not self.api.start(self._loop):
                self.api = None
        except Exception:                                  # the control API is optional as well
            log.exception("API: cannot start, running without it")
            self.api = None

    def _on_stop_signal(self, sig: int) -> None:
        log.info("stopping on signal %s", signal.Signals(sig).name)
        self._stop.set()

    async def _tick_loop(self) -> None:
        """Call _on_tick every json_period_ms without drifting."""
        period = self.cfg.json_period_ms / 1000
        next_time = self._loop.time() + period
        while True:
            await asyncio.sleep(max(0.0, next_time - self._loop.time()))
            next_time += period
            if next_time < self._loop.time():
                next_time = self._loop.time() + period        # we fell behind, do not burst
            try:
                self._on_tick()
            except Exception:                                  # a bug must not stop the gateway
                self._log_once("tick", log.exception, "error in the periodic task")

    def _log_once(self, key: str, log_function: Callable[..., None], message: str, *args) -> None:
        """Log an error only the first time in each error-summary period (no repeating spam)."""
        if key not in self._logged:
            self._logged.add(key)
            log_function(message, *args)

    # ---- serial link -----------------------------------------------------------------------

    def _open_link(self) -> None:
        mono = time.monotonic()
        self._open_attempts += 1
        if self.link.open():
            self._loop.add_reader(self.link.fileno(), self._on_readable)
            if self.had_link:
                self.reconnects += 1
                log.info("serial link up again: %s (down %d s, %d attempts)", self.link.path,
                         mono - self.link_change_mono, self._open_attempts)
            else:
                log.info("serial link up: %s", self.link.path)
            self.had_link = True
            self._open_attempts = 0
            self.last_open_error = ""
            self.link_change_mono = mono
            self.link_change_unix = int(time.time())
            self.receiving = False
            self.silence_warned = False
            self.parser.reset()
            # the nodes get the time right away instead of up to a minute later
            self._last_rtc_slot = int(time.time()) // self.cfg.rtc_period_s
            self._send_rtc()
            return

        self._next_reopen_mono = mono + self.cfg.reopen_s
        if self.link.last_error != self.last_open_error or mono - self._last_open_error_log >= 600:
            log.warning("cannot open serial port %s: %s (retrying every %d s)", self.link.path,
                        self.link.last_error, self.cfg.reopen_s)
            self.last_open_error = self.link.last_error
            self._last_open_error_log = mono

    def _close_link(self) -> None:
        if self.link.is_open:
            try:
                self._loop.remove_reader(self.link.fileno())
            except (OSError, ValueError):
                pass
            self.link.close()

    def _link_lost(self, reason: str) -> None:
        if not self.link.is_open:
            return
        mono = time.monotonic()
        log.warning("serial link lost: %s (was up %d s)", reason, mono - self.link_change_mono)
        self._close_link()
        self.parser.reset()
        self.link_change_mono = mono
        self.link_change_unix = int(time.time())
        self._next_reopen_mono = mono + self.cfg.reopen_s
        self.receiving = False
        self.silence_warned = False
        self.last_open_error = ""

    # ---- receiving -------------------------------------------------------------------------

    def _on_readable(self) -> None:
        try:
            for _ in range(16):                       # bounded, so a flood cannot starve the timer
                data = self.link.read()
                if not data:
                    return
                for packet in self.parser.feed(data):
                    try:
                        self._on_packet(packet)
                    except Exception:                  # a bug in one packet must not lose the others
                        self._log_once("rx", log.exception, "error while processing a received packet")
        except LinkError as e:
            self._link_lost(str(e))

    def _on_packet(self, packet: rpiserp.Packet) -> None:
        mono = time.monotonic()
        unix = int(time.time())
        if not self.receiving:
            log.info("receiving data")
            self.receiving = True
            self.silence_warned = False
        self.last_packet_mono = mono

        if packet.id == PACKET_OLD_VARIABLE:
            self.counters.ignored_old_packets += 1
        elif tunnel.is_tunnel(packet.id):
            self._on_tunnel(packet, mono, unix)
        elif packet.id == PACKET_LOG:
            self._on_log_message(packet, mono, unix)
        else:
            self.counters.unknown_packets += 1
            log.debug("unknown packet id 0x%03X, %d data bytes", packet.id, len(packet.data))

    def _on_tunnel(self, packet: rpiserp.Packet, mono: float, unix: int) -> None:
        self.counters.tunnel_packets += 1
        self._touch(self.tunnel_nodes, packet.id & 0x0F, mono, unix)
        try:
            value = tunnel.decode(packet, self.defs)
        except tunnel.TunnelDrop as drop:
            self.counters.tunnel_drops[drop.reason] += 1
            log.debug("tunnel packet 0x%03X dropped: %s", packet.id, drop.reason)
            return
        definition = self.defs.by_id[value.var_id]
        if self.defs.node_names.get(value.producer) != definition.producer:
            self.counters.wrong_producer += 1             # still stored: the value itself is fine
            log.debug("%s came from node %d, YAML says %s", definition.name, value.producer, definition.producer)
        changed = self.store.set_v2(value, mono, unix)
        self.db.on_value(value.var_id, value.value, value.valid, unix)     # catches its own errors
        self._watch_value(definition.producer, changed, mono)

    def _watch_value(self, producer: str, changed: bool, mono: float) -> None:
        """Tell the frozen-node watch that a value of this producer arrived (and whether it changed)."""
        self.watch.seen(producer, mono)
        if changed:
            quiet = self.watch.changed(producer, mono)
            if quiet:
                log.info("node %s: data is changing again after %d s", producer, quiet)

    def _on_log_message(self, packet: rpiserp.Packet, mono: float, unix: int) -> None:
        self.counters.log_packets += 1
        line = event_log.format_line(packet.data, self.defs.node_names, time.localtime())
        node = packet.data[0] if packet.data else 0
        event = event_log.EVENT_NAMES.get(packet.data[1] if len(packet.data) > 1 else -1, "UNKNOWN_EVENT")
        self._touch(self.log_nodes, node, mono, unix, event)
        log.info("node event: %s", line.split(" ", 2)[2].rstrip())      # the journal has its own time stamp
        try:
            event_log.append(self.cfg.log_file, line)
        except OSError as e:
            self.counters.event_log_errors += 1
            self._log_once("log.txt", log.error, "cannot append to %s: %s", self.cfg.log_file, e)

    @staticmethod
    def _touch(nodes: Dict[int, NodeStats], node: int, mono: float, unix: int, event: str = "") -> None:
        stats = nodes.setdefault(node, NodeStats())
        if stats.packets == 0:
            stats.first_mono = mono
        stats.packets += 1
        stats.last_mono = mono
        stats.last_unix = unix
        if event:
            stats.last_event = event

    # ---- sending ---------------------------------------------------------------------------

    def _send(self, packet_id: int, data: bytes) -> bool:
        try:
            sent = self.link.write(rpiserp.encode(packet_id, data))
        except LinkError as e:
            self.counters.tx_errors += 1
            self._link_lost(str(e))
            return False
        if sent:
            self.counters.tx_packets += 1
        else:
            self.counters.tx_errors += 1
        return sent

    def _send_rtc(self) -> None:
        now = time.time()
        payload, summer = rtc.payload(now)
        if self._send(rtc.PACKET_ID, payload):
            self.counters.rtc_sent += 1
            log.info("RTC sync sent: %s (%s time)", time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(now)),
                     "summer" if summer else "winter")
        else:
            log.warning("RTC sync not sent: %s", self.link.last_error)

    def execute_command(self, cmd, value, user: str) -> Tuple[int, dict]:
        """A checked command from the control API (called in the loop): send it as packet 0x52, log it."""
        mono = time.monotonic()
        if not self.link.is_open:
            self.counters.commands_link_down += 1
            self._log_once("cmd link", log.warning, "command %s from %s not sent: serial link down", cmd.name, user)
            return 503, {"ok": False, "error": "serial link down"}
        if not self.rate.allowed(mono):
            self.counters.commands_rate_limited += 1
            self._log_once("cmd rate", log.warning, "command %s from %s refused: over the rate limit (%d/s, %d/min)",
                           cmd.name, user, self.rate.per_s, self.rate.per_min)
            return 429, {"ok": False, "error": "too many commands, wait a moment"}
        seq = self.cmd_seq
        if not self._send(commands.PACKET_COMMAND, commands.packet_data(cmd, value, seq)):
            self.counters.commands_link_down += 1
            log.warning("command %s from %s not sent: %s", cmd.name, user, self.link.last_error or "write failed")
            return 503, {"ok": False, "error": "serial link: write failed"}
        self.rate.sent(mono)
        self.cmd_seq = (seq + 1) & 0xFF
        self.counters.commands_sent += 1
        unix = int(time.time())
        log.info("command %s = %g from %s (seq %d, id %d, to %s)", cmd.name, value, user, seq, cmd.id, cmd.target)
        self.last_command = {"Unix": unix, "User": user, "Cmd": cmd.name, "Value": value, "Seq": seq}
        self.db.on_command(unix, user, cmd.id, float(value), seq)          # catches its own errors
        return 200, {"ok": True, "seq": seq}

    # ---- once per period -------------------------------------------------------------------

    def _on_tick(self) -> None:
        mono = time.monotonic()
        now = time.time()

        if not self.link.is_open and mono >= self._next_reopen_mono:
            self._open_link()

        self._update_loads(mono, now)
        self._write_outputs(mono, now)
        self.db.tick(now)                                  # catches its own errors

        slot = int(now) // self.cfg.rtc_period_s          # changes every minute with the default 60 s
        if slot != self._last_rtc_slot:
            self._last_rtc_slot = slot
            if self.link.is_open:
                self._send_rtc()

        if self.link.is_open and not self.silence_warned:
            reference = self.last_packet_mono if self.receiving else self.link_change_mono
            if mono - reference > self.cfg.silence_warn_s:
                log.warning("serial link open but no packets for %d s", self.cfg.silence_warn_s)
                self.silence_warned = True
                self.receiving = False

        for node, quiet in self.watch.check(mono):
            self._report_frozen(node, quiet, mono)

        self._periodic_reports(mono)

    def _update_loads(self, mono: float, now: float) -> None:
        """Loads model: powers + today's energies from the newest values, logged as virtual DB variables."""
        if self.loads is None:
            return
        try:
            self.loads.tick(self.store, mono, now)
            for var_id, value, valid in self.loads.db_values():
                self.db.on_value(var_id, value, valid, int(now))
        except Exception:                                  # a bug in the model must not stop the outputs
            self._log_once("loads", log.exception, "error in the loads model")

    def _report_frozen(self, node: str, quiet: float, mono: float) -> None:
        """Warn that a node's data stopped changing. The values may still look fresh: ELECON repeats its last
        stored values, so the node can be dead while its data arrives at the usual rate."""
        node_id = self.defs.nodes.get(node)
        tunnel = self.tunnel_nodes.get(node_id)
        count = sum(1 for d in self.defs.by_id.values() if d.producer == node)
        log.warning("node %s FROZEN: none of its %d variables has changed for %d s (limit %d s); VARS2 packets from it "
                    "last seen %s - the node may have stopped sending, its values shown are old",
                    node, count, quiet, self.watch.threshold_s(node),
                    "never" if tunnel is None else "%d s ago" % (mono - tunnel.last_mono))

    def _write_outputs(self, mono: float, now: float) -> None:
        unix = int(now)
        raw = self.store.snapshot()
        builders = {
            "uha.json": lambda: outputs.build_uha_json(raw, unix),
            "bms.json": lambda: outputs.build_bms_json(raw, unix),
            "uha2.json": lambda: outputs.build_uha2_json(self.store, self.defs, mono, unix,
                                                         self.loads.as_json() if self.loads else None),
            "uha_status.json": lambda: outputs.to_json_compact(status.build(self, unix, mono, raw)),
        }
        for name, build in builders.items():
            path = os.path.join(self.cfg.out_dir, name)
            try:
                outputs.write_atomic(path, build())
            except OSError as e:
                self.counters.write_errors += 1
                self._log_once("write " + name, log.error, "cannot write %s: %s", path, e)
            except Exception:
                self._log_once("build " + name, log.exception, "cannot build %s", name)

    # ---- summaries -------------------------------------------------------------------------

    def _delta(self, key: str, value: int) -> int:
        """Increase of a counter since the last summary."""
        change = value - self._reported.get(key, 0)
        self._reported[key] = value
        return change

    def _periodic_reports(self, mono: float) -> None:
        if mono >= self._next_error_summary:
            self._next_error_summary = mono + self.cfg.error_summary_s
            self._logged.clear()
            self._error_summary()
        if mono >= self._next_vars2_summary:
            self._next_vars2_summary = mono + self.cfg.vars2_summary_s
            self._vars2_summary(mono)
        if mono >= self._next_hourly:
            self._next_hourly = mono + 3600
            log.info("hourly: link %s, packets %d (tunnel %d, old ignored %d), VARS2 variables seen %d of %d, "
                     "checksum errors %d, reconnects %d, RTC syncs %d, RSS %d kB",
                     "up" if self.link.is_open else "down", self.parser.packets, self.counters.tunnel_packets,
                     self.counters.ignored_old_packets, len(self.store.v2), len(self.defs.by_id),
                     self.parser.checksum_errors, self.reconnects, self.counters.rtc_sent, status.rss_kb())

    def _error_summary(self) -> None:
        c = self.counters
        problems = {
            "checksum errors": self._delta("checksum", self.parser.checksum_errors),
            "length errors": self._delta("length", self.parser.length_errors),
            "unknown packet ids": self._delta("unknown", c.unknown_packets),
            "tunnel packets dropped": self._delta("drops", sum(c.tunnel_drops.values())),
            "tunnel packets from the wrong node": self._delta("producer", c.wrong_producer),
            "values clamped to int16": self._delta("clamped", self.store.clamped),
            "transmit errors": self._delta("tx", c.tx_errors),
            "output write errors": self._delta("write", c.write_errors),
            "log.txt write errors": self._delta("logfile", c.event_log_errors),
            "commands refused by the rate limit": self._delta("cmd rate", c.commands_rate_limited),
            "commands not sent (link down)": self._delta("cmd link", c.commands_link_down),
        }
        found = [f"{count} {what}" for what, count in problems.items() if count > 0]
        if found:
            log.warning("in the last %d s: %s", self.cfg.error_summary_s, ", ".join(found))

    def _vars2_summary(self, mono: float) -> None:
        """State of the VARS2 stream: how many variables are fresh, which are invalid, stale or never received."""
        health = self.store.vars2_health(mono)
        text = "VARS2 stream: %d of %d fresh" % (len(health["fresh"]), len(self.defs.by_id))
        for key in ("invalid", "stale", "never"):
            names = health[key]
            if names:
                text += "; %s %d (%s%s)" % (key, len(names), ", ".join(names[:6]), ", ..." if len(names) > 6 else "")
        log_function = log.warning if health["stale"] else log.info
        log_function("%s", text)
