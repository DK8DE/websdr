#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP-Client für Pi-Transkript-Remote-API."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests


class PiClientError(RuntimeError):
    pass


class PiClient:
    def __init__(
        self,
        host: str,
        port: int = 8088,
        *,
        https: bool = False,
        timeout: float = 60.0,
    ) -> None:
        scheme = "https" if https else "http"
        self.base = f"{scheme}://{host}:{int(port)}".rstrip("/")
        self.timeout = float(timeout)
        self.session = requests.Session()
        self.csrf = ""
        self.user = ""

    def login(self, username: str, password: str) -> dict[str, Any]:
        r = self.session.post(
            f"{self.base}/api/transcript/remote/login",
            json={"username": username, "password": password},
            timeout=self.timeout,
        )
        data = self._json(r)
        if not data.get("ok"):
            raise PiClientError(str(data.get("error") or f"login HTTP {r.status_code}"))
        if data.get("must_change_password"):
            raise PiClientError("Passwortänderung auf dem Pi erforderlich")
        self.csrf = str(data.get("csrf") or "")
        self.user = str(data.get("user") or username)
        return data

    def queue(self, limit: int = 200) -> dict[str, Any]:
        r = self.session.get(
            f"{self.base}/api/transcript/remote/queue",
            params={"limit": int(limit)},
            timeout=self.timeout,
        )
        data = self._json(r)
        if r.status_code == 401:
            raise PiClientError("auth")
        if not data.get("ok"):
            raise PiClientError(str(data.get("error") or f"queue HTTP {r.status_code}"))
        if data.get("csrf"):
            self.csrf = str(data["csrf"])
        return data

    def claim(self, stem: str) -> dict[str, Any]:
        r = self.session.post(
            f"{self.base}/api/transcript/remote/claim",
            json={"stem": stem, "csrf": self.csrf},
            headers={"X-CSRF-Token": self.csrf},
            timeout=self.timeout,
        )
        data = self._json(r)
        if data.get("csrf"):
            self.csrf = str(data["csrf"])
        if r.status_code == 409:
            raise PiClientError("not_pending")
        if not data.get("ok"):
            raise PiClientError(str(data.get("error") or f"claim HTTP {r.status_code}"))
        return data

    def complete(
        self,
        stem: str,
        *,
        text: str,
        segments: list[dict[str, Any]],
        lang: str,
        model: str,
    ) -> dict[str, Any]:
        r = self.session.post(
            f"{self.base}/api/transcript/remote/complete",
            json={
                "stem": stem,
                "text": text,
                "segments": segments,
                "lang": lang,
                "model": model,
                "csrf": self.csrf,
            },
            headers={"X-CSRF-Token": self.csrf},
            timeout=max(self.timeout, 120.0),
        )
        data = self._json(r)
        if data.get("csrf"):
            self.csrf = str(data["csrf"])
        if not data.get("ok"):
            raise PiClientError(str(data.get("error") or f"complete HTTP {r.status_code}"))
        return data

    def fail(self, stem: str, error: str, *, requeue: bool = False) -> dict[str, Any]:
        r = self.session.post(
            f"{self.base}/api/transcript/remote/fail",
            json={
                "stem": stem,
                "error": error,
                "requeue": bool(requeue),
                "csrf": self.csrf,
            },
            headers={"X-CSRF-Token": self.csrf},
            timeout=self.timeout,
        )
        data = self._json(r)
        if data.get("csrf"):
            self.csrf = str(data["csrf"])
        if not data.get("ok"):
            raise PiClientError(str(data.get("error") or f"fail HTTP {r.status_code}"))
        return data

    def download_audio(self, stem: str, dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"{self.base}/api/transcript/audio/{quote(stem, safe='')}"
        with self.session.get(url, stream=True, timeout=max(self.timeout, 180.0)) as r:
            if r.status_code != 200:
                raise PiClientError(f"audio HTTP {r.status_code}")
            with dest.open("wb") as f:
                for chunk in r.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        f.write(chunk)
        return dest

    @staticmethod
    def _json(r: requests.Response) -> dict[str, Any]:
        try:
            data = r.json()
        except Exception:
            data = {"ok": False, "error": (r.text or "")[:200]}
        return data if isinstance(data, dict) else {"ok": False, "error": "bad_json"}
