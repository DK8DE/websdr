#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub-Release-Prüfung: nur Hinweis, kein Auto-Download."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import NamedTuple

from .version import get_local_version

GITHUB_API_LATEST = "https://api.github.com/repos/DK8DE/websdr/releases/latest"
GITHUB_RELEASES_FALLBACK = "https://github.com/DK8DE/websdr/releases/latest"
_USER_AGENT = "Transcript-update-check"
_TIMEOUT_S = 4.0

_SEMVER_RE = re.compile(
    r"^v?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?:\.(?P<patch>\d+))?",
    re.IGNORECASE,
)


class UpdateInfo(NamedTuple):
    newer: bool
    local_version: str
    remote_version: str
    html_url: str


def _parse_semver(tag: str) -> tuple[int, int, int] | None:
    m = _SEMVER_RE.match((tag or "").strip())
    if not m:
        return None
    return (
        int(m.group("major") or 0),
        int(m.group("minor") or 0),
        int(m.group("patch") or 0),
    )


def _normalize_tag(tag: str) -> str:
    t = (tag or "").strip()
    if t.lower().startswith("v") and len(t) > 1 and t[1].isdigit():
        return t[1:]
    return t


def is_remote_newer(local: str, remote: str) -> bool:
    """True wenn remote > local (SemVer); sonst String-Ungleichheit bei parsebaren Failures."""
    loc_t = _parse_semver(local)
    rem_t = _parse_semver(remote)
    if loc_t is not None and rem_t is not None:
        return rem_t > loc_t
    loc_n = _normalize_tag(local)
    rem_n = _normalize_tag(remote)
    if not rem_n or rem_n == loc_n:
        return False
    # nicht parsebar: nur melden wenn unterschiedlich und remote nicht leer
    return rem_n != loc_n


def check_for_update(*, timeout: float = _TIMEOUT_S) -> UpdateInfo | None:
    """
    Latest-Release von GitHub holen und mit lokaler VERSION vergleichen.

    Bei Netzwerk-/API-Fehler: None (still).
    Sonst UpdateInfo (newer kann False sein).
    """
    local = get_local_version()
    req = urllib.request.Request(
        GITHUB_API_LATEST,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": _USER_AGENT,
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return None

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None

    if not isinstance(data, dict):
        return None

    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None
    remote = _normalize_tag(tag)
    html_url = str(data.get("html_url") or "").strip() or GITHUB_RELEASES_FALLBACK
    return UpdateInfo(
        newer=is_remote_newer(local, remote),
        local_version=local,
        remote_version=remote,
        html_url=html_url,
    )
