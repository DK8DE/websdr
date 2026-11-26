#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FTP/FTPS-Zugangsdaten (~/websdr/ftp.json).

- Nie Passwörter loggen oder an Templates im Klartext zurückgeben
- Atomar speichern, Dateirechte 600
- Verbindungstest inkl. Schreibprobe
"""

from __future__ import annotations

import json
import os
import ssl
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME  # noqa: E402

DEFAULT_PATH = HOME / "ftp.json"

# Felder, die die Web-UI sehen darf (ohne Passwortwert)
PUBLIC_KEYS = (
    "host",
    "port",
    "user",
    "remote_dir",
    "secure",
    "verify_tls",
    "passive",
)


def cred_path() -> Path:
    return Path(os.environ.get("WEBSDR_FTP") or os.environ.get("AUFZEICHNEN_FTP") or str(DEFAULT_PATH))


def default_cred() -> dict[str, Any]:
    return {
        "host": "",
        "port": 21,
        "user": "",
        "password": "",
        "remote_dir": "/public_html/websdr",
        "secure": True,
        "verify_tls": True,
        "passive": True,
    }


def load_cred(path: Optional[Path] = None) -> dict[str, Any]:
    path = path or cred_path()
    base = default_cred()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return base
    if not isinstance(raw, dict):
        return base
    base.update(raw)
    # Typen bereinigen
    base["port"] = int(base.get("port") or 21)
    base["secure"] = bool(base.get("secure", True))
    base["verify_tls"] = bool(base.get("verify_tls", True))
    base["passive"] = bool(base.get("passive", True))
    base["host"] = str(base.get("host") or "")
    base["user"] = str(base.get("user") or "")
    base["password"] = str(base.get("password") or "")
    base["remote_dir"] = str(base.get("remote_dir") or "/").rstrip("/") or "/"
    return base


def public_view(cred: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Für Templates: alle Felder außer Passwort; has_password-Flag."""
    c = cred if cred is not None else load_cred()
    out = {k: c.get(k) for k in PUBLIC_KEYS}
    out["has_password"] = bool(c.get("password"))
    # Passwort niemals mitgeben
    out.pop("password", None)
    return out


def save_cred(cred: dict[str, Any], path: Optional[Path] = None) -> Path:
    """Atomar speichern, Rechte 600. Enthält Passwort nur lokal auf dem Pi."""
    path = path or cred_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = default_cred()
    data.update(cred)
    data["port"] = int(data.get("port") or 21)
    data["secure"] = bool(data.get("secure", True))
    data["verify_tls"] = bool(data.get("verify_tls", True))
    data["passive"] = bool(data.get("passive", True))
    data["remote_dir"] = str(data.get("remote_dir") or "/").rstrip("/") or "/"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def merge_from_form(form: dict[str, Any], existing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """
    Formularfelder übernehmen.

    Leeres Passwort-Feld = bisheriges Passwort behalten.
    secure=False ist erlaubt, aber Web zeigt Warnung (kein stiller Wechsel).
    """
    cur = load_cred() if existing is None else dict(existing)
    out = default_cred()
    out.update(cur)

    out["host"] = str(form.get("host") or "").strip()
    out["user"] = str(form.get("user") or "").strip()
    out["remote_dir"] = str(form.get("remote_dir") or "/").strip().rstrip("/") or "/"
    try:
        out["port"] = int(form.get("port") or 21)
    except (TypeError, ValueError):
        out["port"] = 21

    # Checkboxen: nur gesetzt, wenn angehakt
    out["secure"] = str(form.get("secure", "")).lower() in ("1", "true", "on", "yes")
    out["verify_tls"] = str(form.get("verify_tls", "")).lower() in ("1", "true", "on", "yes")
    out["passive"] = str(form.get("passive", "")).lower() in ("1", "true", "on", "yes")

    new_pw = form.get("password")
    if new_pw is None:
        pass
    elif str(new_pw) != "":
        out["password"] = str(new_pw)
    # sonst: Passwort unverändert lassen

    if out["secure"] and out["port"] == 21:
        # Hinweis: FTPS oft Port 21 mit AUTH TLS; explizites 990 möglich
        pass
    return out


def connect_ftp(cred: dict[str, Any]):
    """
    FTP/FTPS-Verbindung aufbauen und zurückgeben (ftplib.FTP / FTP_TLS).

    - secure=True → immer FTP_TLS, kein Fallback auf Klartext
    - verify_tls steuert Zertifikatsprüfung
    """
    import ftplib

    host = cred.get("host") or ""
    if not host:
        raise ValueError("Kein FTP-Host gesetzt")
    port = int(cred.get("port") or 21)
    user = cred.get("user") or ""
    password = cred.get("password") or ""
    timeout = float(cred.get("timeout", 30))

    if cred.get("secure", True):
        ctx = ssl.create_default_context()
        if not cred.get("verify_tls", True):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        ftp = ftplib.FTP_TLS(context=ctx, timeout=timeout)
        ftp.connect(host, port)
        ftp.login(user, password)
        # Datenkanal ebenfalls schützen – Pflicht bei FTPS
        ftp.prot_p()
    else:
        ftp = ftplib.FTP(timeout=timeout)
        ftp.connect(host, port)
        ftp.login(user, password)

    if cred.get("passive", True):
        ftp.set_pasv(True)
    else:
        ftp.set_pasv(False)
    return ftp


def test_connection(cred: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    """
    Verbindung + Login + Zielordner + Schreib-/Lesetest.

    Rückgabe: (ok, Meldung ohne Passwort).
    """
    import ftplib

    c = cred if cred is not None else load_cred()
    if not c.get("host"):
        return False, "Host fehlt."
    if not c.get("user"):
        return False, "Benutzername fehlt."
    if not c.get("password"):
        return False, "Kein Passwort gespeichert – bitte setzen."

    mode = "FTPS" if c.get("secure", True) else "FTP (unverschlüsselt)"
    verify = "Zertifikat prüfen" if c.get("verify_tls", True) else "Zertifikat nicht prüfen"
    root = str(c.get("remote_dir") or "/").rstrip("/") or "/"

    ftp = None
    try:
        ftp = connect_ftp(c)
        welcome = (ftp.getwelcome() or "").splitlines()[0][:80]
        # Zielordner ansprechen
        try:
            ftp.cwd(root)
        except ftplib.error_perm as exc:
            return False, f"Login ok, aber remote_dir nicht erreichbar ({root}): {exc}"

        # Schreibtest
        name = f".websdr_probe_{int(time.time())}.txt"
        payload = b"websdr ftp probe\n"
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(payload)
            tmp_path = Path(tmp.name)
        try:
            with tmp_path.open("rb") as fh:
                ftp.storbinary(f"STOR {name}", fh)
            size = ftp.size(name)
            if size is not None and size != len(payload):
                try:
                    ftp.delete(name)
                except ftplib.error_perm:
                    pass
                return False, f"Schreibtest: Größe stimmt nicht ({size}≠{len(payload)})"
            try:
                ftp.delete(name)
            except ftplib.error_perm:
                return False, "Schreibtest ok, aber Testdatei konnte nicht gelöscht werden."
        finally:
            tmp_path.unlink(missing_ok=True)

        return (
            True,
            f"{mode} ok ({verify}) · {c.get('user')}@{c.get('host')}:{c.get('port')} "
            f"· {root} · {welcome}",
        )
    except ssl.SSLCertVerificationError as exc:
        return (
            False,
            f"Zertifikatsprüfung fehlgeschlagen: {exc}. "
            "Entweder gültiges Zertifikat nutzen oder „Zertifikat prüfen“ abschalten "
            "(unsicher, nur bewusst).",
        )
    except ssl.SSLError as exc:
        return False, f"TLS-Fehler: {exc}"
    except ftplib.all_errors as exc:
        return False, f"FTP-Fehler: {exc}"
    except OSError as exc:
        return False, f"Netzwerkfehler: {exc}"
    except ValueError as exc:
        return False, str(exc)
    finally:
        if ftp is not None:
            try:
                ftp.quit()
            except Exception:
                try:
                    ftp.close()
                except Exception:
                    pass
