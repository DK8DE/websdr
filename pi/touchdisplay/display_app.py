#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Touchdisplay-Renderloop: Dirty-Rects, Standby, Wake-on-Touch."""

from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .display_config import get_touchdisplay_cfg
from .ft6336u import FT6336U, TouchEvent
from .st7796 import ST7796
from .theme import Theme
from . import widgets

log = logging.getLogger("websdr.touchdisplay")

try:
    from PIL import Image, ImageDraw
except Exception:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore


def _to_rgb565(img) -> bytes:
    """PIL-RGB -> RGB565 big-endian (numpy, ~2 ms; Fallback: reine Python-Schleife)."""
    try:
        import numpy as np

        a = np.asarray(img, dtype=np.uint16)
        v = ((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)
        return v.astype(">u2").tobytes()
    except Exception:
        raw = img.tobytes("raw", "RGB")
        out = bytearray(len(raw) // 3 * 2)
        j = 0
        for i in range(0, len(raw), 3):
            c = ((raw[i] & 0xF8) << 8) | ((raw[i + 1] & 0xFC) << 3) | (raw[i + 2] >> 3)
            out[j] = (c >> 8) & 0xFF
            out[j + 1] = c & 0xFF
            j += 2
        return bytes(out)


class DisplayApp:
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        audio_ctl: Any = None,
        status_provider: Optional[Callable[[], dict]] = None,
        config_path: Optional[str | Path] = None,
    ) -> None:
        self._raw_cfg = cfg
        self.td = get_touchdisplay_cfg(cfg)
        self.audio = audio_ctl
        self.status_provider = status_provider or (lambda: {})
        self._config_path = Path(config_path) if config_path else None
        self._cfg_mtime: float = -1.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lcd: Optional[ST7796] = None
        self._touch: Optional[FT6336U] = None
        self._theme: Optional[Theme] = None
        self._hits: list[widgets.HitRect] = []
        self._scroll = 0
        self._auto_scroll_to: Optional[float] = None
        self._last_active_id = ""
        self._standby = False
        self._wake_t = 0.0
        self._wake_evt = threading.Event()
        self._wake_lock = threading.Lock()
        self._dirty = threading.Event()
        self._dragging = False
        self._drag_x0 = self._drag_y0 = self._drag_last = 0
        self._samples: list[tuple[float, int]] = []
        self._vel = 0.0
        self._relay_cache: tuple[list[dict], bool] = ([], False)
        self._relay_cache_t = 0.0
        self._last_frame_t = time.time()
        self._int_usable = False
        self._last_activity = time.time()
        self._last_frame_hash = b""
        self._ok = False
        self._error = ""
        self._lock = threading.Lock()
        self._sync_cfg_from_disk(force=True)

    @property
    def ok(self) -> bool:
        return self._ok

    def status(self) -> dict:
        return {
            "ok": self._ok,
            "standby": self._standby,
            "error": self._error,
            "enabled": bool(self.td.get("enabled")),
            "lcd": bool(self._lcd and self._lcd.ok),
            "touch": bool(self._touch and self._touch.ok),
        }

    def reload(self, cfg: dict[str, Any]) -> None:
        self._raw_cfg = cfg
        self.td = get_touchdisplay_cfg(cfg)
        if self._config_path:
            try:
                self._cfg_mtime = float(Path(self._config_path).stat().st_mtime)
            except OSError:
                pass
        if self._lcd and self._lcd.ok:
            self._lcd.set_brightness(int(self.td.get("brightness", 80)))
        player = cfg.get("player") if isinstance(cfg.get("player"), dict) else {}
        self._theme = Theme(self.td.get("theme", "dark"), player)
        # Relais-Reihenfolge sofort neu aufbauen
        self._relay_cache_t = 0.0
        self._dirty.set()

    def _sync_cfg_from_disk(self, *, force: bool = False) -> bool:
        """Config von Disk lesen, sobald sich die Datei ändert (Drag&Drop-Reihenfolge)."""
        path = self._config_path
        if path is None:
            return False
        try:
            mtime = float(Path(path).stat().st_mtime)
        except OSError:
            return False
        if not force and mtime == self._cfg_mtime:
            return False
        try:
            from config_loader import load_config

            cfg = load_config(path)
            self._raw_cfg = dict(cfg.raw)
            self.td = get_touchdisplay_cfg(self._raw_cfg)
            self._cfg_mtime = mtime
            self._relay_cache_t = 0.0
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("Display Config-Reload: %s", exc)
            return False

    def start(self) -> bool:
        if not self.td.get("enabled"):
            self._error = "Touchdisplay deaktiviert"
            return False
        if Image is None:
            self._error = "Pillow fehlt"
            log.error(self._error)
            return False
        player = self._raw_cfg.get("player") if isinstance(self._raw_cfg.get("player"), dict) else {}
        self._theme = Theme(self.td.get("theme", "dark"), player)
        self._lcd = ST7796(
            width=int(self.td["width"]),
            height=int(self.td["height"]),
            spi_bus=int(self.td["spi_bus"]),
            spi_cs=int(self.td["spi_cs"]),
            spi_speed_hz=int(self.td["spi_speed_hz"]),
            dc_pin=int(self.td["dc_pin"]),
            rst_pin=int(self.td["rst_pin"]),
            led_pin=int(self.td["led_pin"]),
            rotation=int(self.td["rotation"]),
            led_active_low=bool(self.td.get("led_active_low", False)),
            invert=bool(self.td.get("invert", True)),
        )
        if not self._lcd.open():
            self._error = "ST7796 nicht erreichbar"
            return False
        # Zuerst bei ausgeschaltetem Backlight den alten GRAM-Inhalt löschen.
        # Sonst blitzt beim Einschalten die Oberfläche vom vorherigen Prozess auf.
        self._lcd.fill(self._theme.c565["bg"])
        show_boot = self._claim_boot_screen()
        boot_shown_at = 0.0
        if show_boot:
            self._render_boot_screen()
            boot_shown_at = time.monotonic()
            self._lcd.set_brightness(int(self.td.get("brightness", 80)))
        self._touch = FT6336U(
            i2c_bus=int(self.td["i2c_bus"]),
            i2c_addr=int(self.td["i2c_addr"]),
            int_pin=int(self.td["touch_int_pin"]),
            rst_pin=int(self.td["touch_rst_pin"]),
            width=int(self.td["width"]),
            height=int(self.td["height"]),
            rotation=int(self.td["rotation"]),
        )
        if not self._touch.open():
            log.warning("Touch nicht verfügbar – GUI läuft ohne Eingabe")
        else:
            self._touch.set_callback(self._on_touch)
            self._touch.start()
        if not show_boot:
            # Bei Dienst-/Theme-Neustart die neue Oberfläche vollständig im
            # Dunkeln rendern und erst danach das Backlight einschalten.
            try:
                self._render()
            except Exception as e:
                log.debug("Startbild rendern: %s", e)
            self._lcd.set_brightness(int(self.td.get("brightness", 80)))
        elif boot_shown_at:
            # Bootanzeige mindestens drei Sekunden sichtbar lassen.
            remaining = 3.0 - (time.monotonic() - boot_shown_at)
            if remaining > 0:
                time.sleep(remaining)
        self._ok = True
        self._last_activity = time.time()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="touchdisplay", daemon=True)
        self._thread.start()
        return True

    def _render_boot_screen(self) -> None:
        if not self._lcd or not self._lcd.ok or self._theme is None or Image is None or ImageDraw is None:
            return
        try:
            w, h = int(self.td["width"]), int(self.td["height"])
            img = Image.new("RGB", (w, h), self._theme.rgb("bg"))
            draw = ImageDraw.Draw(img)
            title = "WebSDR booting"
            callsign = str(self.td.get("callsign") or "DK8DE").strip() or "DK8DE"
            subtitle = f"by {callsign}"
            widgets.draw_text_centered(
                draw, (20, h // 2 - 48, w - 20, h // 2),
                title, self._theme.font_xl, self._theme.rgb("text"),
            )
            widgets.draw_text_centered(
                draw, (20, h // 2 + 2, w - 20, h // 2 + 34),
                subtitle, self._theme.font_md, self._theme.rgb("accent"),
            )
            self._lcd.update_rect(0, 0, w, h, _to_rgb565(img))
            log.info("Bootanzeige sichtbar: %s / %s", title, subtitle)
        except Exception as e:
            log.debug("Bootanzeige: %s", e)

    @staticmethod
    def _claim_boot_screen(max_uptime_seconds: float = 180.0) -> bool:
        """Pro Linux-Boot genau einmal anzeigen; Dienstneustarts überspringen."""
        try:
            with open("/proc/uptime", "r", encoding="ascii") as f:
                uptime = float(f.read().split()[0])
            if uptime > max_uptime_seconds:
                return False
            with open("/proc/sys/kernel/random/boot_id", "r", encoding="ascii") as f:
                boot_id = f.read().strip()
            marker = "/tmp/websdr-display-boot-id"
            try:
                with open(marker, "r", encoding="ascii") as f:
                    if f.read().strip() == boot_id:
                        return False
            except OSError:
                pass
            with open(marker, "w", encoding="ascii") as f:
                f.write(boot_id)
            return True
        except Exception:
            return False

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        if self._touch:
            try:
                self._touch.close()
            except Exception:
                pass
            self._touch = None
        if self._lcd:
            try:
                self._lcd.close()
            except Exception:
                pass
            self._lcd = None
        self._ok = False

    def _enter_standby(self) -> None:
        if self._standby:
            return
        self._standby = True
        if self._lcd:
            try:
                self._lcd.sleep()  # Display aus + Backlight aus (Helligkeit bleibt gespeichert)
            except Exception:
                pass
        self._wake_evt.clear()
        # INT als Wecksignal nur nutzen, wenn die Leitung im Ruhezustand HIGH ist
        self._int_usable = bool(self._touch and not self._touch.int_active())
        log.info("Display Standby")

    def _active_speech_relay(self) -> str:
        """Relais-ID, die gerade mitgehört wird und offen/sprechend ist; sonst leer."""
        if not self.audio:
            return ""
        try:
            st = self.audio.status()
        except Exception:
            return ""
        if not st.get("playing"):
            return ""
        return str(st.get("relay_id") or "").strip()

    def _wake(self, *, from_speech: bool = False) -> None:
        with self._wake_lock:
            if not self._standby:
                return
            self._last_activity = time.time()
            self._wake_t = time.time()
            if self._lcd:
                try:
                    self._lcd.wake()
                except Exception as e:
                    log.warning("Display wake: %s", e)
            self._standby = False
            self._last_frame_hash = b""
            if from_speech:
                # Nach Aufwachen durch Sprache erneut zur aktiven Zeile zentrieren
                self._last_active_id = ""
            self._wake_evt.set()
            log.info("Display aufgewacht%s", " (Sprache)" if from_speech else "")

    def _on_touch(self, ev: TouchEvent) -> None:
        if self._standby:
            # jede Berührung weckt (nur der Touch-Thread liest den Chip)
            if self.td.get("wake_on_touch", True):
                self._wake()
            return
        # Antippen, das das Display geweckt hat, nicht als Bedienung werten
        if time.time() - self._wake_t < 0.6:
            self._last_activity = time.time()
            return
        now = time.time()
        self._last_activity = now
        # --- Liste per Touch schieben (Pixel-Scroll mit Auslauf) ---
        if ev.kind == "down":
            self._vel = 0.0
            self._dragging = False
            self._auto_scroll_to = None
            self._drag_x0, self._drag_y0 = ev.x, ev.y
            self._drag_last = ev.y
            self._samples = [(now, ev.y)]
            return
        if ev.kind == "move":
            if not self._dragging:
                dy0 = ev.y - self._drag_y0
                dx0 = ev.x - self._drag_x0
                if abs(dy0) > 8 and abs(dy0) > abs(dx0):
                    self._dragging = True
                    self._auto_scroll_to = None
            if self._dragging:
                self._scroll -= ev.y - self._drag_last
                self._drag_last = ev.y
                self._samples.append((now, ev.y))
                self._samples = [s for s in self._samples if now - s[0] <= 0.12]
                self._dirty.set()
            return
        if ev.kind == "up":
            if self._dragging and len(self._samples) >= 2:
                t0, y0 = self._samples[0]
                t1, y1 = self._samples[-1]
                if t1 - t0 > 0.02:
                    v = -(y1 - y0) / (t1 - t0)  # px/s (Scroll-Richtung)
                    self._vel = max(-2500.0, min(2500.0, v)) if abs(v) > 120 else 0.0
                    if self._vel:
                        self._dirty.set()
            return
        if ev.kind == "scroll":
            return
        if ev.kind != "tap" or self._dragging:
            return
        hit = None
        with self._lock:
            for h in self._hits:
                if h.contains(ev.x, ev.y):
                    hit = h
                    break
        if hit is None:
            return
        self._handle_hit(hit)
        time.sleep(0.05)  # Zustand (Play/Lautstärke) übernehmen lassen
        self._dirty.set()  # Anzeige sofort aktualisieren

    def _handle_hit(self, hit: widgets.HitRect) -> None:
        audio = self.audio
        if hit.name == "relay" and audio is not None:
            rid = str(hit.payload or "")
            if rid.startswith("demo-"):
                return  # Fake-Relais (Scroll-Test) nicht abspielen
            audio.toggle_monitor(rid)
        elif hit.name == "play_toggle" and audio is not None:
            st = audio.status()
            if st.get("playing"):
                audio.stop()
            else:
                rid = st.get("relay_id") or ""
                if not rid:
                    live = self.status_provider()
                    relays = live.get("relays") or live.get("channels") or []
                    if isinstance(relays, dict):
                        relays = list(relays.values())
                    if relays:
                        rid = str(relays[0].get("id") or "")
                if rid:
                    audio.play(rid)
        elif hit.name == "vol_up" and audio is not None:
            v = min(100, int(audio.status().get("volume", 50)) + 5)
            audio.set_volume(v)
        elif hit.name == "vol_down" and audio is not None:
            v = max(0, int(audio.status().get("volume", 50)) - 5)
            audio.set_volume(v)
        elif hit.name == "mute" and audio is not None:
            audio.toggle_mute()

    @staticmethod
    def _relay_rank(cfg_relays: list) -> dict[str, int]:
        """Config-Reihenfolge (Drag&Drop): Ausgabe, dann Eingabe darunter – nicht A–Z."""
        rank: dict[str, int] = {}
        i = 0
        for r in cfg_relays:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id") or "").strip()
            if not rid:
                continue
            rank[rid] = i
            i += 1
            rank[f"{rid}-in"] = i
            i += 1
        return rank

    def _collect_relays(self) -> tuple[list[dict], bool]:
        # Reihenfolge aus aktueller config.json (nicht Hub-Registrierungsreihenfolge)
        self._sync_cfg_from_disk()
        live = self.status_provider()
        sdr_ok = bool(live)
        relays = live.get("relays") or live.get("channels") or live.get("status") or []
        if isinstance(relays, dict):
            relays = list(relays.values())
        # LiveHub /status liefert oft {channels: [...]} oder flaches dict
        if not relays and isinstance(live, dict):
            # Versuche Liste aus Werten mit id/name
            cand = []
            for v in live.values():
                if isinstance(v, dict) and ("id" in v or "name" in v):
                    cand.append(v)
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict) and ("id" in item or "name" in item):
                            cand.append(item)
            if cand:
                relays = cand
        # Config-Relays als Fallback-Namen + Sortierreihenfolge
        cfg_relays = self._raw_cfg.get("relays") if isinstance(self._raw_cfg.get("relays"), list) else []
        by_id = {str(r.get("id")): r for r in cfg_relays if isinstance(r, dict)}
        out = []
        for r in relays:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id") or "")
            base = by_id.get(rid, {})
            out.append(
                {
                    "id": rid,
                    "name": r.get("name") or base.get("name") or rid,
                    "frequency_hz": r.get("frequency_hz") or base.get("frequency_hz") or 0,
                    "open": bool(r.get("open")),
                    "recording": bool(r.get("recording")),
                }
            )
        if not out and cfg_relays:
            for r in cfg_relays:
                if not isinstance(r, dict):
                    continue
                out.append(
                    {
                        "id": str(r.get("id") or ""),
                        "name": str(r.get("name") or r.get("id") or ""),
                        "frequency_hz": r.get("frequency_hz") or 0,
                        "open": False,
                        "recording": False,
                    }
                )
        rank = self._relay_rank(cfg_relays)
        if rank:
            out.sort(
                key=lambda row: (
                    rank.get(str(row.get("id") or ""), 10_000),
                    str(row.get("id") or ""),
                )
            )
        return self._add_demo_relays(out), sdr_ok

    @staticmethod
    def _add_demo_relays(out: list[dict]) -> list[dict]:
        """Scroll-Test: Datei /tmp/websdr-display-demo mit Anzahl (z. B. 12) hängt Fake-Relais an.
        Löschen der Datei schaltet es wieder ab (kein Neustart nötig)."""
        try:
            with open("/tmp/websdr-display-demo", "r", encoding="utf-8") as f:
                n = int((f.read() or "0").strip())
        except Exception:
            return out
        if n <= 0:
            return out
        demo_names = ["Mannheim", "Heidelberg", "Speyer", "Karlsruhe", "Worms", "Frankenthal", "Landau",
                      "Pirmasens", "Kaiserslautern", "Bad Duerkheim", "Neustadt", "Ludwigshafen",
                      "Schwetzingen", "Hockenheim", "Bruchsal", "Germersheim"]
        extra = list(out)
        for i in range(n):
            extra.append(
                {
                    "id": f"demo-{i}",
                    "name": f"Test {i + 1} {demo_names[i % len(demo_names)]}",
                    "frequency_hz": 144_000_000 + i * 12_500 + (i % 3) * 294_400_000,
                    "open": i % 5 == 2,
                    "recording": i % 4 == 3,
                }
            )
        return extra

    def _scroll_active_to_center(self, relays: list[dict], active_id: str, height: int) -> None:
        """Scrollziel so setzen, dass die aktive Zeile mittig im Listenbereich liegt."""
        idx = next((i for i, r in enumerate(relays) if str(r.get("id") or "") == active_id), -1)
        if idx < 0:
            return
        list_h, max_scroll = widgets.list_metrics(height, len(relays))
        if max_scroll <= 0:
            self._auto_scroll_to = 0.0
            return
        # Zeilenmitte auf Listenmitte legen
        target = idx * widgets.ROW_H - (list_h - widgets.ROW_H) / 2.0
        self._auto_scroll_to = max(0.0, min(float(max_scroll), target))
        self._vel = 0.0
        self._dirty.set()

    def _render(self) -> None:
        if not self._lcd or not self._lcd.ok or self._theme is None or Image is None:
            return
        w, h = int(self.td["width"]), int(self.td["height"])
        img = Image.new("RGB", (w, h), self._theme.rgb("bg"))
        hits: list[widgets.HitRect] = []
        callsign = str(self.td.get("callsign") or "").strip()
        title = f"WebSDR {callsign}".strip()
        # Status (HTTP) höchstens alle 0,35 s holen – Scroll-Frames kommen schneller
        now = time.time()
        if now - self._relay_cache_t >= 0.35:
            self._relay_cache = self._collect_relays()
            self._relay_cache_t = now
        relays, sdr_ok = self._relay_cache
        clock = datetime.now().strftime("%H:%M")
        astat = self.audio.status() if self.audio else {}
        monitored = {str(x) for x in (astat.get("monitored_relays") or [])}
        active_id = str(astat.get("relay_id") or "")
        # Aktives Sprechen: Liste so scrollen, dass die Station mittig liegt
        if active_id and active_id != self._last_active_id and not self._dragging:
            self._scroll_active_to_center(relays, active_id, h)
        self._last_active_id = active_id
        # Liste zuerst (angeschnittene Zeilen), dann Header/Footer darüber
        clamped = widgets.draw_relay_list(
            img,
            self._theme,
            relays=relays,
            scroll=int(self._scroll),
            active_id=active_id,
            monitored_ids=monitored,
            playing=bool(astat.get("playing")),
            hits=hits,
        )
        if abs(clamped - self._scroll) >= 1:
            self._vel = 0.0  # Anschlag erreicht -> Auslauf beenden
        self._scroll = clamped
        widgets.draw_header(img, self._theme, title=title, sdr_ok=sdr_ok, clock=clock, hits=hits)
        active_name = ""
        rid = str(astat.get("relay_id") or "")
        for r in relays:
            if r.get("id") == rid:
                active_name = str(r.get("name") or rid)
                break
        if not active_name and monitored:
            active_name = f"{len(monitored)} Relais gewählt"
        widgets.draw_footer(
            img,
            self._theme,
            playing=bool(astat.get("playing")),
            active_name=active_name or rid,
            volume=int(astat.get("volume", 50)),
            muted=bool(astat.get("muted")),
            hits=hits,
        )
        with self._lock:
            self._hits = hits
        # Vollbild → RGB565
        self._lcd.update_rect(0, 0, w, h, _to_rgb565(img))

    def _loop(self) -> None:
        while not self._stop.is_set():
            speech_id = self._active_speech_relay()
            # Während mitgehörter Sprache Display nicht abschalten
            if speech_id:
                self._last_activity = time.time()
            auto_off = bool(self.td.get("auto_off_enabled", True))
            secs = int(self.td.get("auto_off_seconds", 300))
            if auto_off and not self._standby and (time.time() - self._last_activity) >= secs:
                self._enter_standby()
            if self._standby:
                # Aufwecken: Touch, INT-Fallback, oder Sprache auf mitgehörtem Kanal
                if self._touch and self._int_usable and self.td.get("wake_on_touch", True):
                    if self._touch.int_active():
                        self._wake()
                        continue
                if speech_id:
                    self._wake(from_speech=True)
                    continue
                time.sleep(0.05)
                continue
            # Auslauf nach dem Wischen (Trägheit) bzw. Auto-Scroll zur aktiven Station
            now = time.time()
            dt = min(0.1, now - self._last_frame_t)
            animating = False
            if self._auto_scroll_to is not None and not self._dragging:
                target = float(self._auto_scroll_to)
                delta = target - float(self._scroll)
                if abs(delta) < 1.5:
                    self._scroll = target
                    self._auto_scroll_to = None
                else:
                    # Weiches Annähern (~8×/s) – wirkt wie „Rutschen“
                    step = delta * min(1.0, 8.0 * dt)
                    if abs(step) < 2.0:
                        step = 2.0 if delta > 0 else -2.0
                    self._scroll += step
                    animating = True
            elif self._vel and not self._dragging:
                self._scroll += self._vel * dt
                self._vel *= math.exp(-3.5 * dt)
                if abs(self._vel) < 25:
                    self._vel = 0.0
                animating = abs(self._vel) >= 25
            self._last_frame_t = now
            try:
                self._render()
            except Exception as e:
                log.debug("render: %s", e)
            # Bei Scroll/Auslauf/Auto-Zentrierung sofort das nächste Bild
            if animating or self._dragging or self._auto_scroll_to is not None:
                self._dirty.clear()
                time.sleep(0.005)
            else:
                self._dirty.wait(0.35)
                self._dirty.clear()
