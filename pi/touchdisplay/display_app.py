#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Touchdisplay-Renderloop: Dirty-Rects, Standby, Wake-on-Touch, Swipe-Seiten."""

from __future__ import annotations

import json
import logging
import math
import socket
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .audio_anal import BandEma, BandScale, PeakHold, analyze_pcm16
from .display_config import get_touchdisplay_cfg
from .ft6336u import FT6336U, TouchEvent
from .rec_browser import (
    PlayerPageState,
    build_player_slots,
    nearest_segment,
    pack_all_player_rows,
    segment_at,
)
from .st7796 import ST7796
from .theme import Theme
from . import widgets

log = logging.getLogger("websdr.touchdisplay")

try:
    from PIL import Image, ImageDraw
except Exception:
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore

WF_MAX_COLS = 4
WF_HISTORY = 120
SWIPE_PX = 40
SWIPE_COMMIT_FRAC = 0.28  # Anteil der Breite bis Commit
SWIPE_FLING_VX = 900.0  # px/s
RUNTIME_STATE_NAME = "local_audio_state.json"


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


def _spec_palette() -> list[tuple[int, int, int]]:
    """Einfache HF-Palette 0…255 (blau→cyan→gelb→rot)."""
    out: list[tuple[int, int, int]] = []
    for i in range(256):
        t = i / 255.0
        if t < 0.25:
            u = t / 0.25
            out.append((0, int(20 + 80 * u), int(40 + 160 * u)))
        elif t < 0.5:
            u = (t - 0.25) / 0.25
            out.append((0, int(100 + 155 * u), int(200 - 80 * u)))
        elif t < 0.75:
            u = (t - 0.5) / 0.25
            out.append((int(40 + 215 * u), int(255 - 40 * u), 20))
        else:
            u = (t - 0.75) / 0.25
            out.append((255, int(215 - 180 * u), int(20 + 40 * u)))
    return out


_PALETTE = _spec_palette()


class DisplayApp:
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        audio_ctl: Any = None,
        file_player: Any = None,
        status_provider: Optional[Callable[[], dict]] = None,
        spectrum_provider: Optional[Callable[[], dict]] = None,
        config_path: Optional[str | Path] = None,
    ) -> None:
        self._raw_cfg = cfg
        self.td = get_touchdisplay_cfg(cfg)
        self.audio = audio_ctl
        self.file_player = file_player
        self.status_provider = status_provider or (lambda: {})
        self.spectrum_provider = spectrum_provider
        self._config_path = Path(config_path) if config_path else None
        if self.file_player is not None and hasattr(self.file_player, "set_on_ended"):
            try:
                self.file_player.set_on_ended(self._on_file_ended)
            except Exception:
                pass
        self._cfg_mtime: float = -1.0
        self._cfg_obj: Any = None  # gecachte AppConfig (nicht jedes Frame neu laden)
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
        self._hdragging = False
        self._drag_x0 = self._drag_y0 = self._drag_last = 0
        self._samples: list[tuple[float, int]] = []
        self._hsamples: list[tuple[float, int]] = []
        self._vel = 0.0
        # Horizontales Seiten-Schieben: Offset der aktuellen Seite in px
        self._slide_x = 0.0
        self._slide_to: Optional[tuple[str, int]] = None
        self._slide_anim = False
        self._slide_target = 0.0
        self._slide_vx = 0.0
        self._relay_cache: tuple[list[dict], bool] = ([], False)
        self._relay_cache_t = 0.0
        self._last_frame_t = time.time()
        self._int_usable = False
        self._last_activity = time.time()
        self._last_frame_hash = b""
        self._last_keepalive = 0.0
        self._ok = False
        self._error = ""
        self._lock = threading.Lock()
        # Seiten: player | waterfall | relays | dashboard | recordings | control | analyze
        self._page = "relays"
        self._confirm: str = ""  # reboot | poweroff | ""
        self._flash_msg: str = ""
        self._flash_until: float = 0.0
        self._wf_page = 0
        self._player_page = 0
        self._player_pages: list[list[dict]] = []
        self._player_rows: list[dict] = []
        self._player_pages_t = 0.0
        self._player_state = PlayerPageState()
        self._player_scrubbing = False
        self._player_scrub_x0 = 0
        self._player_scroll = 0
        # Nach Scrub in einer Lücke: kurz warten wie Webplayer (GAP_HOLD_MS), bevor nächste Datei
        self._player_gap_timer: Optional[threading.Timer] = None
        self._PLAYER_GAP_HOLD_S = 1.0
        self._PLAYER_SNAP_PX = 14
        self._PLAYER_SNAP_INSIDE_MS = 1500
        self._rec_scroll = 0
        self._anal_relay = ""
        self._anal_return: tuple[str, int] = ("waterfall", 0)
        self._anal_stream = None
        self._anal_hold = PeakHold(64, decay=0.96)
        self._anal_fft = BandEma(64, attack=0.5, release=0.25)
        self._anal_fft_scale = BandScale(min_span_db=28.0)
        self._anal_bands = BandEma(18, attack=0.55, release=0.28)
        self._anal_scale = BandScale(min_span_db=24.0)
        self._anal_metrics: dict[str, Any] = {}
        self._wf_imgs: dict[str, Any] = {}
        self._wf_last_bins: dict[str, tuple] = {}
        self._spec_cache: dict = {}
        self._spec_cache_t = 0.0
        self._dash_cache: dict[str, Any] = {}
        self._dash_cache_t = 0.0
        self._page_persist_timer: Optional[threading.Timer] = None
        # Lautstärke: Finger halten → langsam weiter (+/−), Tippen bleibt ein Schritt
        self._vol_hold: Optional[dict[str, Any]] = None
        self._sync_cfg_from_disk(force=True)
        self._load_persisted_page()

    @property
    def ok(self) -> bool:
        return self._ok

    def status(self) -> dict:
        blit_age = None
        try:
            if self._lcd is not None:
                blit_age = round(self._lcd.seconds_since_ok(), 1)
        except Exception:
            blit_age = None
        return {
            "ok": self._ok,
            "standby": self._standby,
            "error": self._error,
            "enabled": bool(self.td.get("enabled")),
            "lcd": bool(self._lcd and self._lcd.ok),
            "touch": bool(self._touch and self._touch.ok),
            "page": self._page,
            "wf_page": self._wf_page,
            "player_page": self._player_page,
            "blit_idle_s": blit_age,
        }

    def healthy(self, *, max_blit_idle_s: float = 45.0) -> bool:
        """False, wenn der Render/SPI-Pfad hängt (Watchdog soll neu starten)."""
        if not self._ok:
            return False
        thr = self._thread
        if thr is not None and not thr.is_alive():
            return False
        lcd = self._lcd
        if lcd is None:
            return False
        try:
            # Mehrere SPI-Fails hintereinander → Prozess neu starten
            if int(getattr(lcd, "fail_streak", 0) or 0) >= 3:
                return False
            if self._standby:
                return True
            # Nur echte SPI-Erfolge zählen (nicht Software-Render)
            return float(lcd.seconds_since_ok()) < float(max_blit_idle_s)
        except Exception:
            return False

    def _recover_lcd(self, reason: str) -> bool:
        lcd = self._lcd
        if lcd is None:
            return False
        log.warning("Display Recover (%s)", reason)
        ok = False
        try:
            ok = bool(lcd.recover())
        except Exception as e:
            log.warning("Display Recover fehlgeschlagen: %s", e)
            return False
        if ok:
            self._standby = False
            self._last_frame_hash = b""
            self._last_activity = time.time()
            try:
                lcd.set_brightness(int(self.td.get("brightness", 80)))
            except Exception:
                pass
            self._dirty.set()
        elif int(getattr(lcd, "fail_streak", 0) or 0) >= 3:
            # Watchdog/local_panel soll hart neu starten
            self._ok = False
        return ok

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
        self._relay_cache_t = 0.0
        self._dash_cache_t = 0.0
        self._dirty.set()

    def _locale(self) -> str:
        """Standardsprache der Config-UI (ui.default_lang)."""
        try:
            from i18n_lib import ui_default_lang

            return ui_default_lang(self._raw_cfg if isinstance(self._raw_cfg, dict) else {})
        except Exception:
            return "de"

    def _runtime_path(self) -> Optional[Path]:
        if not self._config_path:
            return None
        return Path(self._config_path).expanduser().resolve().parent / RUNTIME_STATE_NAME

    def _load_persisted_page(self) -> None:
        path = self._runtime_path()
        if not path or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        page = str(data.get("display_page") or "relays").strip().lower()
        if page not in ("relays", "dashboard", "recordings", "control", "waterfall", "player"):
            page = "relays"
        try:
            wf = int(data.get("display_wf_page", 0))
        except (TypeError, ValueError):
            wf = 0
        try:
            pp = int(data.get("display_player_page", 0))
        except (TypeError, ValueError):
            pp = 0
        self._page = page
        self._wf_page = max(0, wf)
        self._player_page = max(0, pp)

    def _persist_page(self) -> None:
        path = self._runtime_path()
        if not path:
            return
        page = (
            self._page
            if self._page in ("relays", "dashboard", "recordings", "control", "waterfall", "player")
            else "waterfall"
        )
        try:
            data: dict[str, Any] = {}
            if path.is_file():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        data = raw
                except Exception:
                    data = {}
            data["display_page"] = page
            data["display_wf_page"] = int(self._wf_page)
            data["display_player_page"] = int(self._player_page)
            # Kurz vor dem Schreiben erneut lesen: Audio-Persistenz kann parallel
            # monitored_relays/Mute/Volume aktualisiert haben – nicht überschreiben.
            if path.is_file():
                try:
                    fresh = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(fresh, dict):
                        for key in ("monitored_relays", "muted", "volume"):
                            if key in fresh:
                                data[key] = fresh[key]
                except Exception:
                    pass
            data.setdefault("monitored_relays", data.get("monitored_relays") or [])
            data.setdefault("muted", bool(data.get("muted")))
            data.setdefault("volume", int(data.get("volume", 50)) if "volume" in data else 50)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        except Exception as e:
            log.debug("Display-Seite speichern: %s", e)

    def _schedule_persist_page(self) -> None:
        if self._page_persist_timer is not None:
            try:
                self._page_persist_timer.cancel()
            except Exception:
                pass
        t = threading.Timer(0.2, self._persist_page)
        t.daemon = True
        self._page_persist_timer = t
        t.start()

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
            self._cfg_obj = cfg
            self.td = get_touchdisplay_cfg(self._raw_cfg)
            self._cfg_mtime = mtime
            self._relay_cache_t = 0.0
            self._dash_cache_t = 0.0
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
            try:
                self._render()
            except Exception as e:
                log.debug("Startbild rendern: %s", e)
            self._lcd.set_brightness(int(self.td.get("brightness", 80)))
        elif boot_shown_at:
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
            title = widgets._t(self._locale(), "lcd.booting")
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
        self._stop_anal_stream()
        if self._page_persist_timer is not None:
            try:
                self._page_persist_timer.cancel()
            except Exception:
                pass
            self._page_persist_timer = None
        try:
            self._persist_page()
        except Exception:
            pass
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
                self._lcd.sleep()
            except Exception:
                pass
        self._wake_evt.clear()
        self._int_usable = bool(self._touch and not self._touch.int_active())
        log.info("Display Standby")

    def _active_speech_relay(self) -> str:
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
                self._last_active_id = ""
            self._wake_evt.set()
            log.info("Display aufgewacht%s", " (Sprache)" if from_speech else "")

    # ------------------------------------------------------------------ Navigation

    @staticmethod
    def _relay_for_waterfall(r: dict) -> bool:
        """FM-Funknetz/TG: kein HF-Spektrum-Wasserfall – nur Live-Mithören + Archiv-Player."""
        if str(r.get("kind") or "") == "fmnet":
            return False
        return not str(r.get("id") or "").startswith("tg-")

    @classmethod
    def _wf_relays(cls, relays: list[dict]) -> list[dict]:
        return [r for r in relays if cls._relay_for_waterfall(r)]

    def _wf_page_count(self, n_channels: int) -> int:
        if n_channels <= 0:
            return 0
        return max(1, (n_channels + WF_MAX_COLS - 1) // WF_MAX_COLS)

    def _swipe_stack(self, n_channels: int) -> list[tuple[str, int]]:
        """Links → rechts: player | wf… | relays | dashboard | recordings | control."""
        self._ensure_player_pages()
        n_pages = self._wf_page_count(n_channels) if n_channels else 0
        stack: list[tuple[str, int]] = []
        if self._player_rows:
            stack.append(("player", 0))
        for i in range(n_pages - 1, -1, -1):
            stack.append(("waterfall", i))
        stack.append(("relays", 0))
        stack.append(("dashboard", 0))
        stack.append(("recordings", 0))
        stack.append(("control", 0))
        return stack

    def _current_stack_index(self, stack: list[tuple[str, int]]) -> int:
        page = "waterfall" if self._page == "analyze" else self._page
        for i, (pname, pwf) in enumerate(stack):
            if pname != page:
                continue
            if page == "waterfall" and pwf == self._wf_page:
                return i
            if page == "player":
                return i
            if page not in ("waterfall", "player"):
                return i
        for i, (pname, _pwf) in enumerate(stack):
            if pname == "relays":
                return i
        return max(0, len(stack) - 2)

    def _set_page(self, page: str, wf_page: int = 0) -> None:
        page = str(page or "relays")
        if page not in ("relays", "dashboard", "recordings", "control", "waterfall", "analyze", "player"):
            page = "relays"
        self._page = page
        if page != "control":
            self._confirm = ""
        if page != "player":
            self._cancel_player_gap_hold()
            self._player_scrubbing = False
        if page == "player":
            self._player_page = 0
            self._sync_cfg_from_disk()
            self._player_state.clear_cache()
            self._ensure_player_pages(force=True)
        else:
            self._wf_page = max(0, int(wf_page))
        if page != "analyze":
            self._stop_anal_stream()
            self._anal_relay = ""
        if page not in ("relays", "recordings", "player"):
            self._vel = 0.0
            self._auto_scroll_to = None
        if page in ("relays", "dashboard", "recordings", "control", "waterfall", "player"):
            self._schedule_persist_page()
        self._dirty.set()

    def _ensure_player_pages(self, *, force: bool = False) -> None:
        now = time.time()
        if not force and self._player_rows and now - self._player_pages_t < 30:
            return
        try:
            from config_loader import load_config

            cfg = load_config(self._config_path) if self._config_path else None
            raw = dict(cfg.raw) if cfg is not None else dict(self._raw_cfg or {})
            if cfg is not None:
                self._raw_cfg = raw
            relays, _ = self._relay_cache
            if cfg is None:
                self._player_rows = []
                self._player_pages = []
            else:
                slots = build_player_slots(raw, cfg, relays)
                self._player_rows = pack_all_player_rows(slots)
                self._player_pages = [self._player_rows] if self._player_rows else []
            self._player_pages_t = now
            self._player_page = 0
        except Exception as e:
            log.debug("player pages: %s", e)
            self._player_rows = []
            self._player_pages = []
            self._player_pages_t = now

    def _slide_neighbors(self) -> tuple[Optional[tuple[str, int]], Optional[tuple[str, int]]]:
        """(linke Nachbarseite, rechte Nachbarseite) im Swipe-Stack."""
        if self._page == "analyze":
            return None, None
        relays, _ = self._relay_cache
        stack = self._swipe_stack(len(self._wf_relays(relays)))
        if not stack:
            return None, None
        idx = self._current_stack_index(stack)
        left = stack[idx - 1] if idx > 0 else None
        right = stack[idx + 1] if idx + 1 < len(stack) else None
        return left, right

    def _update_slide_from_finger(self, dx: float) -> None:
        """Seite dem Finger nachziehen; Nachbarseite wählen."""
        w = float(int(self.td.get("width", 480)))
        left, right = self._slide_neighbors()
        x = float(dx)
        # Gummi-Band an den Rändern
        if x > 0 and left is None:
            x *= 0.28
        elif x < 0 and right is None:
            x *= 0.28
        else:
            x = max(-w, min(w, x))
        self._slide_x = x
        if x > 1 and left is not None:
            self._slide_to = left
        elif x < -1 and right is not None:
            self._slide_to = right
        else:
            self._slide_to = None

    def _begin_slide_settle(self) -> None:
        """Nach Finger-Loslassen: einrasten oder zurückfedern."""
        w = float(int(self.td.get("width", 480)))
        x = float(self._slide_x)
        vx = float(self._slide_vx)
        left, right = self._slide_neighbors()
        commit = False
        target = 0.0
        if x > 0 and left is not None:
            if x >= w * SWIPE_COMMIT_FRAC or vx >= SWIPE_FLING_VX:
                commit = True
                target = w
                self._slide_to = left
        elif x < 0 and right is not None:
            if x <= -w * SWIPE_COMMIT_FRAC or vx <= -SWIPE_FLING_VX:
                commit = True
                target = -w
                self._slide_to = right
        if not commit:
            target = 0.0
            # Nachbar während Rückfederung behalten, solange Offset sichtbar
            if abs(x) < 2:
                self._slide_to = None
        self._slide_target = target
        self._slide_anim = True
        self._hdragging = False
        self._dirty.set()

    def _finish_slide_anim(self) -> None:
        """Animation zu Ende: Seite wechseln oder Offset nullen."""
        target = float(self._slide_target)
        to = self._slide_to
        self._slide_anim = False
        self._slide_x = 0.0
        self._slide_vx = 0.0
        self._slide_target = 0.0
        self._slide_to = None
        self._hdragging = False
        if abs(target) >= 2 and to is not None:
            page, wf = to
            self._set_page(page, wf)
        else:
            self._dirty.set()

    def _on_touch(self, ev: TouchEvent) -> None:
        if self._standby:
            if self.td.get("wake_on_touch", True):
                self._wake()
            return
        # Software „wach“, aber SPI/Backlight tot → Touch erzwingt Recover
        lcd = self._lcd
        if lcd is not None and (
            not lcd.ok
            or int(getattr(lcd, "fail_streak", 0) or 0) > 0
            or (not self._standby and lcd.seconds_since_ok() > 5.0)
        ):
            if self._recover_lcd("touch"):
                return
        if time.time() - self._wake_t < 0.6:
            self._last_activity = time.time()
            return
        now = time.time()
        self._last_activity = now
        if ev.kind == "pinch":
            if self._page == "player":
                self._player_scrubbing = False
                self._hdragging = False
                self._player_state.pinch_zoom(float(ev.scale or 1.0))
                self._player_state.clear_cache()
                self._dirty.set()
            return
        if ev.kind == "multi_up":
            return
        if ev.kind == "down":
            if self._slide_anim:
                self._slide_anim = False
            self._vel = 0.0
            self._dragging = False
            self._hdragging = False
            self._player_scrubbing = False
            self._auto_scroll_to = None
            self._drag_x0, self._drag_y0 = ev.x, ev.y
            self._drag_last = ev.y
            self._samples = [(now, ev.y)]
            self._hsamples = [(now, ev.x)]
            hit = self._hit_at(ev.x, ev.y)
            if hit and hit.name in ("vol_up", "vol_down"):
                self._start_vol_hold(hit.name, ev.x, ev.y)
            else:
                self._stop_vol_hold()
            # Timeline-Hit → Scrub statt Seiten-Swipe
            if self._page == "player":
                if hit and hit.name == "player_timeline":
                    self._cancel_player_gap_hold()
                    self._player_scrubbing = True
                    self._player_scrub_x0 = ev.x
                    payload = hit.payload if isinstance(hit.payload, dict) else {}
                    rid = str(payload.get("relay") or "")
                    if rid:
                        self._player_state.active_relay = rid
                    self._player_seek_at_x(hit, ev.x)
            return
        if ev.kind == "move":
            if self._vol_hold is not None:
                hit = self._hit_at(ev.x, ev.y)
                if hit is None or hit.name != str(self._vol_hold.get("name") or ""):
                    self._stop_vol_hold()
                else:
                    self._vol_hold["x"] = int(ev.x)
                    self._vol_hold["y"] = int(ev.y)
            if self._player_scrubbing and self._page == "player":
                self._cancel_player_gap_hold()
                dx = ev.x - self._player_scrub_x0
                self._player_scrub_x0 = ev.x
                # Timeline-Breite ~ Bildschirm; Audio erst beim Loslassen ansteuern
                self._player_state.scrub_dx(float(dx), float(int(self.td.get("width", 480)) - 60))
                self._dirty.set()
                return
            dy0 = ev.y - self._drag_y0
            dx0 = ev.x - self._drag_x0
            if not self._dragging and not self._hdragging and not self._slide_anim:
                if (
                    abs(dx0) > 8
                    and abs(dx0) > abs(dy0)
                    and self._page != "analyze"
                    and not self._confirm
                ):
                    self._hdragging = True
                    self._auto_scroll_to = None
                    self._vel = 0.0
                    self._stop_vol_hold()
                elif self._page in ("relays", "recordings", "player") and abs(dy0) > 8 and abs(dy0) > abs(dx0):
                    self._dragging = True
                    self._auto_scroll_to = None
                    self._stop_vol_hold()
            if self._hdragging:
                self._hsamples.append((now, ev.x))
                self._hsamples = [s for s in self._hsamples if now - s[0] <= 0.12]
                self._update_slide_from_finger(float(ev.x - self._drag_x0))
                self._dirty.set()
                return
            if self._dragging and self._page in ("relays", "recordings", "player"):
                dy = ev.y - self._drag_last
                if self._page == "relays":
                    self._scroll -= dy
                elif self._page == "recordings":
                    self._rec_scroll -= dy
                else:
                    self._player_scroll -= dy
                self._drag_last = ev.y
                self._samples.append((now, ev.y))
                self._samples = [s for s in self._samples if now - s[0] <= 0.12]
                self._dirty.set()
            return
        if ev.kind == "up":
            self._stop_vol_hold()
            if self._player_scrubbing:
                self._player_scrubbing = False
                self._player_settle_after_scrub()
                self._dirty.set()
                return
            if self._hdragging or (abs(self._slide_x) > 1 and not self._slide_anim):
                vx = 0.0
                if len(self._hsamples) >= 2:
                    t0, x0 = self._hsamples[0]
                    t1, x1 = self._hsamples[-1]
                    if t1 - t0 > 0.02:
                        vx = (x1 - x0) / (t1 - t0)
                self._slide_vx = max(-3500.0, min(3500.0, vx))
                self._begin_slide_settle()
                return
            if self._dragging and len(self._samples) >= 2:
                t0, y0 = self._samples[0]
                t1, y1 = self._samples[-1]
                if t1 - t0 > 0.02:
                    v = -(y1 - y0) / (t1 - t0)
                    self._vel = max(-2500.0, min(2500.0, v)) if abs(v) > 120 else 0.0
                    if self._vel:
                        self._dirty.set()
            return
        if ev.kind == "scroll":
            return
        if ev.kind != "tap" or self._dragging or self._hdragging or self._slide_anim or abs(self._slide_x) > 4:
            return
        # Analyse: Tippen irgendwo → zurück (Player oder Waterfall)
        if self._page == "analyze":
            back_page, back_idx = self._anal_return
            self._set_page(back_page, back_idx)
            self._dirty.set()
            return
        hit = self._hit_at(ev.x, ev.y)
        if hit is None:
            return
        self._handle_hit(hit)
        time.sleep(0.05)
        self._dirty.set()

    def _hit_at(self, x: int, y: int) -> Optional[widgets.HitRect]:
        with self._lock:
            for h in self._hits:
                if h.contains(x, y):
                    return h
        return None

    def _player_seek_at_x(self, hit: widgets.HitRect, x: int) -> None:
        """Marker auf Timeline-X setzen."""
        if hit.w <= 1:
            return
        frac = max(0.0, min(1.0, (x - hit.x) / float(hit.w)))
        half = self._player_state.span_ms // 2
        self._player_state.t_ms = int(self._player_state.t_ms - half + frac * self._player_state.span_ms)
        # Cache behalten – invalidiert sich selbst, wenn das Fenster weit wandert

    def _cancel_player_gap_hold(self) -> None:
        t = self._player_gap_timer
        self._player_gap_timer = None
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass

    def _schedule_player_gap_hold(self) -> None:
        """In einer Lücke kurz warten, damit man noch zurückschieben kann (wie Webplayer)."""
        self._cancel_player_gap_hold()

        def _fire() -> None:
            self._player_gap_timer = None
            if self._player_scrubbing or self._page != "player":
                return
            try:
                self._player_follow_scrub(force_seek=True, allow_nearest=True)
            except Exception as exc:
                log.debug("gap-hold: %s", exc)
            self._dirty.set()

        t = threading.Timer(float(self._PLAYER_GAP_HOLD_S), _fire)
        t.daemon = True
        self._player_gap_timer = t
        t.start()

    def _player_load_segs(self, rid: str) -> list[dict]:
        self._sync_cfg_from_disk()
        cfg = self._cfg_obj
        raw = dict(self._raw_cfg or {})
        if cfg is None:
            return []
        raw = dict(cfg.raw)
        try:
            return self._player_state.segments(raw, cfg, rid, load_waveforms=False)
        except Exception:
            return []

    def _player_soft_snap(self, segs: list[dict]) -> None:
        """Nah am Aufnahmebeginn einrasten (wie Webplayer settle), sonst Marker lassen."""
        if not segs:
            return
        w = max(1, int(self.td.get("width", 480)) - 60)
        ms_per_px = float(self._player_state.span_ms) / float(w)
        tol_before = float(self._PLAYER_SNAP_PX) * ms_per_px
        tol_inside = min(tol_before, float(self._PLAYER_SNAP_INSIDE_MS))
        t_ms = int(self._player_state.t_ms)
        on_seg = segment_at(segs, t_ms)
        target: Optional[int] = None
        for s in segs:
            try:
                start = int(s.get("start_ms") or 0)
            except (TypeError, ValueError):
                continue
            d = start - t_ms
            ok = d >= 0 and d <= tol_before or d < 0 and -d <= tol_inside
            if not ok:
                continue
            if target is None or abs(d) < abs(target - t_ms):
                target = start
        # Auf einer Aufnahme: nicht zu einer anderen springen
        if on_seg is not None and target is not None:
            if int(on_seg.get("start_ms") or 0) != int(target):
                target = None
        if target is not None:
            self._player_state.t_ms = int(target)

    def _player_settle_after_scrub(self) -> None:
        """Nach Loslassen: auf Segment spielen, in Lücke 1 s Pause bevor nächste Datei."""
        self._cancel_player_gap_hold()
        fp = self.file_player
        st = fp.status() if fp else {}
        was_active = bool(st.get("playing") or st.get("paused") or st.get("active"))
        rid = str(self._player_state.active_relay or st.get("relay_id") or "")
        if not rid:
            rows = self._player_page_rows()
            if rows:
                rid = str(rows[0].get("id") or "")
        segs = self._player_load_segs(rid) if rid else []
        if segs:
            self._player_soft_snap(segs)
        where = self._player_follow_scrub(force_seek=True, allow_nearest=False)
        if where == "gap" and was_active:
            self._schedule_player_gap_hold()

    def _player_follow_scrub(self, *, force_seek: bool = False, allow_nearest: bool = False) -> str:
        """Bei Scrub: passende Aufnahme ansteuern oder File-Player pausieren.

        Rückgabe: \"on_seg\" | \"gap\" | \"idle\"
        allow_nearest nur nach Gap-Hold – sonst kann man in der Lücke nicht zurückspulen.
        """
        fp = self.file_player
        if fp is None:
            return "idle"
        st = fp.status()
        rid = str(self._player_state.active_relay or st.get("relay_id") or "")
        if not rid:
            rows = self._player_page_rows()
            if rows:
                rid = str(rows[0].get("id") or "")
        if not rid:
            return "idle"
        self._player_state.active_relay = rid
        segs = self._player_load_segs(rid)
        seg = segment_at(segs, self._player_state.t_ms)
        if seg is None and allow_nearest:
            seg = nearest_segment(segs, self._player_state.t_ms)
            if seg is not None:
                # Marker auf Segmentanfang setzen, damit Play hörbar startet
                self._player_state.t_ms = int(seg["start_ms"])
        if seg and seg.get("path"):
            off = max(0.0, (self._player_state.t_ms - int(seg["start_ms"])) / 1000.0)
            same = st.get("active") and str(st.get("path") or "") == seg["path"]
            if same:
                if force_seek or abs(float(st.get("position_s") or 0) - off) > 0.35:
                    fp.seek(off)
            elif st.get("playing") or force_seek:
                ok = fp.play(
                    seg["path"],
                    start_s=off,
                    relay_id=rid,
                    duration_s=float(seg.get("duration_s") or 0),
                )
                if not ok:
                    log.warning("FilePlayer play fehlgeschlagen: %s", fp.status().get("error"))
            return "on_seg"
        if st.get("playing") or st.get("active"):
            try:
                fp.pause()
            except Exception:
                pass
        return "gap"

    def _stack_page_index(self) -> int:
        """Index im Swipe-Stack für die aktuelle Seite (player oder waterfall)."""
        if self._page == "player":
            return 0
        return int(self._wf_page)

    def _player_page_rows(self, page_idx: Optional[int] = None) -> list[dict]:
        self._ensure_player_pages()
        return list(self._player_rows)

    def _toggle_player_relay(self, rid: str) -> None:
        fp = self.file_player
        if fp is None or not rid:
            return
        st = fp.status()
        if st.get("playing") and str(st.get("relay_id") or "") == rid:
            # Play während Wiedergabe = Pause
            fp.pause()
            return
        if st.get("paused") and str(st.get("relay_id") or "") == rid:
            fp.resume()
            return
        self._player_state.active_relay = rid
        self._player_follow_scrub(force_seek=True, allow_nearest=True)

    def _stop_player_relay(self, rid: str = "") -> None:
        fp = self.file_player
        if fp is None:
            return
        st = fp.status()
        if not st.get("active"):
            return
        if rid and str(st.get("relay_id") or "") not in ("", rid):
            return
        fp.stop()

    def _player_shift_days(self, delta_days: int) -> None:
        """Zeitfenster um ganze Kalendertage in der Config-Zeitzone verschieben.

        Dateipfade bleiben UTC; nur die Anzeige-/Scrub-Position wandert um ±1 Tag lokal.
        """
        try:
            delta = int(delta_days)
        except (TypeError, ValueError):
            return
        if not delta:
            return
        try:
            from datetime import timedelta

            from time_ctl import zoneinfo_display

            zi = zoneinfo_display()
            dt = datetime.fromtimestamp(int(self._player_state.t_ms) / 1000.0, tz=zi)
            self._player_state.t_ms = int((dt + timedelta(days=delta)).timestamp() * 1000)
        except Exception:
            self._player_state.t_ms = int(self._player_state.t_ms) + delta * 24 * 3600 * 1000
        self._player_state.clear_cache()
        # Wiedergabe an neuer Position fortsetzen, falls aktiv
        st = self.file_player.status() if self.file_player else {}
        if st.get("playing"):
            self._player_follow_scrub(force_seek=True, allow_nearest=True)
        self._dirty.set()

    def _on_file_ended(self, info: dict) -> bool:
        """Nach Dateiende automatisch die nächste Aufnahme desselben Relais starten."""
        try:
            return bool(self._player_play_next(info))
        except Exception as e:
            log.debug("auto-next: %s", e)
            return False

    def _player_play_next(self, info: dict) -> bool:
        """Nächste Datei nach beendeter Aufnahme; True wenn Wiedergabe weiterläuft."""
        fp = self.file_player
        if fp is None:
            return False
        rid = str(info.get("relay_id") or self._player_state.active_relay or "")
        path = str(info.get("path") or "")
        if not rid:
            return False
        try:
            from config_loader import load_config

            cfg = load_config(self._config_path) if self._config_path else None
            raw = dict(cfg.raw) if cfg is not None else dict(self._raw_cfg or {})
            if cfg is None:
                return False
        except Exception:
            return False

        # Ende der aktuellen Aufnahme aus Cache / Marker
        after_ms = int(self._player_state.t_ms)
        segs = self._player_state.segments(raw, cfg, rid, load_waveforms=False)
        cur = None
        for s in segs:
            if path and str(s.get("path") or "") == path:
                cur = s
                break
        if cur is None:
            cur = segment_at(segs, after_ms)
        if cur is not None:
            after_ms = int(cur.get("end_ms") or after_ms)

        def _next_in(list_segs: list[dict]) -> Optional[dict]:
            for s in list_segs:
                if int(s.get("start_ms") or 0) >= after_ms and s.get("path"):
                    return s
            return None

        nxt = _next_in(segs)
        if nxt is None:
            # Fenster nach vorne schieben und Index neu laden
            self._player_state.t_ms = after_ms + 1_000
            self._player_state.clear_cache()
            segs = self._player_state.segments(raw, cfg, rid, load_waveforms=False)
            nxt = _next_in(segs)
        if nxt is None or not nxt.get("path"):
            return False

        self._player_state.active_relay = rid
        self._player_state.t_ms = int(nxt["start_ms"])
        ok = fp.play(
            str(nxt["path"]),
            start_s=0.0,
            relay_id=rid,
            duration_s=float(nxt.get("duration_s") or 0),
        )
        if ok:
            self._dirty.set()
        return bool(ok)

    def _start_vol_hold(self, name: str, x: int, y: int) -> None:
        # Erste Auto-Stufe nach ~0,4 s, dann alle ~0,1 s um 2 %
        self._vol_hold = {
            "name": str(name),
            "x": int(x),
            "y": int(y),
            "next_t": time.time() + 0.42,
            "steps": 0,
        }
        self._dirty.set()

    def _stop_vol_hold(self) -> None:
        if self._vol_hold is not None:
            self._vol_hold = None

    def _nudge_volume(self, delta: int) -> None:
        audio = self.audio
        if audio is None:
            return
        try:
            cur = int(audio.status().get("volume", 50))
        except Exception:
            cur = 50
        v = max(0, min(100, cur + int(delta)))
        if v == cur:
            return
        try:
            audio.set_volume(v)
        except Exception as exc:
            log.debug("set_volume: %s", exc)
            return
        if self.file_player:
            try:
                self.file_player.set_volume(v)
            except Exception:
                pass
        self._dirty.set()

    def _tick_vol_hold(self) -> None:
        hold = self._vol_hold
        if not hold:
            return
        now = time.time()
        if now < float(hold.get("next_t") or 0):
            return
        name = str(hold.get("name") or "")
        hit = self._hit_at(int(hold.get("x") or 0), int(hold.get("y") or 0))
        if hit is None or hit.name != name:
            self._stop_vol_hold()
            return
        delta = 2 if name == "vol_up" else -2
        self._nudge_volume(delta)
        hold["steps"] = int(hold.get("steps") or 0) + 1
        hold["next_t"] = now + 0.10
        # solange gehalten: Loop weiter wecken
        self._dirty.set()

    def _handle_hit(self, hit: widgets.HitRect) -> None:
        audio = self.audio
        if hit.name == "relay" and audio is not None:
            rid = str(hit.payload or "")
            if rid.startswith("demo-"):
                return
            if self.file_player and self.file_player.status().get("active"):
                self.file_player.stop()
            audio.toggle_monitor(rid)
        elif hit.name == "wf_monitor" and audio is not None:
            rid = str(hit.payload or "")
            if rid and not rid.startswith("demo-"):
                if self.file_player and self.file_player.status().get("active"):
                    self.file_player.stop()
                audio.toggle_monitor(rid)
        elif hit.name == "wf_anal":
            rid = str(hit.payload or "")
            if rid and not rid.startswith("demo-"):
                self._open_analyze(rid, return_to=("waterfall", int(self._wf_page)))
        elif hit.name == "anal_back":
            back_page, back_idx = self._anal_return
            self._set_page(back_page, back_idx)
        elif hit.name == "player_play":
            self._toggle_player_relay(str(hit.payload or ""))
        elif hit.name == "player_stop":
            self._stop_player_relay(str(hit.payload or ""))
        elif hit.name == "player_day_prev":
            self._player_shift_days(-1)
        elif hit.name == "player_day_next":
            self._player_shift_days(1)
        elif hit.name == "player_anal":
            rid = str(hit.payload or "")
            if rid and not rid.startswith("demo-"):
                self._open_analyze(rid, return_to=("player", 0))
        elif hit.name == "play_toggle" and audio is not None:
            if self.file_player and self.file_player.status().get("active"):
                self.file_player.stop()
                return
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
        elif hit.name in ("vol_up", "vol_down") and audio is not None:
            # Kurzer Tipp: ein Schritt. Halten hat schon Schritte gemacht → Tap überspringen.
            hold = self._vol_hold
            if hold and int(hold.get("steps") or 0) > 0:
                self._stop_vol_hold()
                return
            self._stop_vol_hold()
            delta = 5 if hit.name == "vol_up" else -5
            self._nudge_volume(delta)
        elif hit.name == "mute" and audio is not None:
            muted = audio.toggle_mute()
            if self.file_player:
                self.file_player.set_mute(muted)
        elif hit.name == "svc_restart":
            self._restart_service(str(hit.payload or ""))
        elif hit.name == "svc_restart_all":
            self._restart_services_all()
        elif hit.name == "pi_reboot":
            self._confirm = "reboot"
            self._dirty.set()
        elif hit.name == "pi_poweroff":
            self._confirm = "poweroff"
            self._dirty.set()
        elif hit.name == "confirm_no":
            self._confirm = ""
            self._dirty.set()
        elif hit.name == "confirm_yes":
            action = str(hit.payload or self._confirm or "")
            self._confirm = ""
            self._run_power_action(action)

    def _open_analyze(self, rid: str, *, return_to: Optional[tuple[str, int]] = None) -> None:
        if return_to is not None:
            self._anal_return = (str(return_to[0]), int(return_to[1]))
        else:
            self._anal_return = ("waterfall", int(self._wf_page))
        self._anal_relay = str(rid)
        self._reset_anal_smoothing()
        self._anal_metrics = {}
        self._start_anal_stream(rid)
        self._page = "analyze"
        self._dirty.set()

    def _start_anal_stream(self, rid: str) -> None:
        self._stop_anal_stream()
        try:
            from local_audio.live_stream import StreamReader

            # force=0: Hub sendet Stille bei geschlossener Rauschsperre
            # (Anzeige nur bei offener Sperre / Sprache)
            sr = StreamReader(rid, force=False, max_buffer_s=0.2)
            sr.start()
            self._anal_stream = sr
        except Exception as e:
            log.debug("Analyse-Stream: %s", e)
            self._anal_stream = None

    def _stop_anal_stream(self) -> None:
        sr = self._anal_stream
        self._anal_stream = None
        if sr is not None:
            try:
                sr.stop()
            except Exception:
                pass

    def _anal_relay_open(self) -> bool:
        """True, wenn die Rauschsperre des Analyse-Relais offen ist."""
        rid = str(self._anal_relay or "")
        if not rid:
            return False
        relays, _ = self._relay_cache
        for r in relays:
            if str(r.get("id") or "") == rid:
                return bool(r.get("open"))
        return False

    def _idle_anal_metrics(self) -> dict[str, Any]:
        """Leere Analysewerte (Rauschsperre zu)."""
        n_bands = 18
        return {
            "ok": True,
            "gated": True,
            "peak": 0.0,
            "rms": 0.0,
            "peak_db": -120.0,
            "rms_db": -120.0,
            "histo": [0.0] * 48,
            "fft": [0.0] * 64,
            "fft_hold": [0.0] * 64,
            "bands": [0.0] * n_bands,
            "bands_db": [-120.0] * n_bands,
            "band_labels": list(self._anal_metrics.get("band_labels") or []),
            "sr": 16000,
        }

    def _reset_anal_smoothing(self) -> None:
        self._anal_hold = PeakHold(64, decay=0.96)
        self._anal_fft = BandEma(64, attack=0.5, release=0.25)
        self._anal_fft_scale = BandScale(min_span_db=28.0)
        self._anal_bands = BandEma(18, attack=0.55, release=0.28)
        self._anal_scale = BandScale(min_span_db=24.0)
        sr = self._anal_stream
        if sr is not None:
            try:
                sr.clear()
            except Exception:
                pass

    def _relay_rank(self, cfg_relays: list) -> dict[str, int]:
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
        base = max(rank.values(), default=-1) + 1
        for j, entry in enumerate(self._raw_cfg.get("fmnet_channels") or []):
            if isinstance(entry, dict) and entry.get("id"):
                rank[str(entry["id"])] = base + j
        return rank

    def _collect_relays(self) -> tuple[list[dict], bool]:
        self._sync_cfg_from_disk()
        live = self.status_provider()
        sdr_ok = bool(live)
        relays = live.get("relays") or live.get("channels") or live.get("status") or []
        if isinstance(relays, dict):
            relays = list(relays.values())
        if not relays and isinstance(live, dict):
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
        cfg_relays = self._raw_cfg.get("relays") if isinstance(self._raw_cfg.get("relays"), list) else []
        by_id = {str(r.get("id")): r for r in cfg_relays if isinstance(r, dict)}
        out = []
        fm_meta: dict[str, dict] = {}
        try:
            from fmnet_config import fmnet_live_relays, parse_channels

            for ch in parse_channels(self._raw_cfg or {}):
                fm_meta[ch.id] = {
                    "name": ch.name,
                    "tg": ch.tg,
                    "live": ch.live,
                    "record": ch.record,
                }
            for r in fmnet_live_relays(self._raw_cfg or {}):
                fm_meta.setdefault(r.id, {"name": r.name, "tg": int(r.frequency_hz), "live": True})
        except Exception:
            fm_meta = {}

        hub_by_id: dict[str, dict] = {}
        for r in relays:
            if isinstance(r, dict) and r.get("id"):
                hub_by_id[str(r["id"])] = r
        if isinstance(live.get("channels"), dict):
            for rid, st in live["channels"].items():
                if isinstance(st, dict):
                    hub_by_id.setdefault(str(rid), st)

        for r in relays:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id") or "")
            base = by_id.get(rid, {})
            fm = fm_meta.get(rid) or {}
            out.append(
                {
                    "id": rid,
                    "name": r.get("name") or base.get("name") or fm.get("name") or rid,
                    "frequency_hz": r.get("frequency_hz") or base.get("frequency_hz") or 0,
                    "open": bool(r.get("open")),
                    "recording": bool(r.get("recording")),
                    "kind": "fmnet" if rid in fm_meta else ("input" if rid.endswith("-in") else "output"),
                    "tg": fm.get("tg"),
                }
            )

        seen = {str(x.get("id") or "") for x in out}
        for rid, fm in fm_meta.items():
            if rid in seen:
                continue
            if not (fm.get("live") or fm.get("record")):
                continue
            st = hub_by_id.get(rid) or {}
            out.append(
                {
                    "id": rid,
                    "name": st.get("name") or fm.get("name") or rid,
                    "frequency_hz": st.get("frequency_hz") or float(fm.get("tg") or 0),
                    "open": bool(st.get("open")),
                    "recording": bool(st.get("recording")),
                    "kind": "fmnet",
                    "tg": fm.get("tg"),
                }
            )
        configured_fm = set(fm_meta.keys())
        cfg_hf_ids: set[str] = set()
        for r in cfg_relays:
            if not isinstance(r, dict):
                continue
            hid = str(r.get("id") or "")
            if not hid:
                continue
            cfg_hf_ids.add(hid)
            if hid.endswith("-in"):
                cfg_hf_ids.add(hid[:-3])
        pruned: list[dict] = []
        for row in out:
            rid = str(row.get("id") or "")
            if rid in configured_fm or rid in cfg_hf_ids:
                pruned.append(row)
                continue
            if rid.endswith("-in") and rid[:-3] in cfg_hf_ids:
                pruned.append(row)
                continue
            if rid.startswith("tg-") or str(row.get("kind") or "") == "fmnet":
                continue
            pruned.append(row)
        out = pruned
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
        # Ausgaben zuerst (Config-Reihenfolge), danach Eingaben – sonst rutscht
        # ein neues Relais hinter alle *-in und ist auf dem kleinen Display „weg“.
        def _sort_key(row: dict) -> tuple:
            rid = str(row.get("id") or "")
            is_in = 1 if rid.endswith("-in") else 0
            return (
                is_in,
                rank.get(rid, 10_000),
                rid,
            )

        out.sort(key=_sort_key)
        return self._add_demo_relays(out), sdr_ok

    @staticmethod
    def _add_demo_relays(out: list[dict]) -> list[dict]:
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
        idx = next((i for i, r in enumerate(relays) if str(r.get("id") or "") == active_id), -1)
        if idx < 0:
            return
        list_h, max_scroll = widgets.list_metrics(height, len(relays))
        if max_scroll <= 0:
            self._auto_scroll_to = 0.0
            return
        target = idx * widgets.ROW_H - (list_h - widgets.ROW_H) / 2.0
        self._auto_scroll_to = max(0.0, min(float(max_scroll), target))
        self._vel = 0.0
        self._dirty.set()

    # ------------------------------------------------------------------ Daten

    def _fetch_spectrum(self) -> dict:
        now = time.time()
        if now - self._spec_cache_t < 0.25 and self._spec_cache:
            return self._spec_cache
        data: dict = {}
        try:
            if self.spectrum_provider:
                data = self.spectrum_provider() or {}
            else:
                from local_audio.live_stream import fetch_live_spectrum

                data = fetch_live_spectrum() or {}
        except Exception as e:
            log.debug("spectrum: %s", e)
            data = {}
        self._spec_cache = data if isinstance(data, dict) else {}
        self._spec_cache_t = now
        return self._spec_cache

    def _update_waterfalls(self, relays: list[dict]) -> None:
        if Image is None:
            return
        spec = self._fetch_spectrum()
        by_id: dict[str, dict] = {}
        for group in spec.get("rx") or []:
            if not isinstance(group, dict):
                continue
            for ch in group.get("ch") or []:
                if not isinstance(ch, dict):
                    continue
                rid = str(ch.get("relay") or "")
                if rid:
                    by_id[rid] = ch
        width = 96
        for r in self._wf_relays(relays):
            rid = str(r.get("id") or "")
            if not rid:
                continue
            ch = by_id.get(rid)
            bins = list((ch or {}).get("bins") or [])
            if not bins:
                continue
            key = tuple(int(x) for x in bins[:128])
            if self._wf_last_bins.get(rid) == key:
                continue
            self._wf_last_bins[rid] = key
            img = self._wf_imgs.get(rid)
            if img is None or img.size[0] != width:
                img = Image.new("RGB", (width, WF_HISTORY), (8, 12, 24))
                self._wf_imgs[rid] = img
            # eine Zeile nach unten schieben, neue oben
            shifted = img.crop((0, 0, width, WF_HISTORY - 1))
            img.paste(shifted, (0, 1))
            open_ch = bool((ch or {}).get("open") or r.get("open"))
            dim = 1.0 if open_ch else 0.85
            n = len(bins)
            pix = img.load()
            for x in range(width):
                t = x / max(1, width - 1)
                pos = t * max(0, n - 1)
                i0 = int(pos)
                i1 = min(n - 1, i0 + 1)
                f = pos - i0
                raw = (bins[i0] if i0 < n else 0) * (1 - f) + (bins[i1] if i1 < n else 0) * f
                v = int(min(255, max(0, round(50 + 205 * ((raw / 255.0) ** 1.05) * dim))))
                pix[x, 0] = _PALETTE[v]

    def _fallback_ap_active(self) -> bool:
        try:
            from network_nm import fallback_ap_active

            return bool(fallback_ap_active())
        except Exception:
            return False

    def _local_ips(self) -> list[str]:
        # LAN-Rettung 192.168.4.2 und AP 192.168.4.1 nicht mit echter DHCP-IP vermischen
        fallback_ips = {"192.168.4.1", "192.168.4.2"}
        ap_ip = "192.168.4.1"
        primary: list[str] = []
        fallback: list[str] = []
        try:
            out = subprocess.check_output(["hostname", "-I"], text=True, timeout=1.5)
            for part in out.split():
                p = part.strip()
                # nur IPv4 – kompakter auf 480 px
                if not p or p.count(".") != 3 or p.startswith("127.") or p in primary or p in fallback:
                    continue
                if p in fallback_ips:
                    fallback.append(p)
                else:
                    primary.append(p)
        except Exception:
            pass
        ips = primary + fallback
        if not ips:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                ips.append(s.getsockname()[0])
                s.close()
            except Exception:
                pass
        # AP aktiv: 4.1 mit anzeigen (auch neben LAN), sonst Rettungs-IPs ausblenden
        if self._fallback_ap_active():
            ordered = [p for p in primary if p != ap_ip]
            if ap_ip not in ordered:
                ordered.append(ap_ip)
            return ordered[:2]
        if primary:
            return primary[:2]
        return ips[:2]

    def _recording_counts(self, relays: list[dict]) -> list[tuple[str, int]]:
        """Zähler inkl. Archiv (NAS/USB), nicht nur SD local_present."""
        counts: dict[str, int] = {}
        try:
            import db

            # Gesamtkatalog (auch wenn Datei nur noch auf NAS liegt)
            rows = db.get_conn().execute(
                "SELECT relay, COUNT(*) AS n FROM recordings GROUP BY relay"
            ).fetchall()
            for row in rows:
                counts[str(row["relay"])] = int(row["n"])
            # Archiv-Dateien ohne Katalogzeile (ältere NAS-Bestände) ergänzen
            try:
                arch = db.get_conn().execute(
                    "SELECT relay, COUNT(DISTINCT name) AS n FROM archive_files GROUP BY relay"
                ).fetchall()
                for row in arch:
                    rid = str(row["relay"])
                    counts[rid] = max(int(counts.get(rid, 0)), int(row["n"]))
            except Exception:
                pass
        except Exception:
            # Fallback: lokaler Index days.json
            try:
                from config_loader import load_config
                from player_sources import local_index_dir

                cfg = load_config(self._config_path) if self._config_path else None
                index_dir = local_index_dir(cfg) if cfg is not None else None
                if index_dir and index_dir.is_dir():
                    for r in relays:
                        rid = str(r.get("id") or "")
                        path = index_dir / rid / "days.json"
                        if not path.is_file():
                            continue
                        try:
                            data = json.loads(path.read_text(encoding="utf-8"))
                            days = data.get("days") if isinstance(data, dict) else None
                            if isinstance(days, list):
                                n = 0
                                for day in days:
                                    if isinstance(day, dict):
                                        n += int(day.get("count") or 0)
                                    else:
                                        n += 1
                                counts[rid] = n
                        except Exception:
                            pass
            except Exception:
                pass
        out: list[tuple[str, int]] = []
        for r in relays:
            rid = str(r.get("id") or "")
            if not rid or rid.startswith("demo-"):
                continue
            out.append((str(r.get("name") or rid), int(counts.get(rid, 0))))
        return out

    def _dashboard_data(self, relays: list[dict]) -> dict[str, Any]:
        now = time.time()
        # CPU/RAM/Temp häufiger; Speicher/Dienste etwas seltener – gemeinsamer Cache ~8 s
        if now - self._dash_cache_t < 8 and self._dash_cache:
            return self._dash_cache
        storage: dict = {}
        services: list[dict] = []
        host: dict = {}
        db_info: dict = {}
        ntp_info: dict = {}
        try:
            from config_loader import load_config
            from dashboard_info import db_health, storage_snapshot, system_info
            from services_ctl import all_statuses

            cfg = load_config(self._config_path) if self._config_path else None
            if cfg is not None:
                storage = storage_snapshot(cfg) or {}
            services = all_statuses() or []
            host = system_info() or {}
            try:
                db_info = db_health(self._locale()) or {}
            except Exception as e:
                log.debug("dashboard db: %s", e)
            try:
                from time_ctl import ntp_brief

                ntp_info = ntp_brief() or {}
            except Exception as e:
                log.debug("dashboard ntp: %s", e)
        except Exception as e:
            log.debug("dashboard data: %s", e)
        transcript: dict = {}
        upload_open: dict[str, int] = {"usb": 0, "nas": 0, "ftp": 0}
        try:
            from config_loader import load_config as _load_cfg
            from dashboard_info import transcript_status
            import db as _db

            cfg2 = _load_cfg(self._config_path) if self._config_path else None
            if cfg2 is not None:
                transcript = transcript_status(cfg2) or {}
            counts = _db.queue_counts()
            for t in ("usb", "nas", "ftp"):
                c = counts.get(t) or {}
                upload_open[t] = int(c.get("pending") or 0) + int(c.get("error") or 0) + int(c.get("disabled") or 0)
        except Exception as e:
            log.debug("dashboard transcript/upload: %s", e)
        data = {
            "storage": storage,
            "ips": self._local_ips(),
            "services": services,
            "host": host,
            "db": db_info,
            "ntp": ntp_info,
            "rec_counts": self._recording_counts(relays),
            "ap_active": self._fallback_ap_active(),
            "transcript": transcript,
            "upload_open": upload_open,
        }
        self._dash_cache = data
        self._dash_cache_t = now
        return data

    def _flash(self, msg: str, *, seconds: float = 2.5) -> None:
        self._flash_msg = str(msg or "")
        self._flash_until = time.time() + max(0.5, float(seconds))
        self._dirty.set()

    def _restart_service(self, key: str) -> None:
        key = str(key or "").strip()
        if not key:
            return
        loc = self._locale()
        name = widgets.service_label(loc, key)

        def _work() -> None:
            try:
                from services_ctl import control

                self._flash(widgets._t(loc, "lcd.svc_restarting", name=name))
                ok, msg = control(key, "restart")
                self._dash_cache_t = 0.0
                if ok:
                    self._flash(widgets._t(loc, "lcd.svc_restarted", name=name))
                else:
                    self._flash(widgets._t(loc, "lcd.svc_restart_fail", name=name) + f" {msg}"[:40])
            except Exception as exc:
                log.warning("svc restart %s: %s", key, exc)
                self._flash(widgets._t(loc, "lcd.svc_restart_fail", name=name))

        threading.Thread(target=_work, name=f"svc-restart-{key}", daemon=True).start()

    def _restart_services_all(self) -> None:
        """RX/Upload/Transkript neu starten (Display/Web einzeln, sonst UI tot)."""

        def _work() -> None:
            loc = self._locale()
            try:
                from services_ctl import control

                name = widgets._t(loc, "lcd.svc_restart_all_sub")
                self._flash(widgets._t(loc, "lcd.svc_restarting", name=name), seconds=8.0)
                for key in ("upload", "multi-rx", "transcript"):
                    try:
                        control(key, "restart")
                    except Exception as exc:
                        log.debug("restart all %s: %s", key, exc)
                self._dash_cache_t = 0.0
                self._flash(widgets._t(loc, "lcd.svc_restarted", name=name))
            except Exception as exc:
                log.warning("restart all: %s", exc)
                self._flash(widgets._t(loc, "lcd.svc_restart_fail", name="—"))

        threading.Thread(target=_work, name="svc-restart-all", daemon=True).start()

    def _run_power_action(self, action: str) -> None:
        action = str(action or "").strip()
        loc = self._locale()
        self._flash(widgets._t(loc, "lcd.power_scheduled"), seconds=5.0)

        def _work() -> None:
            try:
                from power_ctl import schedule_poweroff, schedule_reboot

                if action == "reboot":
                    schedule_reboot(delay_s=1.5)
                elif action == "poweroff":
                    schedule_poweroff(delay_s=1.5)
            except Exception as exc:
                log.warning("power %s: %s", action, exc)
                self._flash(str(exc)[:48], seconds=4.0)

        threading.Thread(target=_work, name=f"pi-{action}", daemon=True).start()

    def _file_playing_for_anal(self) -> bool:
        """True, wenn FilePlayer das Analyse-Relais gerade abspielt."""
        fp = self.file_player
        if fp is None:
            return False
        try:
            st = fp.status()
        except Exception:
            return False
        if not st.get("playing"):
            return False
        rid = str(st.get("relay_id") or "")
        return (not rid) or rid == str(self._anal_relay or "")

    def _apply_anal_pcm(self, pcm: bytes) -> None:
        m = analyze_pcm16(pcm)
        if not m.get("ok"):
            # zu wenig PCM / noch puffern – alte Werte halten, nicht auf Null springen
            if self._anal_metrics and not self._anal_metrics.get("gated"):
                return
            self._anal_metrics = m
            return
        fft_db = self._anal_fft.update(list(m.get("fft") or []))
        m["fft_db"] = fft_db
        fft_n = self._anal_fft_scale.update(fft_db)
        m["fft"] = fft_n
        m["fft_hold"] = self._anal_hold.update(fft_n)
        bands_db = self._anal_bands.update(list(m.get("bands") or []))
        m["bands_db"] = bands_db
        # Anzeige: relativ zu Rauschboden/Decke (0…1), nicht feste dB-Skala
        m["bands"] = self._anal_scale.update(bands_db)
        m["gated"] = False
        self._anal_metrics = m

    def _update_anal_metrics(self) -> None:
        # Dateiwiedergabe: PCM vom FilePlayer (kein Live-Hub / keine Rauschsperre)
        if self._file_playing_for_anal():
            pcm = b""
            fp = self.file_player
            if fp is not None and hasattr(fp, "peek_pcm"):
                try:
                    pcm = fp.peek_pcm(3072) or b""
                except Exception:
                    pcm = b""
            self._apply_anal_pcm(pcm)
            return

        # Live: geschlossen → alle Anzeigen leer (kein Rausch-Vollanschlag)
        if not self._anal_relay_open():
            if not self._anal_metrics.get("gated"):
                self._reset_anal_smoothing()
            idle = self._idle_anal_metrics()
            if not idle.get("band_labels"):
                try:
                    from .audio_anal import EQ_LABELS

                    idle["band_labels"] = list(EQ_LABELS)
                except Exception:
                    pass
            self._anal_metrics = idle
            return

        sr = self._anal_stream
        pcm = b""
        if sr is not None:
            try:
                # 1024 Samples = 2048 B; etwas Kopfraum für frische Blöcke
                pcm = sr.peek_latest(3072)
            except Exception:
                pcm = b""
        self._apply_anal_pcm(pcm)

    # ------------------------------------------------------------------ Render

    def _paint_page(
        self,
        img,
        *,
        page: str,
        wf_page: int,
        hits: list[widgets.HitRect],
        interactive: bool,
        ctx: dict[str, Any],
    ) -> None:
        """Eine Seite in img zeichnen. interactive=False: keine Scroll-Nebenwirkungen."""
        theme = self._theme
        if theme is None:
            return
        relays: list[dict] = ctx["relays"]
        sdr_ok = bool(ctx["sdr_ok"])
        title = str(ctx["title"])
        clock_local = str(ctx["clock_local"])
        clock_utc = str(ctx["clock_utc"])
        loc = str(ctx["locale"])
        monitored: set[str] = ctx["monitored"]
        active_id = str(ctx["active_id"])
        astat: dict = ctx["astat"]
        h = img.height

        if page == "relays":
            if interactive and active_id and active_id != self._last_active_id and not self._dragging:
                self._scroll_active_to_center(relays, active_id, h)
            if interactive:
                self._last_active_id = active_id
            clamped = widgets.draw_relay_list(
                img,
                theme,
                relays=relays,
                scroll=int(self._scroll),
                active_id=active_id,
                monitored_ids=monitored,
                playing=bool(astat.get("playing")),
                hits=hits,
            )
            if interactive:
                if abs(clamped - self._scroll) >= 1:
                    self._vel = 0.0
                self._scroll = clamped
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )
            active_name = ""
            rid = str(astat.get("relay_id") or "")
            for r in relays:
                if r.get("id") == rid:
                    active_name = str(r.get("name") or rid)
                    break
            if not active_name and monitored:
                active_name = widgets._t(loc, "lcd.relays_selected", n=len(monitored))
            fp_st = self.file_player.status() if self.file_player else {}
            file_on = bool(fp_st.get("active"))
            footer_name = active_name or rid
            if file_on:
                frid = str(fp_st.get("relay_id") or "")
                for r in relays:
                    if r.get("id") == frid:
                        footer_name = str(r.get("name") or frid)
                        break
                if not footer_name:
                    footer_name = frid
            widgets.draw_footer(
                img,
                theme,
                playing=bool(astat.get("playing")) or file_on,
                active_name=footer_name,
                volume=int(astat.get("volume", 50)),
                muted=bool(astat.get("muted")),
                hits=hits,
                locale=loc,
                file_playback=file_on,
            )
        elif page == "dashboard":
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )
            dash = self._dashboard_data(relays)
            widgets.draw_system_dashboard(
                img,
                theme,
                storage=dash.get("storage") or {},
                ips=list(dash.get("ips") or []),
                services=list(dash.get("services") or []),
                host=dash.get("host") or {},
                db=dash.get("db") or {},
                ntp=dash.get("ntp") or {},
                locale=loc,
                ap_active=bool(dash.get("ap_active")),
            )
        elif page == "recordings":
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )
            dash = self._dashboard_data(relays)
            clamped = widgets.draw_recordings_page(
                img,
                theme,
                rec_counts=list(dash.get("rec_counts") or []),
                scroll=int(self._rec_scroll),
                locale=loc,
            )
            if interactive:
                if abs(clamped - self._rec_scroll) >= 1:
                    self._vel = 0.0
                self._rec_scroll = clamped
        elif page == "control":
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )
            dash = self._dashboard_data(relays)
            flash = ""
            if self._flash_msg and time.time() < self._flash_until:
                flash = self._flash_msg
            elif self._flash_msg and time.time() >= self._flash_until:
                self._flash_msg = ""
            widgets.draw_control_page(
                img,
                theme,
                services=list(dash.get("services") or []),
                transcript=dash.get("transcript") or {},
                upload_open=dash.get("upload_open") or {},
                locale=loc,
                confirm=str(self._confirm or ""),
                flash=flash,
                hits=hits,
            )
        elif page == "waterfall":
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )
            wf_rows = ctx.get("wf_relays") or self._wf_relays(relays)
            start = int(wf_page) * WF_MAX_COLS
            chunk = wf_rows[start : start + WF_MAX_COLS]
            panels = []
            for r in chunk:
                rid = str(r.get("id") or "")
                panels.append(
                    {
                        "id": rid,
                        "name": r.get("name") or rid,
                        "frequency_hz": r.get("frequency_hz") or 0,
                        "image": self._wf_imgs.get(rid),
                    }
                )
            widgets.draw_waterfall_page(
                img,
                theme,
                panels=panels,
                monitored_ids=monitored,
                hits=hits,
                locale=loc,
            )
        elif page == "player":
            self._ensure_player_pages()
            rows = self._player_page_rows()
            segs_map: dict[str, list] = {}
            fp_st = self.file_player.status() if self.file_player else {}
            # Während Scroll/Scrub/Swipe: leichte Balken statt Pixel-Wellenform
            fast = (not interactive) or bool(
                self._dragging
                or self._player_scrubbing
                or self._hdragging
                or self._slide_anim
                or abs(self._vel) >= 25
            )
            self._sync_cfg_from_disk()
            cfg = self._cfg_obj
            raw = dict(self._raw_cfg or {})
            if cfg is not None:
                raw = dict(cfg.raw)
            # Marker der laufenden Aufnahme folgen (nicht während Scrub/Drag)
            if interactive and (not fast) and fp_st.get("playing") and cfg is not None:
                try:
                    rid_fp = str(fp_st.get("relay_id") or "")
                    path_fp = str(fp_st.get("path") or "")
                    pos_s = float(fp_st.get("position_s") or 0)
                    if rid_fp and path_fp:
                        for seg in self._player_state.segments(
                            raw, cfg, rid_fp, load_waveforms=False
                        ):
                            if seg.get("path") == path_fp:
                                self._player_state.t_ms = int(seg["start_ms"] + pos_s * 1000)
                                break
                except Exception:
                    pass
            # Segmente nur für sichtbare Zeilen (+1 Puffer).
            # Beim Wischen: keine Waveform-JSONs von NAS/USB lesen.
            # Im Ruhezustand: Waveforms nach und nach (Budget), damit SPI nicht hängt.
            wf_pending = False
            try:
                if cfg is not None and rows:
                    body_h, row_h, _ms = widgets.player_list_metrics(img.height, len(rows))
                    first = max(0, int(self._player_scroll) // max(1, row_h))
                    visible = max(2, (body_h + row_h - 1) // max(1, row_h)) + 1
                    for row in rows[first : first + visible]:
                        rid = str(row.get("id") or "")
                        if not rid:
                            continue
                        segs = self._player_state.segments(
                            raw,
                            cfg,
                            rid,
                            load_waveforms=False,
                        )
                        if not fast:
                            self._player_state.attach_waveforms(segs, budget=4)
                            if self._player_state.waveforms_pending(segs):
                                wf_pending = True
                        segs_map[rid] = segs
            except Exception as e:
                log.debug("player segs: %s", e)
            if interactive and wf_pending and not fast:
                # Nächstes Frame lädt weitere Waveforms nach
                self._dirty.set()
            clamped = widgets.draw_player_page(
                img,
                theme,
                rows=rows,
                scroll=int(self._player_scroll),
                t_ms=int(self._player_state.t_ms),
                span_ms=int(self._player_state.span_ms),
                segments_by_relay=segs_map,
                active_relay=str(self._player_state.active_relay or ""),
                file_playing=bool(fp_st.get("playing")),
                file_relay=str(fp_st.get("relay_id") or ""),
                hits=hits,
                locale=loc,
                fast=fast,
            )
            if interactive:
                if abs(clamped - self._player_scroll) >= 1:
                    self._vel = 0.0
                self._player_scroll = clamped
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )
        elif page == "analyze":
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )
            if interactive:
                self._update_anal_metrics()
            name = self._anal_relay
            mhz = ""
            for r in relays:
                if str(r.get("id") or "") == self._anal_relay:
                    name = str(r.get("name") or self._anal_relay)
                    try:
                        mhz = f"{float(r.get('frequency_hz') or 0) / 1e6:.3f} MHz"
                    except Exception:
                        mhz = ""
                    break
            widgets.draw_analyze_page(
                img,
                theme,
                title=name,
                subtitle=mhz,
                metrics=self._anal_metrics,
                hits=hits,
                locale=loc,
            )
        else:
            widgets.draw_header(
                img, theme, title=title, sdr_ok=sdr_ok, clock_local=clock_local, clock_utc=clock_utc, hits=hits, locale=loc,
            )

    def _render(self) -> None:
        if not self._lcd or not self._lcd.ok or self._theme is None or Image is None:
            return
        w, h = int(self.td["width"]), int(self.td["height"])
        callsign = str(self.td.get("callsign") or "").strip()
        title = f"WebSDR {callsign}".strip()
        now = time.time()
        if now - self._relay_cache_t >= 0.35:
            self._relay_cache = self._collect_relays()
            self._relay_cache_t = now
        relays, sdr_ok = self._relay_cache
        wf_relays = self._wf_relays(relays)
        wf_count = self._wf_page_count(len(wf_relays))
        if self._wf_page >= wf_count:
            self._wf_page = max(0, wf_count - 1)
        if self._page == "waterfall" and wf_count == 0:
            self._set_page("relays")
            return
        try:
            from time_ctl import zoneinfo_display

            now_dt = datetime.now(zoneinfo_display())
        except Exception:
            now_dt = datetime.now().astimezone()
        clock_local = now_dt.strftime("%H:%M")
        clock_utc = datetime.now(timezone.utc).strftime("%H:%M")
        astat = self.audio.status() if self.audio else {}
        monitored = {str(x) for x in (astat.get("monitored_relays") or [])}
        active_id = str(astat.get("relay_id") or "")
        loc = self._locale()
        ctx = {
            "relays": relays,
            "wf_relays": wf_relays,
            "sdr_ok": sdr_ok,
            "title": title,
            "clock_local": clock_local,
            "clock_utc": clock_utc,
            "locale": loc,
            "monitored": monitored,
            "active_id": active_id,
            "astat": astat,
        }

        # Wasserfälle vor dem Zeichnen aktualisieren (auch für Nachbar-WF-Seite)
        if self._page == "waterfall" or (
            self._slide_to is not None and self._slide_to[0] == "waterfall"
        ):
            self._update_waterfalls(wf_relays)

        sliding = abs(self._slide_x) > 0.5 and self._page != "analyze"
        hits: list[widgets.HitRect] = []

        cur_idx = self._stack_page_index()
        if sliding:
            img_from = Image.new("RGB", (w, h), self._theme.rgb("bg"))
            self._paint_page(
                img_from,
                page=self._page,
                wf_page=cur_idx,
                hits=[],
                interactive=False,
                ctx=ctx,
            )
            canvas = Image.new("RGB", (w, h), self._theme.rgb("bg"))
            ox = int(round(self._slide_x))
            # Kopfzeile steht, nur der Inhalt darunter wandert mit dem Finger
            top = widgets.HEADER_H
            canvas.paste(img_from.crop((0, top, w, h)), (ox, top))
            if self._slide_to is not None:
                img_to = Image.new("RGB", (w, h), self._theme.rgb("bg"))
                to_page, to_wf = self._slide_to
                self._paint_page(
                    img_to,
                    page=to_page,
                    wf_page=to_wf,
                    hits=[],
                    interactive=False,
                    ctx=ctx,
                )
                body_to = img_to.crop((0, top, w, h))
                if ox >= 0:
                    canvas.paste(body_to, (ox - w, top))
                else:
                    canvas.paste(body_to, (ox + w, top))
            canvas.paste(img_from.crop((0, 0, w, top)), (0, 0))
            img = canvas
        else:
            img = Image.new("RGB", (w, h), self._theme.rgb("bg"))
            self._paint_page(
                img,
                page=self._page,
                wf_page=cur_idx,
                hits=hits,
                interactive=True,
                ctx=ctx,
            )

        with self._lock:
            self._hits = hits
        self._lcd.update_rect(0, 0, w, h, _to_rgb565(img))

    def _loop(self) -> None:
        while not self._stop.is_set():
            speech_id = self._active_speech_relay()
            if speech_id:
                self._last_activity = time.time()
            auto_off = bool(self.td.get("auto_off_enabled", True))
            secs = int(self.td.get("auto_off_seconds", 300))
            if auto_off and not self._standby and (time.time() - self._last_activity) >= secs:
                self._enter_standby()
            if self._standby:
                if self._touch and self._int_usable and self.td.get("wake_on_touch", True):
                    if self._touch.int_active():
                        self._wake()
                        continue
                if speech_id:
                    self._wake(from_speech=True)
                    continue
                time.sleep(0.05)
                continue
            now = time.time()
            dt = min(0.1, now - self._last_frame_t)
            animating = False
            if self._vol_hold is not None:
                self._tick_vol_hold()
                animating = True
            if self._slide_anim:
                target = float(self._slide_target)
                delta = target - float(self._slide_x)
                # zügiges Einrasten (~180–220 ms)
                step = delta * min(1.0, 14.0 * dt)
                if abs(step) < 6.0 and abs(delta) > 0.5:
                    step = 6.0 if delta > 0 else -6.0
                self._slide_x += step
                if abs(target - self._slide_x) <= 3.0:
                    self._slide_x = target
                    self._finish_slide_anim()
                animating = True
            elif self._page == "relays" and self._auto_scroll_to is not None and not self._dragging:
                target = float(self._auto_scroll_to)
                delta = target - float(self._scroll)
                if abs(delta) < 1.5:
                    self._scroll = target
                    self._auto_scroll_to = None
                else:
                    step = delta * min(1.0, 8.0 * dt)
                    if abs(step) < 2.0:
                        step = 2.0 if delta > 0 else -2.0
                    self._scroll += step
                    animating = True
            elif self._page in ("relays", "recordings", "player") and self._vel and not self._dragging:
                if self._page == "relays":
                    self._scroll += self._vel * dt
                elif self._page == "recordings":
                    self._rec_scroll += self._vel * dt
                else:
                    self._player_scroll += self._vel * dt
                self._vel *= math.exp(-3.5 * dt)
                if abs(self._vel) < 25:
                    self._vel = 0.0
                animating = abs(self._vel) >= 25
            self._last_frame_t = now
            # Periodisch DISPON/Backlight – gegen Soft-Freeze ohne SPI-Hang
            if (
                not self._standby
                and self._lcd is not None
                and (now - self._last_keepalive) >= 20.0
            ):
                self._last_keepalive = now
                try:
                    if not self._lcd.keepalive():
                        log.warning("Display Keepalive fehlgeschlagen")
                except Exception as e:
                    log.warning("keepalive: %s", e)
            try:
                self._render()
            except Exception as e:
                log.warning("render: %s", e)
                if self._lcd is not None and (
                    not self._lcd.ok
                    or self._lcd.seconds_since_ok() > 6.0
                    or int(getattr(self._lcd, "fail_streak", 0) or 0) > 0
                ):
                    self._recover_lcd("render")
                    time.sleep(0.05)
                    continue
            # Nur echte SPI-Blits halten healthy() – kein Fake-mark_ok nach Software-Render
            sliding = self._hdragging or self._slide_anim or abs(self._slide_x) > 0.5
            if animating or self._dragging or sliding or self._auto_scroll_to is not None:
                self._dirty.clear()
                # Player-Wellenform ist teuer: max. ~20 fps, sonst SPI-Timeout/Recover
                if self._page == "player" or (
                    self._slide_to is not None and self._slide_to[0] == "player"
                ):
                    time.sleep(0.05)
                else:
                    time.sleep(0.008 if sliding else 0.005)
            elif self._page == "analyze":
                # ~20–25 fps: Audioanalyse soll dem Signal folgen
                self._dirty.wait(0.04)
                self._dirty.clear()
            elif self._page == "player":
                fp_on = bool(self.file_player and self.file_player.status().get("playing"))
                self._dirty.wait(0.05 if fp_on or self._player_scrubbing else 0.2)
                self._dirty.clear()
            elif self._page == "waterfall":
                self._dirty.wait(0.12)
                self._dirty.clear()
            elif self._page == "control":
                self._dirty.wait(0.5)
                self._dirty.clear()
            else:
                self._dirty.wait(0.35)
                self._dirty.clear()
