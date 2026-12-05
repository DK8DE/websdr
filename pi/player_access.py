#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Online-Player-Kennwort: Hash (PHP-kompatibel), Auth-Config und Deny-.htaccess."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME

PBKDF2_ITERATIONS = 200_000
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
    import secrets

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


def access_password_set(player: dict[str, Any]) -> bool:
    return bool(str(player.get("access_password_hash") or "").strip())


def access_protection_active(player: dict[str, Any]) -> bool:
    return bool(player.get("access_password_enabled")) and access_password_set(player)


def new_auth_rev() -> str:
    """Neue Session-Revision – macht alle bestehenden Player-Tokens ungültig."""
    import secrets

    return secrets.token_hex(16)


def make_player_token(player: dict[str, Any], *, ttl_s: int = 12 * 3600) -> str:
    """
    HMAC-Token wie site/player-token.php (websdr_make_token).
    Für lokalen /player/: Live vom öffentlichen Webspace trotz Online-Kennwort.
    """
    import time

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
    enabled: bool,
    password_hash: str,
    auth_rev: str = "",
    login_max: int = 5,
    login_window: int = 900,
) -> Path:
    """site/player-auth.php (nur Defines; HTTP später per .htaccess gesperrt)."""
    site = site or site_dir()
    site.mkdir(parents=True, exist_ok=True)
    active = bool(enabled) and bool((password_hash or "").strip())
    path = site / "player-auth.php"
    # Wichtig: einfache Quotes – in "…" würde PHP $… im Hash als Variable lesen
    h = str(password_hash or "").replace("\\", "\\\\").replace("'", "\\'")
    rev = re.sub(r"[^A-Fa-f0-9]", "", str(auth_rev or ""))[:64]
    try:
        mx = max(1, min(50, int(login_max)))
    except (TypeError, ValueError):
        mx = 5
    try:
        win = max(60, min(86400, int(login_window)))
    except (TypeError, ValueError):
        win = 900
    path.write_text(
        "<?php\n"
        "// Auto-generiert – nicht öffentlich abrufen (HTTP gesperrt)\n"
        "declare(strict_types=1);\n"
        f"define('WEBSDR_PLAYER_AUTH_ENABLED', {'true' if active else 'false'});\n"
        f"define('WEBSDR_PLAYER_PASSWORD_HASH', '{h}');\n"
        f"define('WEBSDR_PLAYER_AUTH_REV', '{rev}');\n"
        f"define('WEBSDR_PLAYER_LOGIN_MAX', {mx});\n"
        f"define('WEBSDR_PLAYER_LOGIN_WINDOW', {win});\n",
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
    if enabled:
        text = base.rstrip() + "\n\n" + _auth_files_block()
    else:
        # Auth-Dateien trotzdem schützen (Hash/Token), unabhängig vom Player-Passwort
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
    active = access_protection_active(player)
    try:
        login_max = int(player.get("access_login_max_attempts") or 5)
    except (TypeError, ValueError):
        login_max = 5
    try:
        login_window = int(player.get("access_login_window_s") or 900)
    except (TypeError, ValueError):
        login_window = 900
    write_player_auth_php(
        enabled=active,
        password_hash=str(player.get("access_password_hash") or ""),
        auth_rev=str(player.get("access_auth_rev") or ""),
        login_max=login_max,
        login_window=login_window,
    )
    site = site_dir()
    _ensure_auth_php_scripts(site)
    write_deny_htaccess(site / "rec", enabled=active)
    write_deny_htaccess(site / "data", enabled=active)
    try:
        update_htaccess_auth_files(enabled=True)
    except OSError:
        pass
    return active
