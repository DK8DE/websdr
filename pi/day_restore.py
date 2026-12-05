#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Öffentliche Tages-Wiederherstellung: Inbox vom FTP, Auslieferung aus Archiv.

Live-Upload hat Vorrang – Restore nur nach Pending-Deliveries aufrufen.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import db
from player_sources import fs_roots, preferred_fs_root
from runtime_home import HOME
from storage_targets import get_storage
from ttl_cache import TtlCache

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RELAY_RE = re.compile(r"^[a-z0-9_][a-z0-9_-]{0,31}$")
INBOX_REMOTE = "inbox"
QUOTA_REMOTE = "inbox/quota.json"
RESTORES_NAME = "restores.json"
ARCHIVE_DAYS_NAME = "archive_days.json"
MAX_INBOX_FILES = 20
MAX_INBOX_BYTES = 8_000
RESTORE_TTL_H = 24
MAX_PER_IP = 7
MAX_GLOBAL_PENDING = 3

LOCAL_RESTORES = HOME / "day_restores.json"


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_dt() -> datetime:
    return datetime.now(timezone.utc)


def day_restore_enabled(raw: dict[str, Any]) -> bool:
    pl = raw.get("player") if isinstance(raw.get("player"), dict) else {}
    return bool(pl.get("day_restore_enabled"))


def ensure_restore_token(raw: dict[str, Any]) -> str:
    """Token in player.day_restore_token; erzeugen falls leer."""
    pl = raw.setdefault("player", {})
    tok = str(pl.get("day_restore_token") or "").strip()
    if len(tok) < 16:
        tok = secrets.token_urlsafe(24)
        pl["day_restore_token"] = tok
    return tok


def _load_local() -> dict[str, Any]:
    try:
        st = json.loads(LOCAL_RESTORES.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        st = {}
    st.setdefault("active", [])  # [{relay, day, expires_at, ip_hash}]
    st.setdefault("pending", [])
    return st


def _save_local(st: dict[str, Any]) -> None:
    LOCAL_RESTORES.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL_RESTORES.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(LOCAL_RESTORES)


def _archive_days_from_roots(raw: dict[str, Any]) -> dict[str, list[str]]:
    """relay -> [days] die auf USB/NAS unter rec/ mit MP3 existieren."""
    days: dict[str, set[str]] = {}
    roots = list(fs_roots(raw))
    # Archiv-Katalog (DB): kein Ordner-Scan, solange alle Datenträger eingelesen sind
    if roots and all(db.archive_scanned(n) for n, _r in roots):
        for n, _r in roots:
            for relay, ds in db.archive_days(n).items():
                if RELAY_RE.match(relay):
                    days.setdefault(relay, set()).update(ds)
        return {k: sorted(v) for k, v in days.items()}
    for _name, root in roots:
        rec = root / "rec"
        if not rec.is_dir():
            continue
        for relay_dir in rec.iterdir():
            if not relay_dir.is_dir() or not RELAY_RE.match(relay_dir.name):
                continue
            for day_dir in relay_dir.iterdir():
                if (
                    day_dir.is_dir()
                    and DAY_RE.match(day_dir.name)
                    and any(day_dir.glob("*.mp3"))
                ):
                    days.setdefault(relay_dir.name, set()).add(day_dir.name)
    return {k: sorted(v) for k, v in days.items()}


_ARCHIVE_DAYS_CACHE = TtlCache(90.0, stale=1800.0)


def build_archive_days_payload(
    raw: dict[str, Any], remote_days: int, *, cached: bool = False
) -> dict[str, Any]:
    """
    Tage auf USB/NAS für rote Kalender-Tage.

    Alle Archiv-Tage melden; der Player zieht online verfügbare Tage ab
    (localDays). So werden auch Lücken im remote_days-Fenster rot
    (z. B. Tag noch auf Platte, aber nicht mehr/noch nicht auf FTP).

    cached=True (Web-Player-Polling): Ordner-Scan auf USB/NAS höchstens alle 90 s.
    """
    if cached:
        key = json.dumps([str(r) for _n, r in fs_roots(raw)])
        all_days = _ARCHIVE_DAYS_CACHE.get(key, lambda: _archive_days_from_roots(raw))
    else:
        all_days = _archive_days_from_roots(raw)
    cutoff = (_utc_dt() - timedelta(days=max(0, int(remote_days)))).strftime("%Y-%m-%d")
    # Nur Tage mit mindestens einer MP3 zählen (leere Ordner ignorieren)
    archived: dict[str, list[str]] = {}
    for relay, ds in all_days.items():
        if ds:
            archived[relay] = list(ds)
    return {
        "updated_at": _utc(),
        "remote_days": int(remote_days),
        "cutoff": cutoff,
        "days": archived,
    }


def active_restores_payload(st: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    st = st or _load_local()
    now = _utc()
    active = [
        {"relay": e["relay"], "day": e["day"], "expires_at": e["expires_at"]}
        for e in st.get("active") or []
        if isinstance(e, dict) and str(e.get("expires_at") or "") > now
    ]
    return {"updated_at": now, "restores": active}


def _find_day_on_archive(raw: dict[str, Any], relay: str, day: str) -> Optional[Path]:
    pref = preferred_fs_root(raw)
    candidates: list[Path] = []
    if pref:
        candidates.append(pref[1] / "rec" / relay / day)
    for name, root in fs_roots(raw):
        p = root / "rec" / relay / day
        if p not in candidates:
            candidates.append(p)
    for p in candidates:
        if p.is_dir() and any(p.glob("*.mp3")):
            return p
    return None


def _parse_inbox_job(data: Any) -> Optional[dict[str, Any]]:
    if not isinstance(data, dict):
        return None
    relay = str(data.get("relay") or "").strip().lower()
    day = str(data.get("day") or "").strip()
    if not RELAY_RE.match(relay) or not DAY_RE.match(day):
        return None
    return {
        "relay": relay,
        "day": day,
        "ip_hash": str(data.get("ip_hash") or "")[:64],
        "created_at": str(data.get("created_at") or ""),
        "token_ok": bool(data.get("token_ok", True)),
    }


def fetch_inbox_jobs(rem) -> list[dict[str, Any]]:
    """Inbox vom FTP lesen und Remote-Dateien löschen. rem = Remote-Kontext."""
    jobs: list[dict[str, Any]] = []
    try:
        names = []
        for name, facts in rem.ftp.mlsd(rem.path(INBOX_REMOTE), facts=["type"]):
            if facts.get("type") == "file" and name.endswith(".json") and name != "quota.json":
                names.append(name)
    except Exception:
        try:
            names = [n for n in rem.ftp.nlst(rem.path(INBOX_REMOTE)) if n.endswith(".json")]
            names = [Path(n).name for n in names if Path(n).name != "quota.json"]
        except Exception:
            return []
    names = sorted(names)[:MAX_INBOX_FILES]
    for name in names:
        rel = f"{INBOX_REMOTE}/{name}"
        try:
            bio = __import__("io").BytesIO()
            rem.ftp.retrbinary(f"RETR {rem.path(rel)}", bio.write)
            raw = bio.getvalue()
            if len(raw) > MAX_INBOX_BYTES:
                rem.delete(rel)
                continue
            data = json.loads(raw.decode("utf-8"))
            job = _parse_inbox_job(data)
            rem.delete(rel)
            if job:
                jobs.append(job)
        except Exception:
            try:
                rem.delete(rel)
            except Exception:
                pass
    return jobs


def enqueue_jobs(jobs: list[dict[str, Any]]) -> int:
    st = _load_local()
    pending = list(st.get("pending") or [])
    have = {(str(p.get("relay")), str(p.get("day"))) for p in pending if isinstance(p, dict)}
    n = 0
    for job in jobs:
        key = (job["relay"], job["day"])
        if key in have:
            continue
        if len(pending) >= MAX_GLOBAL_PENDING:
            break
        pending.append(job)
        have.add(key)
        n += 1
    st["pending"] = pending
    _save_local(st)
    return n


def _upload_day_dir(rem, local_day: Path, relay: str, day: str) -> int:
    remote_dir = f"rec/{relay}/{day}"
    rem.ensure_dir(remote_dir)
    n = 0
    for f in sorted(local_day.iterdir()):
        if not f.is_file() or f.name.endswith(".tmp"):
            continue
        rem.put(f, f"{remote_dir}/{f.name}", atomic=True)
        n += 1
    return n


def process_one_restore(raw: dict[str, Any], rem, log=print) -> bool:
    """Einen Pending-Job ausführen. False wenn nichts / Archiv fehlt."""
    if not day_restore_enabled(raw):
        return False
    st = _load_local()
    pending = list(st.get("pending") or [])
    if not pending:
        return False
    job = pending.pop(0)
    st["pending"] = pending
    _save_local(st)

    relay, day = job["relay"], job["day"]
    local = _find_day_on_archive(raw, relay, day)
    if local is None:
        log(f"Restore {relay}/{day}: nicht im Archiv – übersprungen")
        return True  # Job verbraucht

    try:
        n = _upload_day_dir(rem, local, relay, day)
        exp = (_utc_dt() + timedelta(hours=RESTORE_TTL_H)).strftime("%Y-%m-%dT%H:%M:%SZ")
        active = [e for e in (st.get("active") or []) if isinstance(e, dict)]
        active = [e for e in active if not (e.get("relay") == relay and e.get("day") == day)]
        active.append(
            {
                "relay": relay,
                "day": day,
                "expires_at": exp,
                "ip_hash": job.get("ip_hash") or "",
            }
        )
        st["active"] = active
        _save_local(st)
        log(f"Restore {relay}/{day}: {n} Dateien online bis {exp}")
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"Restore {relay}/{day} fehlgeschlagen: {exc}")
        # Job zurückstellen ans Ende wenn transient
        pending = list(st.get("pending") or [])
        pending.append(job)
        st["pending"] = pending[:MAX_GLOBAL_PENDING]
        _save_local(st)
        return False


def clear_restores_in_window(remote_days: int, log=print) -> int:
    """Tage im normalen remote_days-Fenster: kein Restore-Status mehr (wieder blau)."""
    st = _load_local()
    cutoff = (_utc_dt() - timedelta(days=max(0, int(remote_days)))).strftime("%Y-%m-%d")
    kept: list[dict[str, Any]] = []
    removed = 0
    for e in st.get("active") or []:
        if not isinstance(e, dict):
            continue
        day = str(e.get("day") or "")
        if day >= cutoff:
            removed += 1
            log(f"Restore-Status entfernt (wieder im Fenster): {e.get('relay')}/{day}")
            continue
        kept.append(e)
    if removed:
        st["active"] = kept
        _save_local(st)
    return removed


def expire_restores(raw: dict[str, Any], rem, remote_days: int, log=print) -> int:
    """Abgelaufene Restores von FTP entfernen (außerhalb remote_days)."""
    # Zuerst: alles im normalen Fenster ist kein Restore mehr
    removed = clear_restores_in_window(remote_days, log=log)
    st = _load_local()
    now = _utc()
    cutoff = (_utc_dt() - timedelta(days=max(0, int(remote_days)))).strftime("%Y-%m-%d")
    kept: list[dict[str, Any]] = []
    for e in st.get("active") or []:
        if not isinstance(e, dict):
            continue
        exp = str(e.get("expires_at") or "")
        day = str(e.get("day") or "")
        relay = str(e.get("relay") or "")
        if exp > now:
            kept.append(e)
            continue
        # abgelaufen und außerhalb Fenster → von FTP löschen
        try:
            rem.remove_tree(f"rec/{relay}/{day}")
            log(f"Restore abgelaufen entfernt: rec/{relay}/{day}")
            removed += 1
        except Exception as exc:  # noqa: BLE001
            log(f"Restore-Cleanup {relay}/{day}: {exc}")
            kept.append(e)  # später erneut
    st["active"] = kept
    _save_local(st)
    return removed


def write_restore_meta_local(index_dir: Path, raw: dict[str, Any], remote_days: int) -> dict[str, Any]:
    """archive_days.json + restores.json lokal in den Index schreiben (auch ohne FTP)."""
    arch = build_archive_days_payload(raw, remote_days)
    restores = active_restores_payload()
    index_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in ((ARCHIVE_DAYS_NAME, arch), (RESTORES_NAME, restores)):
        dest = index_dir / name
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(dest)
    return arch


def publish_restore_meta(rem, raw: dict[str, Any], index_dir: Path, remote_days: int) -> dict[str, Any]:
    """archive_days.json + restores.json lokal + auf FTP legen."""
    arch = write_restore_meta_local(index_dir, raw, remote_days)
    restores = active_restores_payload()
    for name, payload in ((ARCHIVE_DAYS_NAME, arch), (RESTORES_NAME, restores)):
        tmp = HOME / f".{name}.tmp"
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            rem.ensure_dir("data")
            rem.put(tmp, f"data/{name}", atomic=True)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    return arch


def write_restore_php(
    site: Path,
    token: str,
    *,
    enabled: bool,
    origin: str = "",
) -> None:
    """site/restore.php + inbox/.htaccess schreiben."""
    site.mkdir(parents=True, exist_ok=True)
    inbox = site / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / ".htaccess").write_text(
        "Require all denied\n<IfModule mod_authz_core.c>\nRequire all denied\n</IfModule>\n"
        "Deny from all\n",
        encoding="utf-8",
    )
    conf = site / "restore-config.php"
    conf.write_text(
        "<?php\n"
        "// Auto-generiert – nicht öffentlich verlinken\n"
        f"define('WEBSDR_RESTORE_ENABLED', " + ("true" if enabled else "false") + ");\n"
        f"define('WEBSDR_RESTORE_TOKEN', {json.dumps(token)});\n"
        f"define('WEBSDR_RESTORE_MAX_PER_IP', {MAX_PER_IP});\n"
        "define('WEBSDR_RESTORE_INBOX', __DIR__ . '/inbox');\n"
        "define('WEBSDR_RESTORE_QUOTA', __DIR__ . '/inbox/quota.json');\n"
        f"define('WEBSDR_RESTORE_ORIGIN', {json.dumps((origin or '').rstrip('/'))});\n",
        encoding="utf-8",
    )
    # restore.php: Repo-Template → site/. Auf dem Pi sind Quelle und Ziel oft dieselbe Datei.
    php_src = Path(__file__).resolve().parent.parent / "site" / "restore.php"
    dest = site / "restore.php"
    same = False
    try:
        same = php_src.is_file() and dest.is_file() and php_src.resolve() == dest.resolve()
    except OSError:
        same = False
    if php_src.is_file() and not same:
        shutil.copy2(php_src, dest)
    elif not dest.is_file():
        dest.write_text(_RESTORE_PHP_FALLBACK, encoding="utf-8")


_RESTORE_PHP_FALLBACK = r'''<?php
declare(strict_types=1);
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');

function fail(int $code, string $msg): void {
    http_response_code($code);
    echo json_encode(['ok' => false, 'error' => $msg], JSON_UNESCAPED_UNICODE);
    exit;
}

$config = __DIR__ . '/restore-config.php';
if (!is_file($config)) {
    fail(503, 'not_configured');
}
require $config;
require_once __DIR__ . '/player-token.php';

$authCfg = __DIR__ . '/player-auth.php';
if (is_file($authCfg)) {
    require $authCfg;
}

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    fail(405, 'method');
}
if (!WEBSDR_RESTORE_ENABLED) {
    fail(403, 'disabled');
}
if (
    defined('WEBSDR_PLAYER_AUTH_ENABLED') && WEBSDR_PLAYER_AUTH_ENABLED
    && defined('WEBSDR_PLAYER_PASSWORD_HASH') && WEBSDR_PLAYER_PASSWORD_HASH !== ''
) {
    $auth = (string)($_GET['auth'] ?? $_POST['auth'] ?? '');
    if ($auth === '') {
        $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
        if (stripos($hdr, 'Bearer ') === 0) {
            $auth = trim(substr($hdr, 7));
        }
    }
    if ($auth === '') {
        $rawAuth = file_get_contents('php://input') ?: '';
        $jsonAuth = json_decode($rawAuth, true);
        if (is_array($jsonAuth) && isset($jsonAuth['auth'])) {
            $auth = (string)$jsonAuth['auth'];
        }
    }
    if (!websdr_check_token($auth)) {
        fail(401, 'auth');
    }
}

$raw = file_get_contents('php://input') ?: '';
if (strlen($raw) > 4000) {
    fail(413, 'too_large');
}
$data = json_decode($raw, true);
if (!is_array($data)) {
    $data = $_POST;
}
$relay = strtolower(trim((string)($data['relay'] ?? '')));
$day = trim((string)($data['day'] ?? ''));
if (!preg_match('/^[a-z0-9_][a-z0-9_-]{0,31}$/', $relay) || !preg_match('/^\d{4}-\d{2}-\d{2}$/', $day)) {
    fail(400, 'invalid');
}
$today = gmdate('Y-m-d');
if ($day > $today) {
    fail(400, 'future');
}
$archiveMeta = __DIR__ . '/data/archive_days.json';
if (!is_file($archiveMeta)) {
    fail(503, 'archive_meta');
}
$archRaw = file_get_contents($archiveMeta);
$arch = json_decode($archRaw ?: '{}', true);
$daysByRelay = is_array($arch) ? ($arch['days'] ?? null) : null;
$relayDays = (is_array($daysByRelay) && isset($daysByRelay[$relay]) && is_array($daysByRelay[$relay]))
    ? $daysByRelay[$relay]
    : null;
if ($relayDays === null || !in_array($day, array_map('strval', $relayDays), true)) {
    fail(404, 'not_found');
}

$ip = $_SERVER['REMOTE_ADDR'] ?? '0.0.0.0';
$ipHash = hash_hmac('sha256', $ip, WEBSDR_RESTORE_TOKEN);

$inbox = WEBSDR_RESTORE_INBOX;
$quotaFile = WEBSDR_RESTORE_QUOTA;
if (!is_dir($inbox) && !mkdir($inbox, 0750, true)) {
    fail(500, 'inbox');
}

$quota = [];
if (is_file($quotaFile)) {
    $qraw = file_get_contents($quotaFile);
    $quota = json_decode($qraw ?: '{}', true);
    if (!is_array($quota)) $quota = [];
}
$counts = $quota['ips'] ?? [];
if (!is_array($counts)) $counts = [];
$n = (int)($counts[$ipHash] ?? 0);
if ($n >= WEBSDR_RESTORE_MAX_PER_IP) {
    fail(429, 'limit');
}

// Rate: 1/min
$last = (int)(($quota['last'][$ipHash] ?? 0));
$now = time();
if ($last && ($now - $last) < 60) {
    fail(429, 'rate');
}

$id = bin2hex(random_bytes(8));
$job = [
    'relay' => $relay,
    'day' => $day,
    'ip_hash' => $ipHash,
    'created_at' => gmdate('Y-m-d\TH:i:s\Z'),
    'token_ok' => true,
];
$tmp = $inbox . '/.' . $id . '.tmp';
$file = $inbox . '/restore-' . $id . '.json';
if (file_put_contents($tmp, json_encode($job, JSON_UNESCAPED_UNICODE), LOCK_EX) === false) {
    fail(500, 'write');
}
rename($tmp, $file);

$counts[$ipHash] = $n + 1;
$quota['ips'] = $counts;
$quota['last'][$ipHash] = $now;
$qtmp = $quotaFile . '.tmp';
file_put_contents($qtmp, json_encode($quota, JSON_UNESCAPED_UNICODE | JSON_PRETTY_PRINT), LOCK_EX);
rename($qtmp, $quotaFile);

echo json_encode([
    'ok' => true,
    'message' => 'queued',
    'hint_minutes' => true,
], JSON_UNESCAPED_UNICODE);
'''


def cleanup_fs_retention(root: Path, retention_days: int, log=print, name: Optional[str] = None) -> int:
    """Rollierend: mehr als N Kalendertage unter rec/ → älteste Tage löschen."""
    if retention_days <= 0:
        return 0
    rec = root / "rec"
    if not rec.is_dir():
        return 0
    day_set: set[str] = set()
    if name and db.archive_scanned(name):
        for ds in db.archive_days(name).values():
            day_set.update(ds)
    else:
        for relay_dir in rec.iterdir():
            if not relay_dir.is_dir():
                continue
            for day_dir in relay_dir.iterdir():
                if day_dir.is_dir() and DAY_RE.match(day_dir.name):
                    day_set.add(day_dir.name)
    days = sorted(day_set)
    if len(days) <= retention_days:
        return 0
    to_drop = days[: len(days) - retention_days]
    n = 0
    for day in to_drop:
        for relay_dir in rec.iterdir():
            p = relay_dir / day
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
                n += 1
                if name:
                    try:
                        db.archive_remove_day(name, relay_dir.name, day)
                    except Exception:  # noqa: BLE001
                        pass
        # data bereinigen
        data = root / "data"
        if data.is_dir():
            for relay_dir in data.iterdir():
                if not relay_dir.is_dir():
                    continue
                for p in relay_dir.glob(f"{day}*"):
                    if p.is_file():
                        p.unlink(missing_ok=True)
                    elif p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                day_json = relay_dir / f"{day}.json"
                if day_json.is_file():
                    day_json.unlink(missing_ok=True)
        log(f"Retention: Tag {day} von {root} entfernt")
    return n
