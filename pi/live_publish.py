#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Öffentliches Live-Hören ohne offenen Pi-Port (Push-Architektur).

Der Pi baut ausschließlich ausgehende HTTPS-Verbindungen zum Webspace auf:
  - Status-POST (~1–2 s); Antwort nennt „want“ (Zuhörer) und „noise“ (Rauschen mithören)
  - für alle freigegebenen Kanäle (gedeckelt durch live_max_streams) läuft dauerhaft
    ein Encoder (lame, CBR, ohne Bit-Reservoir) und pusht ~1 s lange MP3-Segmente
    an live-ingest.php – auch ohne Zuhörer, damit Mithören sofort starten kann
  - Rauschsperre wie lokal: Hub force=0 → Stille wenn zu; force=1 → Rauschen.
    Umschalten reconnectet nur den WAV-Eingang (kein kompletter Worker-Neustart)

Besucher laden nur statische Dateien vom Webspace.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import queue
import secrets
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from app_log import get_logger
from runtime_home import HOME

HUB_URL = os.environ.get("WEBSDR_LIVE_HUB", "http://127.0.0.1:8090")
STATUS_EVERY_S = 2.0
STATUS_LISTEN_S = 0.8  # mit Zuhörer schneller auf Rauschsperre-Umschaltung reagieren
SPEC_EVERY_S = 0.45  # Spec seltener – Audio-HTTPS hat Vorrang
PREROLL_FRAMES = 3
# Max. parallele Audio-Pushes (Hoster verkraftet keine 5× HTTPS gleichzeitig)
_PUSH_SLOTS = threading.Semaphore(1)
_VALID_KBPS = (8, 16, 24, 32, 40, 48, 56, 64)
SPEC_WANT_ID = "_spec"

_BR_V1 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
_BR_V2 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
_SR = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _log(msg: str) -> None:
    get_logger("LIVE").info(msg)


def _warn(msg: str) -> None:
    get_logger("LIVE").warning(msg)


# ---------------------------------------------------------------- Dateien auf dem Webspace-Paket

def new_secret() -> str:
    return secrets.token_hex(24)


def _site() -> Path:
    return HOME / "site"


def _write_if_changed(path: Path, text: str) -> bool:
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return True


_LIVE_HTACCESS_OPEN = (
    "# Live-Segmente: nie cachen, CORS erlauben (lokaler Player liest vom Webspace)\n"
    "<IfModule mod_headers.c>\n"
    '  Header set Cache-Control "private, no-store, max-age=0"\n'
    '  Header set Pragma "no-cache"\n'
    '  Header set Expires "0"\n'
    '  Header set X-Content-Type-Options "nosniff"\n'
    '  Header set Referrer-Policy "no-referrer"\n'
    '  Header set Access-Control-Allow-Origin "*"\n'
    "</IfModule>\n"
    "<IfModule mod_expires.c>\n"
    "  ExpiresActive Off\n"
    "</IfModule>\n"
    '<FilesMatch "^\\.want-|^\\.stream-slot-|\\.tmp$">\n'
    "  <IfModule mod_authz_core.c>\n"
    "    Require all denied\n"
    "  </IfModule>\n"
    "  <IfModule !mod_authz_core.c>\n"
    "    Order deny,allow\n"
    "    Deny from all\n"
    "  </IfModule>\n"
    "</FilesMatch>\n"
)


def order_player_relay_ids(raw: dict[str, Any], ids: list) -> list[str]:
    """Kanal-IDs in Config-Reihenfolge (HF-Relais, dann fmnet_channels; …-in unter Parent)."""
    rank = {
        str(e.get("id")): i
        for i, e in enumerate(raw.get("relays") or [])
        if isinstance(e, dict) and e.get("id")
    }
    base = max(rank.values(), default=-1) + 1
    for i, entry in enumerate(raw.get("fmnet_channels") or []):
        if isinstance(entry, dict) and entry.get("id"):
            rank[str(entry["id"])] = base + i

    def key(x: object) -> tuple:
        sid = str(x)
        parent = sid[:-3] if sid.endswith("-in") else sid
        return (rank.get(parent, 10_000), 1 if sid.endswith("-in") else 0, sid)

    out: list[str] = []
    seen: set[str] = set()
    for x in sorted((str(i) for i in ids), key=key):
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def ensure_player_live_relay(raw: dict[str, Any], relay_id: str) -> bool:
    """Neues Live-Relais in Webplayer-Listen (öffentlich + Embed-Teilauswahl)."""
    rid = str(relay_id or "").strip()
    if not rid:
        return False
    pl = raw.get("player")
    if not isinstance(pl, dict):
        return False
    changed = False
    pub = list(pl.get("live_public_relays") or [])
    if rid not in pub:
        pub.append(rid)
        pl["live_public_relays"] = order_player_relay_ids(raw, pub)
        changed = True
    emb = pl.get("live_embed_relays")
    if isinstance(emb, list) and rid not in emb:
        pl["live_embed_relays"] = order_player_relay_ids(raw, list(emb) + [rid])
        changed = True
    return changed


def remove_player_live_relay(raw: dict[str, Any], relay_id: str) -> bool:
    rid = str(relay_id or "").strip()
    if not rid:
        return False
    pl = raw.get("player")
    if not isinstance(pl, dict):
        return False
    changed = False
    pub = list(pl.get("live_public_relays") or [])
    if rid in pub:
        pl["live_public_relays"] = [x for x in pub if str(x) != rid]
        changed = True
    emb = pl.get("live_embed_relays")
    if isinstance(emb, list) and rid in emb:
        pl["live_embed_relays"] = [x for x in emb if str(x) != rid]
        changed = True
    return changed


def ensure_fm_hub_channel(cfg: Any, relay_id: str) -> None:
    """FM-Kanal im lokalen LiveHub anmelden (Encoder/Dashboard brauchen /live/<id>.wav)."""
    from fmnet_config import parse_channels
    from live_hub_client import LiveIngestClient, hub_status

    rid = str(relay_id or "").strip()
    ch = next((c for c in parse_channels(getattr(cfg, "raw", None) or {}) if c.id == rid), None)
    if ch is None or not ch.live:
        return
    live_cfg = (getattr(cfg, "raw", None) or {}).get("live") or {}
    host = str(live_cfg.get("host") or "127.0.0.1")
    port = int(live_cfg.get("port") or 8090)
    st = hub_status(host, port, timeout=0.6)
    if st and rid in (st.get("channels") or {}):
        return
    LiveIngestClient(host, port).publish_pcm16(
        rid,
        b"",
        open_=False,
        recording=bool(ch.record),
        name=ch.name,
        frequency_hz=float(ch.tg),
    )


def expand_live_relay_ids(player: dict[str, Any], cfg: Any = None) -> list[str]:
    """
    Öffentliche Live-Kanäle exakt wie in live_public_relays gewählt
    (Eingänge ``<id>-in`` nur wenn explizit angehakt, kein Auto).

    Reihenfolge = Relaisverwaltung (Config), nicht A–Z / Speicherreihenfolge.
    """
    allowed = {str(x) for x in (player.get("live_public_relays") or [])}
    if not allowed:
        return []
    out: list[str] = []
    seen: set[str] = set()
    relays_list = list(getattr(cfg, "relays", None) or []) if cfg is not None else []
    if relays_list:
        for r in relays_list:
            rid = str(r.id)
            if rid in allowed and rid not in seen:
                seen.add(rid)
                out.append(rid)
            iid = f"{rid}-in"
            if iid in allowed and iid not in seen:
                seen.add(iid)
                out.append(iid)
    if cfg is not None:
        from fmnet_config import fmnet_player_relays

        for r in fmnet_player_relays(cfg.raw or {}, allowed):
            rid = str(r.id)
            if rid in seen:
                continue
            seen.add(rid)
            out.append(rid)
    for rid in (str(x) for x in (player.get("live_public_relays") or [])):
        if rid in allowed and rid not in seen:
            seen.add(rid)
            out.append(rid)
    return out


def live_embed_channel_options(player: dict[str, Any], cfg: Any = None) -> list[dict[str, Any]]:
    """UI-Zeilen für Embed-Kanalwahl (Ausgabe und Eingabe getrennt, Config-Reihenfolge)."""
    allowed = {str(x) for x in (player.get("live_public_relays") or [])}
    rows: list[dict[str, Any]] = []
    relays_list = list(getattr(cfg, "relays", None) or []) if cfg is not None else []
    if relays_list:
        for r in relays_list:
            rid = str(r.id)
            if rid not in allowed:
                continue
            name = str(getattr(r, "name", None) or rid)
            rows.append({"id": rid, "name": name, "kind": "out", "parent": rid})
            if getattr(r, "input_enabled", False) and getattr(r, "enabled", True):
                rows.append({
                    "id": f"{rid}-in",
                    "name": name,
                    "kind": "in",
                    "parent": rid,
                })
    if cfg is not None:
        from fmnet_config import fmnet_player_relays

        for r in fmnet_player_relays(cfg.raw or {}, allowed):
            rid = str(r.id)
            name = str(r.name or rid)
            rows.append({"id": rid, "name": name, "kind": "fmnet", "parent": rid})
    if rows:
        return rows
    for rid in (str(x) for x in (player.get("live_public_relays") or [])):
        rows.append({"id": rid, "name": rid, "kind": "out", "parent": rid})
    return rows


def resolve_live_embed_relays(player: dict[str, Any], cfg: Any = None) -> list[str]:
    """Effektive Embed-Kanal-IDs (Teilmenge der öffentlichen Live-Kanäle)."""
    allowed = expand_live_relay_ids(player, cfg)
    allow_set = set(allowed)
    chosen = player.get("live_embed_relays")
    if chosen is None:
        return list(allowed)
    if isinstance(chosen, list) and len(chosen) == 0:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for x in chosen or []:
        sid = str(x)
        if sid in allow_set and sid not in seen:
            seen.add(sid)
            out.append(sid)
    return out


def write_live_site_files(player: dict[str, Any], *, protected: bool, raw: Optional[dict] = None) -> bool:
    """live-auth.php + live/.htaccess unter ~/site erzeugen (Rückgabe: etwas geändert)."""
    site = _site()
    enabled = bool(player.get("live_public_enabled")) and bool(player.get("live_secret"))
    cfg = None
    try:
        from config_loader import load_config

        cfg = load_config()
    except Exception:  # noqa: BLE001
        cfg = None
    relays = ",".join(expand_live_relay_ids(player, cfg))
    seg_s = float(player.get("live_segment_s") or 1.0)
    keep = max(8, int(round(14.0 / max(0.5, seg_s))))
    php = (
        "<?php\n"
        "// Auto-generiert – nicht öffentlich abrufen (HTTP gesperrt)\n"
        "declare(strict_types=1);\n"
        f"define('WEBSDR_LIVE_ENABLED', {'true' if enabled else 'false'});\n"
        f"define('WEBSDR_LIVE_SECRET', '{player.get('live_secret') or ''}');\n"
        f"define('WEBSDR_LIVE_RELAYS', '{relays}');\n"
        f"define('WEBSDR_LIVE_KEEP', {keep});\n"
        f"define('WEBSDR_LIVE_STREAM_MAX', {int(player.get('live_max_streams') or 3) + 1});\n"
    )
    changed = _write_if_changed(site / "live-auth.php", php)
    if protected:
        from player_access import DENY_HTACCESS

        ht = DENY_HTACCESS
    else:
        ht = _LIVE_HTACCESS_OPEN
    changed |= _write_if_changed(site / "live" / ".htaccess", ht)
    # Auth-Dateien-Sperre in site/.htaccess muss live-auth.php kennen
    try:
        hp = site / ".htaccess"
        if not hp.is_file() or "live-auth" not in hp.read_text(encoding="utf-8"):
            from player_access import update_htaccess_auth_files

            update_htaccess_auth_files(enabled=True)
            changed = True
    except OSError:
        pass
    # branding.json trägt das Flag live_enabled für den öffentlichen Player
    try:
        from player_branding import write_branding_json

        write_branding_json(player, raw)
    except Exception:  # noqa: BLE001
        pass
    # Live-iframe-Embed (live.html)
    try:
        from player_embeds import sync_live_embed

        sync_live_embed(raw, player=player)
    except Exception:  # noqa: BLE001
        pass
    # Skripte aus dem Paket (falls das Paket neuer ist)
    try:
        from player_access import _ensure_auth_php_scripts

        _ensure_auth_php_scripts(site)
    except Exception:  # noqa: BLE001
        pass
    return changed


# ---------------------------------------------------------------- MP3-Frames

def _parse_frame(b: bytes, i: int) -> Optional[tuple[int, int, int]]:
    """(Länge, Samples, Samplerate) oder None."""
    if i + 4 > len(b) or b[i] != 0xFF or (b[i + 1] & 0xE0) != 0xE0:
        return None
    ver = (b[i + 1] >> 3) & 3
    layer = (b[i + 1] >> 1) & 3
    if ver == 1 or layer != 1:  # reserviert / nicht Layer III
        return None
    br_idx = (b[i + 2] >> 4) & 0xF
    sr_idx = (b[i + 2] >> 2) & 3
    if br_idx in (0, 15) or sr_idx == 3:
        return None
    pad = (b[i + 2] >> 1) & 1
    sr = _SR[ver][sr_idx]
    if ver == 3:
        kbps = _BR_V1[br_idx]
        return (144 * kbps * 1000 // sr + pad, 1152, sr)
    kbps = _BR_V2[br_idx]
    return (72 * kbps * 1000 // sr + pad, 576, sr)


def _sign(secret: str, ts: int, act: str, relay: str, seq: str, body: bytes) -> str:
    msg = f"{ts}|{act}|{relay}|{seq}|{hashlib.sha256(body).hexdigest()}"
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


class _HttpError(Exception):
    def __init__(self, code: int):
        super().__init__(f"HTTP {code}")
        self.code = code


class _Session:
    """HTTPS-Verbindung mit Keep-Alive (TLS-Handshake kostet auf dem Pi ~0,8 s)."""

    def __init__(self, base: str, secret: str):
        u = urllib.parse.urlsplit(base)
        self.https = u.scheme == "https"
        self.host = u.hostname or ""
        self.port = u.port or (443 if self.https else 80)
        self.path = u.path.rstrip("/")
        self.secret = secret
        self.conn: Optional[http.client.HTTPConnection] = None

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001
                pass
            self.conn = None

    def post(self, act: str, relay: str, seq: str, body: bytes,
             params: Optional[dict] = None, timeout: float = 8.0) -> dict[str, Any]:
        q = {"act": act}
        if relay:
            q["relay"] = relay
        if seq:
            q["seq"] = seq
        if params:
            q.update({k: str(v) for k, v in params.items()})
        target = f"{self.path}/live-ingest.php?{urllib.parse.urlencode(q)}"
        ts = int(time.time())
        headers = {
            "Content-Type": "application/octet-stream",
            "X-Live-Ts": str(ts),
            "X-Live-Sig": _sign(self.secret, ts, act, relay, seq, body),
            "User-Agent": "websdr-live/1",
            "Connection": "keep-alive",
        }
        last_exc: Optional[BaseException] = None
        for _attempt in (0, 1):
            try:
                if self.conn is None:
                    if self.https:
                        self.conn = http.client.HTTPSConnection(
                            self.host, self.port, timeout=timeout, context=ssl.create_default_context()
                        )
                    else:
                        self.conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
                self.conn.request("POST", target, body=body, headers=headers)
                resp = self.conn.getresponse()
                raw = resp.read(65536).decode("utf-8", errors="replace")
                if resp.status >= 400:
                    raise _HttpError(resp.status)
                try:
                    return json.loads(raw)
                except ValueError:
                    return {"ok": False, "error": "bad response"}
            except _HttpError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                last_exc = exc
                self.close()
        raise last_exc if last_exc else RuntimeError("post failed")

# ---------------------------------------------------------------- Kanal-Worker

class _RelayWorker:
    """Hub-WAV → lame → MP3-Segmente → HTTPS-Push (ein Thread-Satz je Kanal)."""

    def __init__(self, relay_id: str, base: str, secret: str, kbps: int, seg_s: float, *, force: bool = False):
        self.relay_id = relay_id
        self.base = base
        self.secret = secret
        self.kbps = kbps
        self.seg_s = seg_s
        self.force = bool(force)  # False = Rauschsperre (Hub-Stille), True = inkl. Rauschen
        self.push_enabled = False  # nur bei Zuhörer HTTPS pushen (sonst Hoster-Stau)
        self._stop = threading.Event()
        self._reconnect = threading.Event()
        self._q: "queue.Queue[tuple[int, bytes, dict]]" = queue.Queue(maxsize=8)
        self._seq = int(time.time() * 10)
        self._proc: Optional[subprocess.Popen] = None
        self._threads: list[threading.Thread] = []
        self.alive_since = time.time()
        self.push_ms = 0.0
        self._slow_log = 0.0
        self.session = _Session(base, secret)

    def start(self) -> None:
        for fn, name in ((self._encode_loop, "enc"), (self._push_loop, "push")):
            t = threading.Thread(target=fn, name=f"live-{name}-{self.relay_id}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self._reconnect.set()
        self.session.close()
        p = self._proc
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass

    def set_force(self, force: bool) -> None:
        """Rauschsperre umschalten: WAV neu verbinden, Push-Thread bleibt."""
        want = bool(force)
        if want == self.force and not self._reconnect.is_set():
            return
        self.force = want
        self._reconnect.set()
        p = self._proc
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass
        # Alte Segmente (Stille bzw. Rauschen) nicht nachschieben
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        mode = "mit Rauschen" if want else "Rauschsperre"
        _log(f"{self.relay_id}: Live-Encoder → {mode}")

    # ---- Encoder
    def _encode_loop(self) -> None:
        while not self._stop.is_set():
            self._reconnect.clear()
            try:
                self._encode_once()
            except Exception as exc:  # noqa: BLE001
                _warn(f"{self.relay_id}: Encoder-Fehler: {exc}")
            if self._stop.is_set():
                break
            # Nach Force-Wechsel sofort neu, sonst kurze Pause
            self._stop.wait(0.15 if self._reconnect.is_set() else 0.6)

    def _encode_once(self) -> None:
        force = "1" if self.force else "0"
        url = f"{HUB_URL}/live/{urllib.parse.quote(self.relay_id)}.wav?force={force}"
        with urllib.request.urlopen(url, timeout=10) as src:  # noqa: S310
            hdr = src.read(44)
            if len(hdr) < 44:
                return
            sr = struct.unpack("<I", hdr[24:28])[0] or 16000
            cmd = [
                "lame", "--quiet", "--nores", "-q", "7", "-t", "-r", "-s", f"{sr / 1000:g}",
                "--signed", "--little-endian", "--bitwidth", "16", "-m", "m",
                "-b", str(self.kbps), "--cbr", "-", "-",
            ]
            self._proc = proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
            )
            feeder = threading.Thread(target=self._feed, args=(src, proc), daemon=True)
            feeder.start()
            try:
                self._cut(proc, sr)
            finally:
                try:
                    proc.kill()
                except OSError:
                    pass
                self._proc = None

    def _feed(self, src, proc: subprocess.Popen) -> None:
        try:
            while not self._stop.is_set() and not self._reconnect.is_set():
                chunk = src.read(3200)
                if not chunk:
                    break
                proc.stdin.write(chunk)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                proc.stdin.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    def _cut(self, proc: subprocess.Popen, sr: int) -> None:
        """lame-Ausgabe in Frames zerlegen und alle seg_s Sekunden ein Segment bilden."""
        buf = b""
        frames: list[bytes] = []  # Frames des aktuellen Segments (neu)
        pre: list[bytes] = []  # Preroll aus dem vorherigen Segment
        samples = 0
        frame_samples = 576
        target_samples = None
        out = proc.stdout
        assert out is not None
        while not self._stop.is_set() and not self._reconnect.is_set():
            data = out.read(512)
            if not data:
                return
            buf += data
            while True:
                fr = _parse_frame(buf, 0)
                if fr is None:
                    # Sync verloren / Müll am Anfang: bis zum nächsten Syncwort verwerfen
                    j = buf.find(b"\xff", 1)
                    if j < 0:
                        buf = b""
                    elif j > 0:
                        buf = buf[j:]
                    else:
                        buf = buf[1:]
                    break
                flen, fsamp, fsr = fr
                if len(buf) < flen:
                    break
                frame = buf[:flen]
                buf = buf[flen:]
                frame_samples = fsamp
                if target_samples is None:
                    target_samples = max(frame_samples, int(self.seg_s * fsr))
                frames.append(frame)
                samples += fsamp
                if samples >= target_samples:
                    self._emit(pre, frames, fsamp, fsr)
                    pre = frames[-PREROLL_FRAMES:]
                    frames = []
                    samples = 0

    def _emit(self, pre: list[bytes], frames: list[bytes], fsamp: int, sr: int) -> None:
        body = b"".join(pre) + b"".join(frames)
        meta = {
            "pre": len(pre),
            "pb": sum(len(f) for f in pre),
            "dur": round(len(frames) * fsamp / sr, 4),
            "fs": round(fsamp / sr, 6),
            "sr": sr,
        }
        self._seq += 1
        try:
            self._q.put_nowait((self._seq, body, meta))
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait((self._seq, body, meta))
            except queue.Full:
                pass

    # ---- Push
    def _push_loop(self) -> None:
        fails = 0
        while not self._stop.is_set():
            if not self.push_enabled:
                # Ohne Zuhörer: Queue leeren, nicht zum Hoster pushen
                try:
                    while True:
                        self._q.get_nowait()
                except queue.Empty:
                    pass
                self._stop.wait(0.4)
                continue
            try:
                seq, body, meta = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            # Stau abbauen: nur das neueste Segment senden, wenn sich mehrere angesammelt haben
            while self._q.qsize() > 1 and not self._stop.is_set():
                try:
                    seq, body, meta = self._q.get_nowait()
                except queue.Empty:
                    break
            got_slot = False
            try:
                # Global drosseln: sonst blockieren 5 HTTPS-Pushes gegenseitig (~25 s)
                got_slot = _PUSH_SLOTS.acquire(timeout=2.0)
                if not got_slot:
                    # Slot voll → Segment verwerfen, nächstes ist frischer
                    continue
                t0 = time.time()
                self.session.post("push", self.relay_id, str(seq), body, meta, timeout=8.0)
                fails = 0
                dt = time.time() - t0
                self.push_ms = 0.8 * self.push_ms + 0.2 * dt * 1000 if self.push_ms else dt * 1000
                if dt > 1.5 and time.time() - self._slow_log > 30:
                    self._slow_log = time.time()
                    _warn(f"{self.relay_id}: Push langsam ({dt:.1f} s, Ø {self.push_ms:.0f} ms)")
            except Exception as exc:  # noqa: BLE001
                fails += 1
                if fails in (1, 5) or fails % 30 == 0:
                    _warn(f"{self.relay_id}: Push fehlgeschlagen ({fails}×): {exc}")
                self._stop.wait(min(2.0, 0.3 * fails))
            finally:
                if got_slot:
                    _PUSH_SLOTS.release()


# ---------------------------------------------------------------- Publisher

class LivePublisher:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._workers: dict[str, _RelayWorker] = {}
        self._last_err = 0.0
        self._files_sig = ""
        self._status_session: Optional[_Session] = None
        self._status_key: Optional[tuple] = None
        self._want_spec = False
        self._want_listen: set[str] = set()
        self._allowed: set[str] = set()
        self._spec_session: Optional[_Session] = None
        self._spec_key: Optional[tuple] = None
        self.last_status: dict[str, Any] = {"ok": False, "error": "not started"}

    def stop_all(self) -> None:
        for w in self._workers.values():
            w.stop()
        self._workers.clear()
        self._want_spec = False
        if self._spec_session is not None:
            self._spec_session.close()
            self._spec_session = None
            self._spec_key = None

    def _hub_status(self) -> dict[str, Any]:
        with urllib.request.urlopen(f"{HUB_URL}/status", timeout=2) as r:  # noqa: S310
            return json.loads(r.read().decode("utf-8", errors="replace"))

    def _hub_spectrum(self) -> dict[str, Any]:
        with urllib.request.urlopen(f"{HUB_URL}/spectrum", timeout=2) as r:  # noqa: S310
            return json.loads(r.read().decode("utf-8", errors="replace"))

    def run(self) -> None:
        _log("Live-Publisher gestartet (wartet auf Freigabe in den Webplayer-Einstellungen)")
        threading.Thread(target=self._spec_loop, name="live-spec", daemon=True).start()
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                if time.time() - self._last_err > 60:
                    _warn(f"Live-Publisher: {exc}")
                    self._last_err = time.time()
            every = STATUS_LISTEN_S if self._want_listen else STATUS_EVERY_S
            self._stop.wait(max(0.2, every - (time.time() - t0)))

    def _spec_loop(self) -> None:
        """Schneller Spektrum-Push getrennt vom Status-Tick (~5 Hz bei Bedarf)."""
        fails = 0
        while not self._stop.is_set():
            if not self._want_spec or self._status_key is None:
                if self._spec_session is not None:
                    self._spec_session.close()
                    self._spec_session = None
                    self._spec_key = None
                self._stop.wait(0.5)
                continue
            try:
                # Eigene Keep-Alive-Session (Status-Thread nutzt parallel _status_session)
                if self._spec_key != self._status_key or self._spec_session is None:
                    if self._spec_session is not None:
                        self._spec_session.close()
                    base, secret = self._status_key
                    self._spec_session = _Session(base, secret)
                    self._spec_key = self._status_key
                # Alle öffentlichen Kanäle, unabhängig vom Mithören und vom Audio-Upload
                allowed = self._allowed
                if not allowed:
                    self._stop.wait(SPEC_EVERY_S)
                    continue
                hub = self._hub_spectrum()
                groups = []
                for rx in hub.get("rx") or []:
                    chs = []
                    for c in rx.get("ch") or []:
                        rid = str(c.get("relay") or "")
                        if rid not in allowed:
                            continue
                        bins = c.get("bins") or []
                        if not isinstance(bins, list) or len(bins) > 256:
                            continue
                        clean = [max(0, min(255, int(b))) for b in bins[:96]]
                        chs.append({
                            "relay": rid,
                            "name": str(c.get("name") or rid)[:80],
                            "freq": float(c.get("freq") or 0),
                            "bw": float(c.get("bw") or 0),
                            "open": bool(c.get("open")),
                            "level": round(float(c.get("level") or 0), 4),
                            "bins": clean,
                        })
                    if not chs:
                        continue
                    groups.append({
                        "id": str(rx.get("id") or "")[:64],
                        "label": str(rx.get("label") or rx.get("id") or "")[:80],
                        "center": float(rx.get("center") or 0),
                        "rate": float(rx.get("rate") or 0),
                        "ch": chs,
                    })
                if not groups:
                    self._stop.wait(SPEC_EVERY_S)
                    continue
                body = json.dumps({"rx": groups, "ts": time.time()}, ensure_ascii=False).encode("utf-8")
                self._spec_session.post("spec", "", "", body, timeout=4.0)
                fails = 0
            except Exception as exc:  # noqa: BLE001
                fails += 1
                if fails in (1, 5) or fails % 40 == 0:
                    _warn(f"Spektrum-Push: {exc}")
                if self._spec_session is not None:
                    self._spec_session.close()
                    self._spec_session = None
                self._stop.wait(min(2.0, 0.2 * fails))
                continue
            self._stop.wait(SPEC_EVERY_S)

    def _tick(self) -> None:
        from config_loader import load_config
        from player_access import access_protection_active
        from player_sources import get_player_cfg

        cfg = load_config()
        pl = get_player_cfg(cfg.raw)
        base = str(pl.get("public_https_base") or "").strip().rstrip("/")
        allowed_ids = expand_live_relay_ids(pl, cfg)
        allowed_cfg = set(allowed_ids)
        from fmnet_config import fmnet_player_relays

        channels: dict[str, Any] = {
            str(c.id): c
            for c in (cfg.channels or [])
            if getattr(c, "enabled", True) and str(c.id) in allowed_cfg
        }
        for r in fmnet_player_relays(cfg.raw or {}, allowed_cfg):
            channels[str(r.id)] = r
        if not (
            pl.get("live_public_enabled")
            and pl.get("live_secret")
            and base.startswith("https://")
            and allowed_ids
        ):
            if self._workers or self._want_spec:
                _log("Live deaktiviert – Encoder beendet")
                self.stop_all()
            self._want_spec = False
            self.last_status = {"ok": False, "error": "disabled"}
            # Dateien nur anpassen, wenn Live gerade aus ist (Sperre in live-auth.php)
            sig = "off:" + str(pl.get("live_public_enabled"))
            if sig != self._files_sig:
                write_live_site_files(pl, protected=access_protection_active(pl), raw=cfg.raw)
                self._files_sig = sig
            self._stop.wait(3.0)
            return

        sig = json.dumps(
            [pl.get("live_secret"), sorted(allowed_cfg), pl.get("live_segment_s"), pl.get("live_max_streams"),
             pl.get("live_spectrum_enabled", False), access_protection_active(pl)]
        )
        if sig != self._files_sig:
            write_live_site_files(pl, protected=access_protection_active(pl), raw=cfg.raw)
            self._files_sig = sig

        try:
            hub = self._hub_status()
        except Exception as exc:  # noqa: BLE001
            self.last_status = {"ok": False, "error": f"hub: {exc}"}
            raise
        chans = hub.get("channels") or {}
        payload: dict[str, Any] = {}
        # Immer alle freigegebenen Kanäle melden (auch wenn Hub kurz leer ist),
        # sonst verschwinden die Stationszeilen im Player nach Reload.
        # Reihenfolge = Config (Drag&Drop); ord für den Live-Player.
        from fmnet_config import parse_channels as fmnet_parse_channels

        live_fm = {ch.id: ch for ch in fmnet_parse_channels(cfg.raw or {})}
        for ord_i, rid in enumerate(allowed_ids):
            r = channels.get(rid)
            if r is None:
                continue
            c = chans.get(rid) or {}
            payload[rid] = {
                "name": str(c.get("name") or getattr(r, "name", None) or rid),
                "freq": float(c.get("frequency_hz") or getattr(r, "frequency_hz", 0) or 0),
                "open": bool(c.get("open")),
                "level": float(c.get("level") or 0.0),
                "thr": float(c.get("threshold") or 0.0),
                "rec": bool(c.get("recording")),
                "idle": float(c.get("idle_level") or 0.0),
                "kind": str(getattr(r, "kind", "") or ""),
                "parent": str(getattr(r, "parent_id", "") or ""),
                "ord": int(ord_i),
                "fm_live": bool(getattr(live_fm.get(rid), "live", False)),
            }
        body = json.dumps({"relays": payload}, ensure_ascii=False).encode("utf-8")
        try:
            skey = (base, str(pl["live_secret"]))
            if self._status_key != skey:
                if self._status_session is not None:
                    self._status_session.close()
                self._status_session = _Session(*skey)
                self._status_key = skey
            resp = self._status_session.post("status", "", "", body, timeout=6.0)
        except _HttpError as exc:
            self.last_status = {"ok": False, "error": f"HTTP {exc.code}"}
            raise RuntimeError(f"Status-Push HTTP {exc.code} (live-ingest.php/live-auth.php schon hochgeladen?)")
        except (urllib.error.URLError, socket.timeout, OSError, http.client.HTTPException) as exc:
            self.last_status = {"ok": False, "error": str(exc)}
            raise
        want_raw = list(resp.get("want") or [])
        self._allowed = set(payload.keys())
        # HF-Spektrum-Push nur wenn Config an (Live-Anzeige entfernt; Standard aus)
        spec_ok = bool(pl.get("live_spectrum_enabled", False))
        want_listen = [w for w in want_raw if w in payload]
        self._want_spec = spec_ok
        self.last_status = {
            "ok": bool(resp.get("ok")),
            "t": time.time(),
            "want": want_raw,
            "spec": self._want_spec,
        }

        # Alle freigegebenen Kanäle dauerhaft encodieren (schneller Start)
        want = [
            rid
            for rid in payload.keys()
            if live_fm.get(rid) is None or bool(live_fm[rid].live)
        ]
        max_streams = max(1, int(pl.get("live_max_streams") or 3))
        if len(want) > max_streams:
            # Zuerst aktive Zuhörer behalten, Rest auffüllen
            prefer = [w for w in want_listen if w in payload]
            rest = [w for w in want if w not in prefer]
            want = (prefer + rest)[:max_streams]
        noise_want = set(resp.get("noise") or [])
        self._want_listen = set(want_listen)
        kbps = int(pl.get("live_bitrate_kbps") or 32)
        kbps = min(_VALID_KBPS, key=lambda v: abs(v - kbps))
        seg_s = float(pl.get("live_segment_s") or 1.0)
        for rid in list(self._workers):
            w = self._workers[rid]
            same = (w.kbps, w.seg_s, w.base, w.secret) == (kbps, seg_s, base, pl["live_secret"])
            if rid not in want or not same:
                w.stop()
                del self._workers[rid]
                _log(f"{rid}: Live-Encoder beendet")
        for rid in want:
            force = rid in noise_want
            if rid not in self._workers:
                if rid in live_fm:
                    try:
                        ensure_fm_hub_channel(cfg, rid)
                    except Exception as exc:  # noqa: BLE001
                        _warn(f"{rid}: Hub-Anmeldung: {exc}")
                w = _RelayWorker(rid, base, str(pl["live_secret"]), kbps, seg_s, force=force)
                self._workers[rid] = w
                w.start()
                mode = "mit Rauschen" if force else "Rauschsperre"
                _log(f"{rid}: Live-Encoder gestartet ({kbps} kbit/s, {seg_s:g}-s-Segmente, {mode})")
            else:
                self._workers[rid].set_force(force)
        # HTTPS-Push nur für Kanäle mit Zuhörer – verhindert 5× parallelen Hoster-Stau
        for rid, w in self._workers.items():
            on = rid in self._want_listen
            if w.push_enabled != on:
                w.push_enabled = on
                if on:
                    _log(f"{rid}: Live-Push an (Zuhörer)")
                else:
                    _log(f"{rid}: Live-Push aus")


_PUB: Optional[LivePublisher] = None


def start_publisher() -> None:
    """Als Daemon-Thread im Upload-Dienst starten (idempotent)."""
    global _PUB
    if _PUB is not None:
        return
    _PUB = LivePublisher()
    threading.Thread(target=_PUB.run, name="live-publisher", daemon=True).start()


def nudge_publisher(*, files: bool = False) -> None:
    """Nach Config-Speichern: live-auth/branding sofort + Status-Push anstoßen."""
    start_publisher()
    pub = _PUB
    if pub is None:
        return
    if files:
        pub._files_sig = ""

    def _once() -> None:
        try:
            pub._tick()
        except Exception as exc:  # noqa: BLE001
            _warn(f"Live-Nudge: {exc}")

    threading.Thread(target=_once, name="live-nudge", daemon=True).start()


def publisher_status() -> dict[str, Any]:
    return dict(_PUB.last_status) if _PUB else {"ok": False, "error": "not running"}
