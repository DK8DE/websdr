#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Optionaler Dienst: lokales Touchdisplay + USB-Live-Audio.

Steuer-API nur auf 127.0.0.1:8091 (/status, /reload, /control, /test-tone).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

# bin/ auf sys.path
_BIN = Path(__file__).resolve().parent
if str(_BIN) not in sys.path:
    sys.path.insert(0, str(_BIN))

from config_loader import load_config  # noqa: E402
from local_audio.audio_devices import list_output_devices, resolve_device  # noqa: E402
from local_audio.audio_output import AlsaOutputSink  # noqa: E402
from local_audio.file_player import FilePlayer  # noqa: E402
from local_audio.live_stream import fetch_live_spectrum, fetch_live_status  # noqa: E402
from sd_notify import ready as sd_ready  # noqa: E402
from sd_notify import stopping as sd_stopping  # noqa: E402
from sd_notify import watchdog as sd_watchdog  # noqa: E402
from sd_notify import watchdog_interval_s  # noqa: E402
from touchdisplay.display_app import DisplayApp  # noqa: E402
from touchdisplay.display_config import (  # noqa: E402
    get_local_audio_cfg,
    get_touchdisplay_cfg,
    panel_wanted,
)

log = logging.getLogger("websdr.local_panel")

PANEL_HOST = "127.0.0.1"
PANEL_PORT = int(os.environ.get("WEBSDR_PANEL_PORT", "8091"))
RUNTIME_STATE_NAME = "local_audio_state.json"


class LocalPanel:
    def __init__(self, config_path: Optional[Path] = None) -> None:
        self.config_path = Path(config_path) if config_path else None
        self.cfg_raw: dict[str, Any] = {}
        self.audio = AlsaOutputSink(on_runtime_change=self._on_audio_runtime_change)
        self.file_player = FilePlayer(self.audio)
        self.display: Optional[DisplayApp] = None
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._stop = threading.Event()
        self._persist_timer: Optional[threading.Timer] = None
        self._persist_lock = threading.Lock()
        self._pending_runtime: Optional[dict[str, Any]] = None
        self._stopped = False

    def load(self) -> dict[str, Any]:
        cfg = load_config(self.config_path)
        self.config_path = cfg.path
        self.cfg_raw = dict(cfg.raw)
        return self.cfg_raw

    def _runtime_state_path(self) -> Optional[Path]:
        if not self.config_path:
            return None
        return Path(self.config_path).expanduser().resolve().parent / RUNTIME_STATE_NAME

    def _load_runtime_state(self) -> dict[str, Any]:
        path = self._runtime_state_path()
        if not path or not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as e:
            log.warning("Audio-Laufzeitzustand lesen: %s", e)
            return {}

    def _write_runtime_state(self, st: dict[str, Any]) -> None:
        path = self._runtime_state_path()
        if not path:
            return
        try:
            volume = max(0, min(100, int(st.get("volume", 50))))
        except (TypeError, ValueError):
            volume = 50
        muted = bool(st.get("muted"))
        # Bestehende Display-Seite nicht überschreiben
        prev: dict[str, Any] = {}
        try:
            if path.is_file():
                raw_prev = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw_prev, dict):
                    prev = raw_prev
        except Exception:
            prev = {}
        payload = {
            "monitored_relays": [str(x) for x in (st.get("monitored_relays") or []) if str(x).strip()],
            "muted": muted,
            "volume": volume,
        }
        if "display_page" in prev:
            payload["display_page"] = prev.get("display_page")
        if "display_wf_page" in prev:
            payload["display_wf_page"] = prev.get("display_wf_page")
        if "display_player_page" in prev:
            payload["display_player_page"] = prev.get("display_player_page")
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        except Exception as e:
            log.warning("Audio-Laufzeitzustand speichern: %s", e)
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return
        # Lautstärke auch in config.json halten, damit das Formular denselben Wert zeigt
        self._sync_volume_to_config(volume)

    def _sync_volume_to_config(self, volume: int) -> None:
        path = self.config_path
        if not path:
            return
        path = Path(path).expanduser().resolve()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            la = data.get("local_audio")
            if not isinstance(la, dict):
                la = {}
            if int(la.get("volume", -1)) == int(volume):
                return
            la = dict(la)
            la["volume"] = int(volume)
            data["local_audio"] = la
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
            if isinstance(self.cfg_raw.get("local_audio"), dict):
                self.cfg_raw["local_audio"]["volume"] = int(volume)
            else:
                self.cfg_raw["local_audio"] = {"volume": int(volume)}
        except Exception as e:
            log.debug("Lautstärke in Config schreiben: %s", e)

    def _on_audio_runtime_change(self, st: dict[str, Any]) -> None:
        """Play-Liste / Mute / Lautstärke speichern (kurz debouncen bei Serienänderungen)."""
        with self._persist_lock:
            self._pending_runtime = dict(st)
            if self._persist_timer is not None:
                try:
                    self._persist_timer.cancel()
                except Exception:
                    pass
            # Kurz entprellen, aber schnell genug für Neustarts nach dem Antippen
            t = threading.Timer(0.12, self._flush_runtime_state)
            t.daemon = True
            self._persist_timer = t
            t.start()

    def _flush_runtime_state(self) -> None:
        with self._persist_lock:
            st = self._pending_runtime
            self._pending_runtime = None
            self._persist_timer = None
        if st:
            self._write_runtime_state(st)

    def apply_audio_cfg(self) -> None:
        la = get_local_audio_cfg(self.cfg_raw)
        runtime = self._load_runtime_state()
        # Runtime (Display/Live) hat Vorrang vor dem Formularwert
        volume = int(la.get("volume", 50))
        if "volume" in runtime:
            try:
                volume = max(0, min(100, int(runtime.get("volume", volume))))
            except (TypeError, ValueError):
                pass
        muted = bool(runtime["muted"]) if "muted" in runtime else False
        self.audio._persist_suppress = True
        try:
            self.audio.configure(
                device=str(la.get("device") or ""),
                volume=volume,
                latency_ms=int(la.get("latency_ms", 100)),
            )
            self.file_player.configure(device=str(la.get("device") or ""), volume=volume)
            self.file_player.set_mute(muted)
            if not la.get("enabled"):
                self.audio.stop()
                self.file_player.stop()
                return
            self.audio.set_mute(muted)
            monitored = runtime.get("monitored_relays")
            if isinstance(monitored, list):
                try:
                    from fmnet_config import configured_relay_ids

                    valid = configured_relay_ids(self.cfg_raw)
                    cleaned = [str(x) for x in monitored if str(x).strip() in valid]
                except Exception:
                    cleaned = [str(x) for x in monitored]
                if cleaned != [str(x) for x in monitored]:
                    st = dict(self.audio.status())
                    st["monitored_relays"] = cleaned
                    self._write_runtime_state(st)
                    log.info(
                        "Mithören bereinigt: unbekannte Relais entfernt (%d → %d)",
                        len(monitored),
                        len(cleaned),
                    )
                # Gespeicherte Auswahl (auch leer) hat Vorrang vor Autostart
                self.audio.set_monitored(cleaned)
                return
            if la.get("autostart_playback"):
                rid = str(la.get("default_relay") or "").strip()
                if not rid:
                    relays = self.cfg_raw.get("relays") or []
                    for r in relays:
                        if isinstance(r, dict) and r.get("enabled", True):
                            rid = str(r.get("id") or "")
                            break
                if rid and not self.audio.status().get("playing"):
                    self.audio.play(rid)
        finally:
            self.audio._persist_suppress = False

    def start_display_if_needed(self) -> None:
        td = get_touchdisplay_cfg(self.cfg_raw)
        if not td.get("enabled"):
            if self.display:
                self.display.stop()
                self.display = None
            return
        if self.display and self.display.ok:
            self.display.reload(self.cfg_raw)
            return
        if self.display:
            self.display.stop()
            self.display = None
        app = DisplayApp(
            self.cfg_raw,
            audio_ctl=self.audio,
            file_player=self.file_player,
            status_provider=fetch_live_status,
            spectrum_provider=fetch_live_spectrum,
            config_path=self.config_path,
        )
        if app.start():
            self.display = app
        else:
            log.warning("Touchdisplay start fehlgeschlagen: %s", app.status().get("error"))

    def reload(self) -> dict[str, Any]:
        # Offene Lautstärke-/Mute-/Play-Änderungen zuerst auf Disk schreiben
        with self._persist_lock:
            if self._persist_timer is not None:
                try:
                    self._persist_timer.cancel()
                except Exception:
                    pass
                self._persist_timer = None
            pending = self._pending_runtime
            self._pending_runtime = None
        if pending is not None:
            self._write_runtime_state(pending)
        else:
            self._write_runtime_state(self.audio.status())
        self.load()
        self.apply_audio_cfg()
        self.start_display_if_needed()
        return self.status()

    def status(self) -> dict[str, Any]:
        la = get_local_audio_cfg(self.cfg_raw)
        td = get_touchdisplay_cfg(self.cfg_raw)
        devices = [d.as_dict() for d in list_output_devices()]
        resolved = resolve_device(str(la.get("device") or ""))
        hw = {
            "spi": Path("/dev/spidev0.0").exists() or Path("/dev/spidev0.1").exists(),
            "i2c": Path("/dev/i2c-1").exists(),
            "i2c_addr_0x38": False,
        }
        if hw["i2c"]:
            try:
                from smbus2 import SMBus

                bus = SMBus(1)
                try:
                    bus.read_byte_data(0x38, 0x02)
                    hw["i2c_addr_0x38"] = True
                except Exception:
                    pass
                finally:
                    bus.close()
            except Exception:
                pass
        return {
            "ok": True,
            "wanted": panel_wanted(self.cfg_raw),
            "local_audio": {
                **la,
                "runtime": self.audio.status(),
                "devices": devices,
                "device_resolved": resolved.as_dict() if resolved else None,
                "device_missing": bool(la.get("device")) and resolved is None,
            },
            "touchdisplay": {
                **{k: td[k] for k in td},
                "runtime": self.display.status() if self.display else {"ok": False, "enabled": td.get("enabled")},
            },
            "hardware": hw,
            "live": fetch_live_status(),
            "config_path": str(self.config_path or ""),
        }

    def control(self, body: dict[str, Any]) -> dict[str, Any]:
        action = str(body.get("action") or "").strip().lower()
        if action == "play":
            rid = str(body.get("relay_id") or "").strip()
            if rid:
                self.audio.play(rid)
        elif action == "stop":
            self.audio.stop()
        elif action == "switch":
            rid = str(body.get("relay_id") or "").strip()
            if rid:
                self.audio.switch_relay(rid)
        elif action in ("monitor", "toggle-monitor"):
            rid = str(body.get("relay_id") or "").strip()
            if rid:
                self.audio.toggle_monitor(rid)
        elif action == "volume":
            self.audio.set_volume(int(body.get("volume", 50)))
        elif action == "mute":
            if "muted" in body:
                self.audio.set_mute(bool(body.get("muted")))
            else:
                self.audio.toggle_mute()
        else:
            return {"ok": False, "error": f"unknown action: {action}"}
        return {"ok": True, "audio": self.audio.status()}

    def test_tone(self, seconds: float = 1.5) -> dict[str, Any]:
        la = get_local_audio_cfg(self.cfg_raw)
        self.audio.configure(
            device=str(la.get("device") or ""),
            volume=int(la.get("volume", 50)),
            latency_ms=int(la.get("latency_ms", 100)),
        )
        self.audio.play_test_tone(seconds)
        return {"ok": True, "audio": self.audio.status()}

    def start(self) -> None:
        self.load()
        self.apply_audio_cfg()
        self.start_display_if_needed()
        panel = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                log.debug("panel http: " + fmt, *args)

            def _read_json(self) -> dict:
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0:
                    return {}
                raw = self.rfile.read(n)
                try:
                    return json.loads(raw.decode("utf-8"))
                except Exception:
                    return {}

            def _send(self, code: int, obj: dict) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path == "/status":
                    self._send(200, panel.status())
                else:
                    self._send(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                body = self._read_json()
                if path == "/reload":
                    self._send(200, panel.reload())
                elif path == "/control":
                    self._send(200, panel.control(body))
                elif path == "/test-tone":
                    sec = float(body.get("seconds", 1.5))
                    self._send(200, panel.test_tone(sec))
                else:
                    self._send(404, {"ok": False, "error": "not found"})

        self._httpd = ThreadingHTTPServer((PANEL_HOST, PANEL_PORT), Handler)
        log.info("Local-Panel API auf http://%s:%d", PANEL_HOST, PANEL_PORT)
        t = threading.Thread(target=self._httpd.serve_forever, name="panel-http", daemon=True)
        t.start()

    def stop(self) -> None:
        """Einmalig beenden. Zweitruf (Signal + finally) darf die Mithören-Liste nicht leeren."""
        with self._persist_lock:
            if self._stopped:
                return
            self._stopped = True
            if self._persist_timer is not None:
                try:
                    self._persist_timer.cancel()
                except Exception:
                    pass
                self._persist_timer = None
            pending = self._pending_runtime
            self._pending_runtime = None
        self._stop.set()
        # Zuerst Zustand sichern – danach leert shutdown() die Liste nur im RAM.
        # Ohne Idempotenz würde ein zweites stop() die leere Liste auf Disk schreiben
        # (SIGTERM-Handler + finally nach sys.exit) und Mithören nach Neustart verlieren.
        try:
            self._write_runtime_state(pending if pending is not None else self.audio.status())
        except Exception:
            pass
        self.audio._persist_suppress = True
        if self._httpd:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
            self._httpd = None
        if self.display:
            try:
                self.display.stop()
            except Exception:
                pass
            self.display = None
        try:
            self.audio.shutdown()
        except Exception:
            pass


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg_path = None
    args = sys.argv[1:]
    if "--config" in args:
        i = args.index("--config")
        if i + 1 < len(args):
            cfg_path = Path(args[i + 1])
    elif os.environ.get("WEBSDR_CONFIG"):
        cfg_path = Path(os.environ["WEBSDR_CONFIG"])

    panel = LocalPanel(cfg_path)
    try:
        raw = panel.load()
    except Exception as e:
        log.error("Config laden fehlgeschlagen: %s", e)
        return 1

    if not panel_wanted(raw):
        log.info("local_audio und touchdisplay deaktiviert – beende.")
        # Type=notify: READY senden, sonst hängt systemd bis TimeoutStart
        sd_ready()
        return 0

    panel.start()
    sd_ready()
    wd_every = watchdog_interval_s() or 30.0
    exit_code = 0

    def _shutdown(signum: int, _frame: Any) -> None:
        log.info("Signal %s – beende Local-Panel", signum)
        sd_stopping()
        # Nur stop setzen/aufräumen – kein sys.exit hier.
        # Sonst läuft finally → stop() ein zweites Mal und würde nach
        # audio.shutdown() eine leere Mithören-Liste speichern.
        panel.stop()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    def _force_exit_soon(code: int = 1, delay_s: float = 4.0) -> None:
        """SPI-Hang kann stop()/join blockieren – nach Delay hart beenden."""

        def _boom() -> None:
            time.sleep(delay_s)
            log.error("Display-Neustart: hartes Prozessende (SPI evtl. blockiert)")
            os._exit(code)

        threading.Thread(target=_boom, name="display-force-exit", daemon=True).start()

    try:
        while not panel._stop.is_set():
            # Touchdisplay-Thread tot / SPI-Hang → Watchdog nicht mehr pingen → systemd restart
            disp = panel.display
            if disp is not None:
                thr = getattr(disp, "_thread", None)
                alive = thr is None or thr.is_alive()
                healthy = True
                # Enger: echtes SPI-OK muss innerhalb ~25–40 s kommen
                try:
                    healthy = bool(disp.healthy(max_blit_idle_s=max(20.0, wd_every * 1.5)))
                except Exception:
                    healthy = disp.ok and alive
                if disp.ok and thr is not None and not thr.is_alive():
                    log.error("Touchdisplay-Thread gestorben – Neustart")
                    try:
                        from notify_telegram import alert_restart

                        alert_restart("display", "Touchdisplay-Thread ist gestorben.")
                    except Exception:
                        pass
                    exit_code = 1
                    _force_exit_soon(1)
                    break
                if not healthy:
                    log.error(
                        "Touchdisplay hängt (kein SPI/Blit-Fortschritt) – Neustart"
                    )
                    try:
                        from notify_telegram import alert_restart

                        alert_restart(
                            "display",
                            "Touchdisplay SPI/Render ohne Fortschritt – Neustart.",
                        )
                    except Exception:
                        pass
                    exit_code = 1
                    _force_exit_soon(1)
                    break
                if healthy:
                    sd_watchdog()
            else:
                sd_watchdog()
            time.sleep(wd_every)
    finally:
        sd_stopping()
        panel.stop()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
