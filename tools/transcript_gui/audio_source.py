#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MP3-Quellen: lokaler/NAS-Pfad oder SSH/SFTP vom Pi."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Optional

import paramiko


class AudioSourceError(RuntimeError):
    pass


def _job_rel_parts(job: dict[str, Any]) -> tuple[str, str, str]:
    relay = str(job.get("relay") or "").strip()
    day = str(job.get("day") or "").strip()
    mp3 = Path(str(job.get("mp3") or f"{job.get('stem')}.mp3")).name
    rel_dir = str(job.get("rel_dir") or "").strip().replace("\\", "/")
    return relay, day, mp3 if mp3 else f"{job.get('stem')}.mp3"


def resolve_local_mp3(root: str | Path, job: dict[str, Any]) -> Path:
    root_p = Path(root)
    relay, day, mp3 = _job_rel_parts(job)
    rel_dir = str(job.get("rel_dir") or "").strip().replace("\\", "/")
    candidates: list[Path] = []
    if rel_dir:
        candidates.append(root_p / rel_dir / mp3)
    if relay and day:
        candidates.append(root_p / relay / day / mp3)
    candidates.append(root_p / mp3)
    for c in candidates:
        if c.is_file():
            return c
    raise AudioSourceError(f"MP3 nicht gefunden unter {root_p}: {mp3}")


class SftpAudioSource:
    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        *,
        password: str = "",
        key_path: str = "",
        recordings_root: str = "/home/dk8de/websdr/recordings",
    ) -> None:
        self.host = host
        self.port = int(port or 22)
        self.username = username
        self.password = password or ""
        self.key_path = (key_path or "").strip()
        self.recordings_root = recordings_root.rstrip("/")
        self._client: Optional[paramiko.SSHClient] = None
        self._sftp: Optional[paramiko.SFTPClient] = None

    def connect(self) -> None:
        self.close()
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs: dict[str, Any] = {
            "hostname": self.host,
            "port": self.port,
            "username": self.username,
            "timeout": 20,
            "allow_agent": True,
            "look_for_keys": True,
        }
        if self.key_path:
            kwargs["key_filename"] = self.key_path
        if self.password:
            kwargs["password"] = self.password
        client.connect(**kwargs)
        self._client = client
        self._sftp = client.open_sftp()

    def close(self) -> None:
        if self._sftp is not None:
            try:
                self._sftp.close()
            except Exception:
                pass
            self._sftp = None
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def fetch_mp3(self, job: dict[str, Any], dest_dir: Path) -> Path:
        if self._sftp is None:
            self.connect()
        assert self._sftp is not None
        relay, day, mp3 = _job_rel_parts(job)
        rel_dir = str(job.get("rel_dir") or "").strip().replace("\\", "/")
        remote_candidates: list[str] = []
        if rel_dir:
            remote_candidates.append(f"{self.recordings_root}/{rel_dir}/{mp3}")
        if relay and day:
            remote_candidates.append(f"{self.recordings_root}/{relay}/{day}/{mp3}")
        remote_candidates.append(f"{self.recordings_root}/{mp3}")
        last_err = ""
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / mp3
        for remote in remote_candidates:
            try:
                self._sftp.get(remote, str(dest))
                if dest.is_file() and dest.stat().st_size > 0:
                    return dest
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
        raise AudioSourceError(f"SFTP: MP3 nicht ladbar ({last_err or 'nicht gefunden'})")


def fetch_job_audio(
    settings: dict[str, Any],
    job: dict[str, Any],
    *,
    work_dir: Path,
    pi_client: Any = None,
) -> tuple[Path, bool]:
    """
    Returns (mp3_path, is_temp).
    is_temp=True → Aufrufer darf Datei nach Job löschen.
    """
    mode = str(settings.get("audio_mode") or "path")
    if mode == "path":
        path = resolve_local_mp3(str(settings.get("local_root") or ""), job)
        return path, False

    # SSH/SFTP
    try:
        src = SftpAudioSource(
            str(settings.get("ssh_host") or settings.get("pi_host") or ""),
            int(settings.get("ssh_port") or 22),
            str(settings.get("ssh_user") or "dk8de"),
            password=str(settings.get("ssh_password") or ""),
            key_path=str(settings.get("ssh_key_path") or ""),
            recordings_root=str(
                settings.get("ssh_recordings_root") or "/home/dk8de/websdr/recordings"
            ),
        )
        path = src.fetch_mp3(job, work_dir)
        src.close()
        return path, True
    except Exception as sftp_exc:  # noqa: BLE001
        # Fallback: HTTP-Audio vom Pi (eingeloggt)
        if pi_client is None:
            raise AudioSourceError(str(sftp_exc)) from sftp_exc
        stem = str(job.get("stem") or "")
        dest = Path(work_dir) / f"{stem}.mp3"
        try:
            pi_client.download_audio(stem, dest)
            return dest, True
        except Exception as http_exc:  # noqa: BLE001
            raise AudioSourceError(
                f"SFTP fehlgeschlagen ({sftp_exc}); HTTP-Fallback: {http_exc}"
            ) from http_exc
