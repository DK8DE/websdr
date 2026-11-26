#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Benutzer-Auth für die lokale Konfig-Webseite (Passwort gehasht)."""

from __future__ import annotations

import json
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from runtime_home import HOME as _HOME  # noqa: E402

DEFAULT_AUTH_PATH = _HOME / "auth.json"
DEFAULT_USER = "Admin"
DEFAULT_PASSWORD = "Admin"


def auth_path() -> Path:
    return DEFAULT_AUTH_PATH


def ensure_auth_file(path: Path | None = None) -> dict:
    """auth.json anlegen falls fehlend (Initial: Admin/Admin, Passwortwechsel nötig)."""
    path = path or auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    data = {
        "username": DEFAULT_USER,
        "password_hash": generate_password_hash(DEFAULT_PASSWORD),
        "must_change_password": True,
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def load_auth(path: Path | None = None) -> dict:
    return ensure_auth_file(path)


def save_auth(data: dict, path: Path | None = None) -> None:
    path = path or auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def verify_login(username: str, password: str, path: Path | None = None) -> bool:
    data = load_auth(path)
    if username != data.get("username"):
        return False
    return check_password_hash(data.get("password_hash", ""), password)


def change_credentials(
    new_username: str,
    new_password: str,
    path: Path | None = None,
) -> None:
    data = load_auth(path)
    data["username"] = new_username.strip() or data["username"]
    data["password_hash"] = generate_password_hash(new_password)
    data["must_change_password"] = False
    save_auth(data, path)


def must_change_password(path: Path | None = None) -> bool:
    return bool(load_auth(path).get("must_change_password"))
