#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SSH/SFTP-Brücke zum Pi: Speicher ermitteln + Remote-CLI + MP3 holen."""

from __future__ import annotations

import json
import shlex
import tempfile
from pathlib import Path
from typing import Any, Optional

import paramiko


class SshBridgeError(RuntimeError):
    pass


class SshBridge:
    def __init__(
        self,
        host: str,
        username: str,
        password: str = "",
        *,
        port: int = 22,
        key_path: str = "",
        app_home: str = "",
    ) -> None:
        self.host = (host or "").strip()
        self.username = (username or "").strip()
        self.password = password or ""
        self.port = int(port or 22)
        self.key_path = (key_path or "").strip()
        self.app_home = (app_home or "").strip()
        self._client: Optional[paramiko.SSHClient] = None
        self._sftp: Optional[paramiko.SFTPClient] = None
        self.rec_root = ""
        self.storage_target = ""
        self.storage_info: dict[str, Any] = {}

    def connect(self) -> None:
        if not self.host or not self.username:
            raise SshBridgeError("Host und Benutzer erforderlich")
        self.close()
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        has_pw = bool(str(self.password or "").strip())
        has_key = bool(self.key_path)
        kwargs: dict[str, Any] = {
            "hostname": self.host,
            "port": self.port,
            "username": self.username,
            "timeout": 25,
            "auth_timeout": 25,
            "allow_agent": not has_pw,  # bei Passwort zuerst Passwort, kein Agent-Chaos
            "look_for_keys": not has_pw or has_key,
        }
        if self.key_path:
            kwargs["key_filename"] = self.key_path
        if has_pw:
            kwargs["password"] = self.password
            # Explizit Passwort-Auth anbieten (manche sshd sonst „no methods“)
            kwargs["look_for_keys"] = False
            kwargs["allow_agent"] = False
        if not has_pw and not has_key:
            # Default-Keys trotzdem versuchen
            kwargs["allow_agent"] = True
            kwargs["look_for_keys"] = True
        try:
            client.connect(**kwargs)
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)
            if not has_pw and ("No authentication methods" in detail or "Authentication" in detail):
                raise SshBridgeError(
                    "SSH-Login fehlgeschlagen: kein Passwort gespeichert "
                    "(Setup → Pi bearbeiten → Passwort → speichern). "
                    f"Detail: {detail}"
                ) from exc
            raise SshBridgeError(f"SSH-Login fehlgeschlagen: {detail}") from exc
        self._client = client
        self._sftp = client.open_sftp()
        if not self.app_home:
            self.app_home = self._detect_app_home()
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

    def _detect_app_home(self) -> str:
        # üblich: ~/websdr
        home = f"/home/{self.username}"
        for cand in (f"{home}/websdr", f"{home}/aufzeichnen"):
            try:
                assert self._sftp is not None
                self._sftp.stat(f"{cand}/bin/transcript_remote_cli.py")
                return cand
            except Exception:
                continue
        return f"{home}/websdr"

    def _python(self) -> str:
        return f"{self.app_home}/venv/bin/python"

    def _cli(self) -> str:
        return f"{self.app_home}/bin/transcript_remote_cli.py"

    def _exec_json(self, remote_cmd: str, *, timeout: float = 120.0) -> dict[str, Any]:
        if self._client is None:
            self.connect()
        assert self._client is not None
        env = (
            f"export PYTHONPATH={shlex.quote(self.app_home + '/bin')}; "
            f"export WEBSDR_CONFIG={shlex.quote(self.app_home + '/config.json')}; "
            f"export AUFZEICHNEN_CONFIG={shlex.quote(self.app_home + '/config.json')}; "
        )
        full = env + remote_cmd
        _stdin, stdout, stderr = self._client.exec_command(full, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace").strip()
        err = stderr.read().decode("utf-8", errors="replace").strip()
        code = stdout.channel.recv_exit_status()
        if not out:
            raise SshBridgeError(err or f"leere Antwort (exit {code})")
        # letzte JSON-Zeile nehmen
        line = out.splitlines()[-1]
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SshBridgeError(f"JSON kaputt: {line[:200]} / stderr={err[:200]}") from exc
        if not isinstance(data, dict):
            raise SshBridgeError("ungültige Antwort")
        if code != 0 and not data.get("ok"):
            raise SshBridgeError(str(data.get("error") or err or f"exit {code}"))
        return data

    def discover_storage(self) -> dict[str, Any]:
        py = self._python()
        cli = self._cli()
        data = self._exec_json(f"{shlex.quote(py)} {shlex.quote(cli)} storage")
        if not data.get("ok"):
            raise SshBridgeError(str(data.get("error") or "storage"))
        self.storage_info = data
        self.storage_target = str(data.get("target") or "")
        self.rec_root = str(data.get("rec_root") or "").rstrip("/")
        if not self.rec_root:
            raise SshBridgeError("Kein Speichermedium mit rec/ gefunden")
        return data

    def queue(self, limit: int = 200) -> dict[str, Any]:
        py = self._python()
        cli = self._cli()
        return self._exec_json(
            f"{shlex.quote(py)} {shlex.quote(cli)} queue --limit {int(limit)}"
        )

    def claim(self, stem: str) -> dict[str, Any]:
        py = self._python()
        cli = self._cli()
        data = self._exec_json(
            f"{shlex.quote(py)} {shlex.quote(cli)} claim {shlex.quote(stem)}"
        )
        if not data.get("ok"):
            raise SshBridgeError(str(data.get("error") or "claim"))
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
        if self._sftp is None:
            self.connect()
        assert self._sftp is not None
        payload = {
            "text": text,
            "segments": segments,
            "lang": lang,
            "model": model,
        }
        remote = f"/tmp/tr_gui_{stem}.json"
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as f:
            json.dump(payload, f, ensure_ascii=False)
            local = f.name
        try:
            self._sftp.put(local, remote)
        finally:
            Path(local).unlink(missing_ok=True)
        py = self._python()
        cli = self._cli()
        try:
            data = self._exec_json(
                f"{shlex.quote(py)} {shlex.quote(cli)} complete {shlex.quote(stem)} "
                f"--json-file {shlex.quote(remote)}",
                timeout=180.0,
            )
        finally:
            try:
                self._sftp.remove(remote)
            except Exception:
                pass
        if not data.get("ok"):
            raise SshBridgeError(str(data.get("error") or "complete"))
        return data

    def fail(self, stem: str, error: str, *, requeue: bool = False) -> dict[str, Any]:
        py = self._python()
        cli = self._cli()
        rq = " --requeue" if requeue else ""
        data = self._exec_json(
            f"{shlex.quote(py)} {shlex.quote(cli)} fail {shlex.quote(stem)} "
            f"--error {shlex.quote(error[:400])}{rq}"
        )
        if not data.get("ok"):
            raise SshBridgeError(str(data.get("error") or "fail"))
        return data

    def requeue_all(
        self,
        *,
        force: bool = True,
        day_from: str = "",
        day_to: str = "",
        include_empty: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Beta: Transkripte im Zeitraum (Relais-Haken beachtet) erneut pending."""
        py = self._python()
        cli = self._cli()
        parts = [f"{shlex.quote(py)} {shlex.quote(cli)} requeue-all"]
        if force:
            parts.append("--force")
        if day_from:
            parts.append(f"--from {shlex.quote(day_from)}")
        if day_to:
            parts.append(f"--to {shlex.quote(day_to)}")
        if include_empty:
            parts.append("--include-empty")
        if dry_run:
            parts.append("--dry-run")
        data = self._exec_json(" ".join(parts), timeout=300.0)
        if not data.get("ok"):
            raise SshBridgeError(str(data.get("error") or "requeue-all"))
        return data

    def resolve_mp3(self, stem: str) -> dict[str, Any]:
        py = self._python()
        cli = self._cli()
        return self._exec_json(
            f"{shlex.quote(py)} {shlex.quote(cli)} resolve {shlex.quote(stem)}"
        )

    def _download_remote_file(self, remote: str, dest: Path) -> None:
        """Datei holen: zuerst per SSH auf /tmp stagen (CIFS-SFTP ist unzuverlässig), dann SFTP."""
        if self._client is None or self._sftp is None:
            self.connect()
        assert self._client is not None and self._sftp is not None
        stem = Path(remote).stem.replace(" ", "_")[:80] or "audio"
        staged = f"/tmp/aufzeichnen_tr_{stem}.mp3"
        # cp auf lokales Pi-FS – SFTP von CIFS/NAS hängt oder liefert ENOENT
        copy_cmd = (
            f"test -f {shlex.quote(remote)} && "
            f"cp -f {shlex.quote(remote)} {shlex.quote(staged)} && "
            f"chmod a+r {shlex.quote(staged)}"
        )
        _stdin, stdout, stderr = self._client.exec_command(copy_cmd, timeout=120)
        code = stdout.channel.recv_exit_status()
        err = stderr.read().decode("utf-8", errors="replace").strip()
        if code != 0:
            raise SshBridgeError(err or f"stage-cp exit {code}: {remote}")
        try:
            self._sftp.get(staged, str(dest))
        finally:
            try:
                self._sftp.remove(staged)
            except Exception:
                try:
                    self._client.exec_command(f"rm -f {shlex.quote(staged)}", timeout=20)
                except Exception:
                    pass
        if not dest.is_file() or dest.stat().st_size <= 0:
            raise SshBridgeError(f"Download leer: {remote}")

    def fetch_mp3(self, job: dict[str, Any], dest_dir: Path) -> Path:
        if self._sftp is None:
            self.connect()
        assert self._sftp is not None
        if not self.rec_root:
            self.discover_storage()
        stem = str(job.get("stem") or "").strip()
        relay = str(job.get("relay") or "").strip()
        day = str(job.get("day") or "").strip()
        mp3 = Path(str(job.get("mp3") or f"{stem}.mp3")).name
        rel_dir = str(job.get("rel_dir") or "").strip().replace("\\", "/")
        candidates: list[str] = []
        # 1) vom Pi aufgelöster Pfad (Ramdisk oder NAS)
        abs_path = str(job.get("mp3_path") or "").strip()
        if abs_path:
            candidates.append(abs_path)
        if stem:
            try:
                resolved = self.resolve_mp3(stem)
                if resolved.get("ok") and resolved.get("path"):
                    candidates.append(str(resolved["path"]))
            except Exception:
                pass
        if rel_dir:
            candidates.append(f"{self.rec_root}/{rel_dir}/{mp3}")
        if relay and day:
            candidates.append(f"{self.rec_root}/{relay}/{day}/{mp3}")
        # Ramdisk-Layout ohne rec/
        if relay and day:
            candidates.append(f"/mnt/websdr-ram/{relay}/{day}/{mp3}")
            candidates.append(f"/mnt/websdr-ram/{rel_dir}/{mp3}" if rel_dir else "")
        candidates.append(f"{self.rec_root}/{mp3}")
        # dedupe
        seen: set[str] = set()
        uniq: list[str] = []
        for c in candidates:
            c = (c or "").strip().replace("\\", "/")
            if not c or c in seen:
                continue
            seen.add(c)
            uniq.append(c)
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / mp3
        last = ""
        for remote in uniq:
            try:
                self._download_remote_file(remote, dest)
                if dest.is_file() and dest.stat().st_size > 0:
                    return dest
            except Exception as exc:  # noqa: BLE001
                last = str(exc)
                dest.unlink(missing_ok=True)
        raise SshBridgeError(
            f"MP3 per SFTP nicht gefunden ({last or 'n/a'}); "
            f"versucht: {', '.join(uniq[:4])}"
        )


def connect_and_discover(settings: dict[str, Any]) -> tuple[SshBridge, dict[str, Any]]:
    bridge = SshBridge(
        str(settings.get("pi_host") or settings.get("ssh_host") or ""),
        str(settings.get("ssh_user") or settings.get("pi_user") or "dk8de"),
        str(settings.get("ssh_password") or settings.get("pi_password") or ""),
        port=int(settings.get("ssh_port") or 22),
        key_path=str(settings.get("ssh_key_path") or ""),
    )
    bridge.connect()
    info = bridge.discover_storage()
    return bridge, info
