#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DE/EN-Übersetzungen für die PC-Transkript-GUI."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

_PLACEHOLDER = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_CATALOGS: dict[str, dict[str, str]] = {}
_LOCALE = "de"


def _catalog_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "transcript_gui_i18n"
    return Path(__file__).resolve().parent / "i18n"


def load_catalog(lang: str) -> dict[str, str]:
    code = "en" if str(lang).lower().startswith("en") else "de"
    if code in _CATALOGS:
        return _CATALOGS[code]
    path = _catalog_dir() / f"{code}.json"
    data: dict[str, str] = {}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = {str(k): str(v) for k, v in raw.items()}
        except (OSError, json.JSONDecodeError, TypeError):
            data = {}
    _CATALOGS[code] = data
    return data


def normalize_ui_lang(lang: Optional[str]) -> str:
    s = (lang or "system").strip().lower()
    if s in ("de", "en"):
        return s
    return "system"


def resolve_ui_lang(setting: Optional[str] = None) -> str:
    """system → OS-Locale (Qt/Windows), sonst de|en."""
    pref = normalize_ui_lang(setting)
    if pref in ("de", "en"):
        return pref
    try:
        from PySide6.QtCore import QLocale

        name = (QLocale.system().name() or "").lower()
        if name.startswith("en"):
            return "en"
    except Exception:
        pass
    import locale as _locale

    try:
        loc = (_locale.getdefaultlocale()[0] or "").lower()
        if loc.startswith("en"):
            return "en"
    except Exception:
        pass
    return "de"


def set_locale(lang: str) -> str:
    global _LOCALE, _CATALOGS
    _LOCALE = resolve_ui_lang(lang) if lang == "system" else normalize_ui_lang(lang)
    if _LOCALE == "system":
        _LOCALE = resolve_ui_lang("system")
    if _LOCALE not in ("de", "en"):
        _LOCALE = "de"
    # Kataloge bleiben gecacht
    return _LOCALE


def get_locale() -> str:
    return _LOCALE


def t(key: str, **kwargs: Any) -> str:
    cat = load_catalog(_LOCALE)
    text = cat.get(key)
    if text is None and _LOCALE != "de":
        text = load_catalog("de").get(key)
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
