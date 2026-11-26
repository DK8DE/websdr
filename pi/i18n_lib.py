#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gemeinsame i18n-Hilfen für Flask (Kataloge unter pi/i18n/)."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

I18N_DIR = Path(__file__).resolve().parent / "i18n"
SUPPORTED = ("de", "en")
DEFAULT_LANG = "de"
COOKIE_NAME = "websdr_lang"
STORAGE_KEY = "websdr.lang"

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


@lru_cache(maxsize=4)
def load_catalog(lang: str) -> dict[str, str]:
    code = normalize_lang(lang)
    path = I18N_DIR / f"{code}.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def all_catalogs() -> dict[str, dict[str, str]]:
    return {code: load_catalog(code) for code in SUPPORTED}


def normalize_lang(lang: Optional[str]) -> str:
    if not lang:
        return DEFAULT_LANG
    code = str(lang).strip().lower().replace("_", "-")
    if code.startswith("en"):
        return "en"
    if code.startswith("de"):
        return "de"
    return DEFAULT_LANG


def t(key: str, locale: Optional[str] = None, **kwargs: Any) -> str:
    """Übersetzung; fehlende Keys fallen auf DE, dann auf den Key selbst zurück."""
    code = normalize_lang(locale)
    cat = load_catalog(code)
    text = cat.get(key)
    if text is None and code != DEFAULT_LANG:
        text = load_catalog(DEFAULT_LANG).get(key)
    if text is None:
        text = key
    if kwargs:

        def repl(m: re.Match[str]) -> str:
            name = m.group(1)
            if name in kwargs:
                return str(kwargs[name])
            return m.group(0)

        text = _PLACEHOLDER.sub(repl, text)
    return text


def resolve_request_lang(
    *,
    arg: Optional[str] = None,
    cookie: Optional[str] = None,
    header: Optional[str] = None,
    default: Optional[str] = None,
) -> str:
    if arg:
        return normalize_lang(arg)
    if cookie:
        return normalize_lang(cookie)
    # Kein Accept-Language-Override – konfigurierbarer Default, sonst DE.
    _ = header
    if default:
        return normalize_lang(default)
    return DEFAULT_LANG


def ui_default_lang(raw: Optional[dict[str, Any]]) -> str:
    """Standardsprache der Config-Webseite aus config.json (ui.default_lang)."""
    raw = raw or {}
    ui = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    return normalize_lang((ui or {}).get("default_lang"))
