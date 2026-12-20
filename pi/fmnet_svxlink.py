#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SvxLink-Anbindung für WebSDR FM-Funknetz-Aufzeichnung (eigenständige Implementierung).

Startet SvxLink als Kindprozess, empfängt 16 kHz PCM per UDP, parst Talker-Ereignisse.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from fmnet_config import FmnetAccount, FmnetChannel

SAMPLE_RATE = 16_000
FRAME_BYTES = 640
TG_SELECT_TIMEOUT = 2_000_000
SVXLINK_BIN = "svxlink"

# Ab 47600 – FMNetWeb nutzt typisch 47301/47302
DEFAULT_PORT_BASE = 47600

RE_LINE = {
    "established": re.compile(r"ReflectorLogic: Connection established to (\S+?):(\d+)"),
    "auth_ok": re.compile(r"ReflectorLogic: Authentication OK"),
    "codec": re.compile(r'ReflectorLogic: Using audio codec "([^"]+)"'),
    "no_codec": re.compile(r"ReflectorLogic: No supported codec"),
    "disconnected": re.compile(r"ReflectorLogic: Disconnected from (\S+?):(\d+): ?(.*)"),
    "server_error": re.compile(r"ReflectorLogic: Error message received from server: ?(.*)"),
    "select": re.compile(r"ReflectorLogic: Selecting TG #(\d+)"),
    "talker_start": re.compile(r"ReflectorLogic: Talker start on TG #(\d+): (\S+)"),
    "talker_stop": re.compile(r"ReflectorLogic: Talker stop on TG #(\d+): (\S+)"),
    "error": re.compile(r"\*\*\* ERROR(?:\[[^\]]*\])?: ?(.*)"),
}

EVENTS_TCL = """\
# Von WebSDR erzeugt – Änderungen werden überschrieben.
set ::script_path /usr/share/svxlink/events.tcl
source $::script_path
if {$::logic_name == "ReflectorLogic" || $::logic_name == "SimplexLogic"} {
  foreach p [info procs ::${::logic_name}::*] {
    proc $p args {}
  }
}
"""

EventCb = Callable[[str, dict[str, Any]], None]


def parse_line(line: str) -> Optional[tuple[str, tuple[str, ...]]]:
    for name, rx in RE_LINE.items():
        m = rx.search(line)
        if m:
            return name, m.groups()
    return None


def _q(value: str) -> str:
    return '"%s"' % str(value).replace('"', "")


@dataclass
class SvxPaths:
    root: Path

    @property
    def conf(self) -> Path:
        return self.root / "svxlink.conf"

    @property
    def node_info(self) -> Path:
        return self.root / "node_info.json"

    @property
    def events(self) -> Path:
        return self.root / "events.tcl"

    @property
    def sql_pty(self) -> Path:
        return self.root / "sql"

    @property
    def dtmf_pty(self) -> Path:
        return self.root / "dtmf"


def build_conf(
    *,
    account: FmnetAccount,
    channel: FmnetChannel,
    paths: SvxPaths,
    port_from_svx: int,
    port_to_svx: int,
) -> str:
    hosts = ",".join(h for h in account.servers if h)
    monitor = str(channel.tg)
    return f"""\
# Von WebSDR erzeugt – Änderungen werden überschrieben.
[GLOBAL]
LOGICS=SimplexLogic,ReflectorLogic
LINKS=ReflLink
CARD_SAMPLE_RATE={SAMPLE_RATE}
CARD_CHANNELS=1

[ReflLink]
CONNECT_LOGICS=SimplexLogic:9:,ReflectorLogic
DEFAULT_ACTIVE=1
TIMEOUT=0

[SimplexLogic]
TYPE=Simplex
RX=Rx1
TX=Tx1
CALLSIGN={_q(account.callsign)}
EVENT_HANDLER={paths.events}
DEFAULT_LANG=en_US
DTMF_CTRL_PTY={paths.dtmf_pty}
RGR_SOUND_DELAY=-1
SHORT_IDENT_INTERVAL=0
LONG_IDENT_INTERVAL=0

[ReflectorLogic]
TYPE=Reflector
HOSTS={hosts}
HOST_PORT={account.port}
CALLSIGN={_q(account.callsign)}
AUTH_KEY={_q(account.auth_key)}
DEFAULT_TG={channel.tg}
MONITOR_TGS={monitor}
TG_SELECT_TIMEOUT={TG_SELECT_TIMEOUT}
MUTE_FIRST_TX_LOC=0
MUTE_FIRST_TX_REM=0
NODE_INFO_FILE={paths.node_info}
EVENT_HANDLER={paths.events}
DEFAULT_LANG=en_US

[Rx1]
TYPE=Local
AUDIO_DEV=udp:127.0.0.1:{port_to_svx}
AUDIO_CHANNEL=0
SQL_DET=PTY
PTY_PATH={paths.sql_pty}
SQL_START_DELAY=0
SQL_DELAY=0
SQL_HANGTIME=0
DTMF_DEC_TYPE=NONE
DEEMPHASIS=0
PEAK_METER=0

[Tx1]
TYPE=Local
AUDIO_DEV=udp:127.0.0.1:{port_from_svx}
AUDIO_CHANNEL=0
PTT_TYPE=NONE
TX_DELAY=0
PREEMPHASIS=0
"""


def write_svx_files(
    *,
    account: FmnetAccount,
    channel: FmnetChannel,
    paths: SvxPaths,
    port_from_svx: int,
    port_to_svx: int,
) -> None:
    paths.root.mkdir(parents=True, exist_ok=True)
    os.chmod(str(paths.root), 0o700)
    node = {
        "Mode": "FM",
        "Type": "3",
        "Verbund": "FM-Funknetz",
        "DefaultTG": str(channel.tg),
        "Frontend": "WebSDR",
    }
    for path, text in (
        (
            paths.conf,
            build_conf(
                account=account,
                channel=channel,
                paths=paths,
                port_from_svx=port_from_svx,
                port_to_svx=port_to_svx,
            ),
        ),
        (paths.node_info, json.dumps(node, ensure_ascii=False, indent=1)),
        (paths.events, EVENTS_TCL),
    ):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(str(tmp), 0o600)
        os.replace(str(tmp), str(path))


@dataclass
class FmnetSvxSession:
    """SvxLink + UDP-Empfang für einen Worker-Plan."""

    account: FmnetAccount
    channel: FmnetChannel
    work_dir: Path
    port_from_svx: int
    port_to_svx: int
    on_event: EventCb
    on_pcm: Callable[[bytes], None]
    log: Any

    _stop: threading.Event = field(default_factory=threading.Event, init=False)
    _proc: Optional[subprocess.Popen[str]] = field(default=None, init=False)
    _threads: list[threading.Thread] = field(default_factory=list, init=False)
    _backoff_s: float = field(default=2.0, init=False)

    def start(self) -> None:
        if not shutil.which(SVXLINK_BIN):
            self.log.error("SvxLink nicht installiert (%s)", SVXLINK_BIN)
            return
        self._stop.clear()
        t = threading.Thread(target=self._run_loop, name=f"fmnet-svx-{self.account.id}", daemon=True)
        t.start()
        self._threads.append(t)
        t_udp = threading.Thread(target=self._udp_loop, name=f"fmnet-udp-{self.account.id}", daemon=True)
        t_udp.start()
        self._threads.append(t_udp)

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass

    def _run_loop(self) -> None:
        paths = SvxPaths(self.work_dir)
        while not self._stop.is_set():
            write_svx_files(
                account=self.account,
                channel=self.channel,
                paths=paths,
                port_from_svx=self.port_from_svx,
                port_to_svx=self.port_to_svx,
            )
            try:
                self._proc = subprocess.Popen(
                    [SVXLINK_BIN, "--config", str(paths.conf)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
            except OSError as exc:
                self.log.error("SvxLink start: %s", exc)
                time.sleep(min(self._backoff_s, 60))
                self._backoff_s = min(self._backoff_s * 1.5, 60)
                continue
            assert self._proc.stdout is not None
            started = time.time()
            for line in self._proc.stdout:
                if self._stop.is_set():
                    break
                line = line.rstrip()
                if not line:
                    continue
                ev = parse_line(line)
                if ev:
                    self._dispatch(ev[0], ev[1])
                elif "already registered" in line.lower():
                    self.on_event(
                        "fatal",
                        {"reason": "already_registered", "line": line},
                    )
                    self._stop.set()
                    break
            rc = self._proc.wait()
            self.log.warning(
                "SvxLink beendet (exit %s) Konto %s – Neustart in %.0fs",
                rc,
                self.account.id,
                self._backoff_s,
            )
            if time.time() - started > 30:
                self._backoff_s = 2.0
            if self._stop.is_set():
                break
            time.sleep(self._backoff_s)
            self._backoff_s = min(self._backoff_s * 1.5, 60)

    def _dispatch(self, name: str, groups: tuple[str, ...]) -> None:
        if name in ("talker_start", "talker_stop"):
            self.on_event(
                name,
                {"tg": int(groups[0]), "callsign": groups[1]},
            )
            return
        if name == "select":
            self.on_event(name, {"tg": int(groups[0])})
            return
        if name == "established":
            self.on_event(name, {"host": groups[0], "port": groups[1]})
            return
        if name == "disconnected":
            self.on_event(name, {"host": groups[0], "port": groups[1], "msg": groups[2]})
            return
        if name == "server_error":
            self.on_event(name, {"msg": groups[0]})
            return
        if name == "codec":
            self.on_event(name, {"codec": groups[0]})
            return
        if name in ("auth_ok", "no_codec"):
            self.on_event(name, {})
            return
        if name == "error":
            self.on_event(name, {"msg": groups[0]})

    def _udp_loop(self) -> None:
        import socket

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", self.port_from_svx))
        except OSError as exc:
            self.log.error("UDP %d: %s", self.port_from_svx, exc)
            return
        sock.settimeout(0.5)
        while not self._stop.is_set():
            try:
                data, _addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if data:
                self.on_pcm(data)
        sock.close()