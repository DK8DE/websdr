#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kompakter Whisper-initial_prompt aus ham_vocab.json."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_VOCAB_NAME = "ham_vocab.json"
# Whisper nutzt den Prompt als Kontext; zu lang → abgeschnitten / weniger Wirkung
_MAX_CHARS = 900


def _vocab_path() -> Path:
    return Path(__file__).resolve().parent / _VOCAB_NAME


@lru_cache(maxsize=1)
def load_ham_vocab() -> dict[str, Any]:
    path = _vocab_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def clear_ham_vocab_cache() -> None:
    load_ham_vocab.cache_clear()


def build_ham_prompt(*, max_chars: int = _MAX_CHARS) -> str:
    """
    Funk-Wortschatz für Whisper (faster-whisper / whisper.cpp).

    Whisper liest initial_prompt als bereits gesprochenen Text, nicht als Anweisung –
    bei Stille/kurzen Stellen wird er wörtlich ausgegeben. Daher nur Wortlisten,
    keine Sätze, keine Beispiel-Rufzeichen.
    """
    v = load_ham_vocab()
    parts: list[str] = []

    extra = v.get("prompt_extra") or []
    if isinstance(extra, list):
        parts.extend(str(x).strip() for x in extra if str(x).strip())

    q_codes = v.get("q_codes") or []
    if v.get("prompt_include_q_codes", True) and isinstance(q_codes, list) and q_codes:
        codes = ", ".join(str(c).strip() for c in q_codes[:18] if str(c).strip())
        if codes:
            parts.append(f"{codes}.")

    proc = v.get("procedure") or []
    if v.get("prompt_include_procedure", True) and isinstance(proc, list) and proc:
        qset = {str(c).upper() for c in (q_codes or [])}
        floskeln = [
            str(p).strip()
            for p in proc
            if str(p).strip() and str(p).strip().upper() not in qset
        ][:12]
        if floskeln:
            parts.append(", ".join(floskeln) + ".")

    text = " ".join(parts)
    text = " ".join(text.split())
    if len(text) > max_chars:
        text = text[: max_chars - 1].rsplit(" ", 1)[0] + "…"
    return text


def ham_initial_prompt() -> str:
    """Alias für Engines."""
    return build_ham_prompt()
