#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Online-Player-Auth: Users (Hash PHP-kompatibel), Auth-Config und Deny-.htaccess."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME

PBKDF2_ITERATIONS = 200_000
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{2,64}$")
RELAY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

DENY_HTACCESS = (
    "# WebSDR – direkter HTTP-Zugriff gesperrt (Auslieferung über media.php)\n"
    "<IfModule mod_authz_core.c>\n"
    "  Require all denied\n"
    "</IfModule>\n"
    "<IfModule !mod_authz_core.c>\n"
    "  Order deny,allow\n"
    "  Deny from all\n"
    "</IfModule>\n"
)

AUTH_FILES_BEGIN = "# BEGIN WEBSDR_AUTH_FILES"
AUTH_FILES_END = "# END WEBSDR_AUTH_FILES"


def site_dir() -> Path:
    return HOME / "site"


def hash_player_password(password: str) -> str:
    """pbkdf2-sha256$iter$salt_hex$dk_hex – von PHP hash_pbkdf2 verifizierbar."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2-sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_player_password(password: str, stored: str) -> bool:
    stored = (stored or "").strip()
    parts = stored.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2-sha256":
        return False
    try:
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        want = parts[3]
    except (ValueError, TypeError):
        return False
    if iterations < 10_000 or not want:
        return False
    got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()
    return hmac.compare_digest(got, want)


def new_auth_rev() -> str:
    """Neue Session-Revision – macht Tokens ungültig."""
    return secrets.token_hex(16)


def new_user_id() -> str:
    return "u_" + secrets.token_hex(8)


def _norm_relay_ids(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw = [x for x in re.split(r"[,\s]+", raw) if x]
    out: list[str] = []
    seen: set[str] = set()
    for x in raw or []:
        s = str(x).strip()
        if not RELAY_ID_RE.fullmatch(s):
            continue
        # nur Ausgaben in der ACL speichern (-in folgt in PHP)
        if s.endswith("-in"):
            s = s[: -3] or s
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def normalize_user(entry: Any, *, keep_empty_hash: bool = False) -> Optional[dict[str, Any]]:
    if not isinstance(entry, dict):
        return None
    username = str(entry.get("username") or "").strip()
    if not USERNAME_RE.fullmatch(username):
        return None
    pw = str(entry.get("password_hash") or "").strip()
    if not pw and not keep_empty_hash:
        return None
    uid = str(entry.get("id") or "").strip()
    if not re.fullmatch(r"u_[A-Fa-f0-9]{8,32}", uid):
        uid = new_user_id()
    rev = re.sub(r"[^A-Fa-f0-9]", "", str(entry.get("auth_rev") or ""))[:64]
    if not rev:
        rev = new_auth_rev()
    return {
        "id": uid,
        "username": username,
        "password_hash": pw,
        "enabled": bool(entry.get("enabled", True)),
        "relay_ids": _norm_relay_ids(entry.get("relay_ids")),
        "auth_rev": rev,
    }


def normalize_users(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for entry in raw:
        u = normalize_user(entry)
        if u is None:
            continue
        key = u["username"].lower()
        if key in seen_names:
            continue
        seen_names.add(key)
        out.append(u)
    return out


def enabled_users_with_hash(player: dict[str, Any]) -> list[dict[str, Any]]:
    users = normalize_users(player.get("users"))
    return [u for u in users if u.get("enabled") and str(u.get("password_hash") or "").strip()]


def access_password_set(player: dict[str, Any]) -> bool:
    """True wenn Schutz konfigurierbar ist (Users oder Legacy-Hash)."""
    if enabled_users_with_hash(player):
        return True
    return bool(str(player.get("access_password_hash") or "").strip())


def access_protection_active(player: dict[str, Any]) -> bool:
    return bool(player.get("access_password_enabled")) and access_password_set(player)


def migrate_legacy_password_user(
    player: dict[str, Any], all_relay_ids: list[str] | None = None
) -> bool:
    """
    Legacy access_password_hash → User admin (einmalig).
    Rückgabe True wenn player geändert wurde.
    """
    users = normalize_users(player.get("users"))
    legacy = str(player.get("access_password_hash") or "").strip()
    if users or not legacy:
        player["users"] = users
        return False
    relays = _norm_relay_ids(all_relay_ids or [])
    player["users"] = [
        {
            "id": new_user_id(),
            "username": "admin",
            "password_hash": legacy,
            "enabled": True,
            "relay_ids": relays,
            "auth_rev": str(player.get("access_auth_rev") or "") or new_auth_rev(),
        }
    ]
    return True


def prune_users_relays(player: dict[str, Any], removed_ids: list[str] | set[str]) -> bool:
    """Entfernt Relais-IDs (inkl. -in → Parent) aus allen Users. True wenn geändert."""
    drop: set[str] = set()
    for rid in removed_ids or []:
        s = str(rid).strip()
        if not s:
            continue
        drop.add(s)
        if s.endswith("-in"):
            drop.add(s[:-3])
        else:
            drop.add(s)
    if not drop:
        return False
    users = normalize_users(player.get("users"))
    changed = False
    for u in users:
        before = list(u.get("relay_ids") or [])
        after = [r for r in before if r not in drop]
        if after != before:
            u["relay_ids"] = after
            u["auth_rev"] = new_auth_rev()
            changed = True
    if changed:
        player["users"] = users
    return changed


def prune_player_relay_lists(player: dict[str, Any], removed_ids: list[str] | set[str]) -> bool:
    """live_public_relays / live_embed_relays von gelöschten IDs bereinigen."""
    drop = {str(x).strip() for x in (removed_ids or []) if str(x).strip()}
    if not drop:
        return False
    changed = False
    for key in ("live_public_relays", "live_embed_relays"):
        cur = player.get(key)
        if cur is None:
            continue
        if not isinstance(cur, list):
            continue
        after = [x for x in cur if str(x) not in drop]
        if after != list(cur):
            player[key] = after
            changed = True
    return changed


def users_public_for_php(player: dict[str, Any]) -> list[dict[str, Any]]:
    """Users für player-auth.php (ohne unnötige Felder)."""
    out = []
    for u in normalize_users(player.get("users")):
        out.append(
            {
                "id": u["id"],
                "username": u["username"],
                "password_hash": u["password_hash"],
                "enabled": bool(u["enabled"]),
                "relay_ids": list(u["relay_ids"]),
                "auth_rev": u["auth_rev"],
            }
        )
    return out


def make_player_token(
    player: dict[str, Any], *, user: Optional[dict[str, Any]] = None, ttl_s: int = 12 * 3600
) -> str:
    """
    HMAC-Token wie site/player-token.php.
    Mit user: exp.userId.sig ; Legacy: exp.sig (erster enabled User / Legacy-Hash).
    """
    import time

    users = enabled_users_with_hash(player)
    if user is None and users:
        user = users[0]
    if user is not None:
        pw = str(user.get("password_hash") or "")
        urev = str(user.get("auth_rev") or "")
        uid = str(user.get("id") or "")
        if not pw or not uid:
            return ""
        glob = str(player.get("access_auth_rev") or "")
        exp = str(int(time.time()) + max(300, int(ttl_s)))
        key = f"{pw}|{urev}|{glob}".encode("utf-8")
        msg = f"{exp}|{uid}".encode("utf-8")
        sig = hmac.new(key, msg, hashlib.sha256).hexdigest()
        return f"{exp}.{uid}.{sig}"

    pw = str(player.get("access_password_hash") or "")
    if not pw:
        return ""
    rev = str(player.get("access_auth_rev") or "")
    exp = str(int(time.time()) + max(300, int(ttl_s)))
    key = f"{pw}|{rev}".encode("utf-8")
    sig = hmac.new(key, exp.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def write_player_auth_php(
    site: Optional[Path] = None,
    *,
    enabled: bool | None = None,
    password_hash: str = "",
    auth_rev: str = "",
    login_max: int = 5,
    login_window: int = 900,
    player: Optional[dict[str, Any]] = None,
) -> Path:
    """site/player-auth.php (Defines + Users-JSON; HTTP per .htaccess gesperrt)."""
    site = site or site_dir()
    site.mkdir(parents=True, exist_ok=True)
    pl = dict(player or {})
    if password_hash and not pl.get("access_password_hash"):
        pl["access_password_hash"] = password_hash
    if auth_rev and not pl.get("access_auth_rev"):
        pl["access_auth_rev"] = auth_rev
    if enabled is None:
        active = access_protection_active(pl)
    else:
        active = bool(enabled) and access_password_set(pl)

    users = users_public_for_php(pl)
    # Legacy-Hash: erster User oder altes Feld
    legacy_hash = ""
    if users:
        legacy_hash = str(users[0].get("password_hash") or "")
    else:
        legacy_hash = str(pl.get("access_password_hash") or password_hash or "")

    h = str(legacy_hash or "").replace("\\", "\\\\").replace("'", "\\'")
    rev = re.sub(r"[^A-Fa-f0-9]", "", str(pl.get("access_auth_rev") or auth_rev or ""))[:64]
    try:
        mx = max(1, min(50, int(login_max if login_max is not None else pl.get("access_login_max_attempts") or 5)))
    except (TypeError, ValueError):
        mx = 5
    try:
        win = max(
            60,
            min(
                86400,
                int(login_window if login_window is not None else pl.get("access_login_window_s") or 900),
            ),
        )
    except (TypeError, ValueError):
        win = 900

    users_json = json.dumps(users, ensure_ascii=False, separators=(",", ":"))
    # In einfache Quotes: Escapes für \ und '
    users_php = users_json.replace("\\", "\\\\").replace("'", "\\'")

    path = site / "player-auth.php"
    path.write_text(
        "<?php\n"
        "// Auto-generiert – nicht öffentlich abrufen (HTTP gesperrt)\n"
        "declare(strict_types=1);\n"
        f"define('WEBSDR_PLAYER_AUTH_ENABLED', {'true' if active else 'false'});\n"
        f"define('WEBSDR_PLAYER_PASSWORD_HASH', '{h}');\n"
        f"define('WEBSDR_PLAYER_AUTH_REV', '{rev}');\n"
        f"define('WEBSDR_PLAYER_LOGIN_MAX', {mx});\n"
        f"define('WEBSDR_PLAYER_LOGIN_WINDOW', {win});\n"
        f"define('WEBSDR_PLAYER_USERS_JSON', '{users_php}');\n",
        encoding="utf-8",
    )
    return path


def write_deny_htaccess(directory: Path, *, enabled: bool) -> None:
    """rec/ bzw. data/ .htaccess anlegen oder entfernen."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ".htaccess"
    if enabled:
        path.write_text(DENY_HTACCESS, encoding="utf-8")
    elif path.is_file():
        try:
            path.unlink()
        except OSError:
            pass


def _auth_files_block() -> str:
    return (
        f"{AUTH_FILES_BEGIN}\n"
        "<FilesMatch \"^(player-auth|restore-config|live-auth|embed-policy)\\.php$|^\\.login-rate\\.json$\">\n"
        "  <IfModule mod_authz_core.c>\n"
        "    Require all denied\n"
        "  </IfModule>\n"
        "  <IfModule !mod_authz_core.c>\n"
        "    Order deny,allow\n"
        "    Deny from all\n"
        "  </IfModule>\n"
        "</FilesMatch>\n"
        f"{AUTH_FILES_END}\n"
    )


def update_htaccess_auth_files(*, enabled: bool) -> Path:
    """HTTP-Zugriff auf player-auth.php / restore-config.php in site/.htaccess sperren."""
    path = site_dir() / ".htaccess"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    pattern = re.compile(
        re.escape(AUTH_FILES_BEGIN) + r".*?" + re.escape(AUTH_FILES_END) + r"\n?",
        re.DOTALL,
    )
    base = pattern.sub("", existing).rstrip() + "\n"
    text = base.rstrip() + "\n\n" + _auth_files_block()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path


def _ensure_auth_php_scripts(site: Path) -> None:
    """login.php / media.php aus dem Paket nach site/ kopieren (falls neuer)."""
    import shutil

    pkg = Path(__file__).resolve().parent.parent / "site"
    for name in (
        "login.php",
        "media.php",
        "security-headers.php",
        "player-token.php",
        "embed-access.php",
        "search.php",
    ):
        src = pkg / name
        dest = site / name
        if not src.is_file():
            continue
        try:
            same = dest.is_file() and src.resolve() == dest.resolve()
        except OSError:
            same = False
        if same:
            continue
        try:
            shutil.copy2(src, dest)
        except OSError:
            pass


def apply_access_protection_to_site(player: dict[str, Any]) -> bool:
    """
    player-auth.php + Deny-.htaccess unter rec/ und data/ + login/media.php.
    Rückgabe: True wenn Schutz aktiv.
    """
    pl = dict(player or {})
    migrate_legacy_password_user(pl)
    active = access_protection_active(pl)
    try:
        login_max = int(pl.get("access_login_max_attempts") or 5)
    except (TypeError, ValueError):
        login_max = 5
    try:
        login_window = int(pl.get("access_login_window_s") or 900)
    except (TypeError, ValueError):
        login_window = 900
    write_player_auth_php(
        player=pl,
        enabled=active,
        login_max=login_max,
        login_window=login_window,
    )
    site = site_dir()
    _ensure_auth_php_scripts(site)
    write_deny_htaccess(site / "rec", enabled=active)
    write_deny_htaccess(site / "data", enabled=active)
    # Inbox für Login-Events (HTTP deny)
    try:
        inbox = site / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        write_deny_htaccess(inbox, enabled=True)
    except OSError:
        pass
    try:
        update_htaccess_auth_files(enabled=True)
    except OSError:
        pass
    return active
