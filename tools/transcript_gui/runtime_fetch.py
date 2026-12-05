#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Runtime-Nachzug: whisper-cli + ggml-Modelle (schreibbar neben der EXE)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

from .i18n import t
from .paths import (
    app_dir,
    bin_search_dirs,
    discover_system_nvidia_roots,
    models_dir,
    writable_bin_dir,
    writable_nvidia_root,
)

ProgressCb = Optional[Callable[[str], None]]

_GGML_BASE = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
_WHISPER_RELEASES = "https://api.github.com/repos/ggml-org/whisper.cpp/releases?per_page=15"
_WIN_ASSET_PREFS = (
    "whisper-bin-x64.zip",
    "whisper-blas-bin-x64.zip",
)
_LINUX_ASSET_PREFS = (
    "whisper-bin-ubuntu-x64.tar.gz",
)


def _log(cb: ProgressCb, msg: str) -> None:
    if cb:
        try:
            cb(msg)
        except Exception:
            pass


def _download(url: str, dest: Path, cb: ProgressCb = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _log(cb, t("eng.fetch_download", name=dest.name))
    req = urllib.request.Request(url, headers={"User-Agent": "Aufzeichnen-Transcript"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)


def find_whisper_cli() -> Optional[Path]:
    names = ("whisper-cli.exe", "whisper-cli") if os.name == "nt" else ("whisper-cli",)
    for d in bin_search_dirs():
        for name in names:
            p = d / name
            if p.is_file():
                return p
    return None


def ensure_ggml_model(model: str, cb: ProgressCb = None) -> Path:
    model = (model or "small").lower()
    if model not in ("tiny", "base", "small"):
        model = "small"
    dest = models_dir() / f"ggml-{model}.bin"
    if dest.is_file() and dest.stat().st_size > 1_000_000:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{_GGML_BASE}/ggml-{model}.bin"
    tmp = dest.with_suffix(".bin.part")
    try:
        _download(url, tmp, cb)
        tmp.replace(dest)
    finally:
        if tmp.is_file():
            tmp.unlink(missing_ok=True)
    return dest


def _pick_asset(assets: list[dict]) -> Optional[dict]:
    names = _WIN_ASSET_PREFS if os.name == "nt" else _LINUX_ASSET_PREFS
    by_name = {str(a.get("name") or ""): a for a in assets}
    for pref in names:
        if pref in by_name and by_name[pref].get("browser_download_url"):
            return by_name[pref]
    return None


def _latest_whisper_asset(cb: ProgressCb = None) -> tuple[str, str]:
    _log(cb, t("eng.fetch_release"))
    req = urllib.request.Request(
        _WHISPER_RELEASES,
        headers={"User-Agent": "Aufzeichnen-Transcript", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        releases = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not isinstance(releases, list):
        raise RuntimeError(t("eng.fetch_release_fail"))
    for rel in releases:
        assets = rel.get("assets") or []
        if not isinstance(assets, list):
            continue
        hit = _pick_asset(assets)
        if hit:
            return str(hit["browser_download_url"]), str(hit["name"])
    raise RuntimeError(t("eng.fetch_asset_missing"))


def _install_from_zip(zip_path: Path, dest_bin: Path) -> Path:
    dest_bin.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        cli_name = None
        for n in names:
            base = Path(n).name.lower()
            if base in ("whisper-cli.exe", "whisper-cli"):
                cli_name = n
                break
        if not cli_name:
            raise RuntimeError(t("eng.fetch_cli_not_in_archive"))
        cli_dir = Path(cli_name).parent
        for n in names:
            if n.endswith("/"):
                continue
            p = Path(n)
            if p.parent != cli_dir:
                continue
            if p.suffix.lower() not in (".exe", ".dll", ".so") and not p.name.startswith("lib"):
                continue
            target = dest_bin / p.name
            with zf.open(n) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
        out_cli = dest_bin / Path(cli_name).name
        if not out_cli.is_file():
            raise RuntimeError(t("eng.fetch_cli_not_in_archive"))
        try:
            out_cli.chmod(out_cli.stat().st_mode | 0o111)
        except OSError:
            pass
        return out_cli


def _install_from_tar_gz(archive: Path, dest_bin: Path) -> Path:
    import tarfile

    with tarfile.open(archive, "r:gz") as tf:
        members = tf.getmembers()
        cli = None
        for m in members:
            if Path(m.name).name == "whisper-cli" and m.isfile():
                cli = m
                break
        if cli is None:
            raise RuntimeError(t("eng.fetch_cli_not_in_archive"))
        cli_dir = str(Path(cli.name).parent)
        for m in members:
            if not m.isfile():
                continue
            p = Path(m.name)
            if str(p.parent) != cli_dir and p.suffix not in (".so",):
                continue
            if p.name == "whisper-cli" or ".so" in p.name or p.name.startswith("lib"):
                target = dest_bin / p.name
                src = tf.extractfile(m)
                if src is None:
                    continue
                with open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                try:
                    target.chmod(target.stat().st_mode | 0o111)
                except OSError:
                    pass
        out_cli = dest_bin / "whisper-cli"
        if not out_cli.is_file():
            raise RuntimeError(t("eng.fetch_cli_not_in_archive"))
        return out_cli


def ensure_whisper_cli(cb: ProgressCb = None) -> Path:
    found = find_whisper_cli()
    if found is not None:
        return found
    dest_bin = writable_bin_dir()
    url, name = _latest_whisper_asset(cb)
    tmp_dir = Path(tempfile.mkdtemp(prefix="aufzeichnen_whisper_"))
    try:
        archive = tmp_dir / name
        _download(url, archive, cb)
        _log(cb, t("eng.fetch_extract"))
        if name.endswith(".zip"):
            return _install_from_zip(archive, dest_bin)
        if name.endswith(".tar.gz"):
            return _install_from_tar_gz(archive, dest_bin)
        raise RuntimeError(t("eng.fetch_asset_missing"))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def ensure_whisper_cpp_runtime(model: str, cb: ProgressCb = None) -> None:
    """whisper-cli + ggml-Modell nachziehen (Internet)."""
    ensure_whisper_cli(cb)
    ensure_ggml_model(model, cb)


_CUDA_WHEELS = (
    "nvidia-cublas-cu12",
    "nvidia-cuda-runtime-cu12",
    "nvidia-cuda-nvrtc-cu12",
)


def _link_or_copy_nvidia(src_root: Path, dest_root: Path, cb: ProgressCb = None) -> bool:
    """System-nvidia nach app/nvidia spiegeln (Junction/Symlink, sonst Kopie der bin/)."""
    if not (src_root / "cublas" / "bin").is_dir():
        return False
    dest_root.parent.mkdir(parents=True, exist_ok=True)
    if dest_root.exists() or dest_root.is_symlink():
        # schon vorhanden – prüfen ob cublas drin
        if (dest_root / "cublas" / "bin" / "cublas64_12.dll").is_file() or (
            dest_root / "cublas" / "bin" / "libcublas.so.12"
        ).is_file():
            return True
    _log(cb, t("eng.fetch_cuda_link"))
    try:
        if os.name == "nt":
            # Directory Junction (kein Admin nötig)
            import subprocess

            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(dest_root), str(src_root)],
                check=True,
                capture_output=True,
                text=True,
            )
            return (dest_root / "cublas" / "bin").is_dir()
        dest_root.symlink_to(src_root, target_is_directory=True)
        return True
    except Exception:
        pass
    # Fallback: nur benötigte bin-Ordner kopieren (groß!)
    _log(cb, t("eng.fetch_cuda_copy"))
    for sub in ("cublas", "cuda_runtime", "cuda_nvrtc"):
        src_bin = src_root / sub / "bin"
        if not src_bin.is_dir():
            continue
        dst_bin = dest_root / sub / "bin"
        dst_bin.mkdir(parents=True, exist_ok=True)
        for f in src_bin.iterdir():
            if f.is_file():
                shutil.copy2(f, dst_bin / f.name)
    return (dest_root / "cublas" / "bin").is_dir()


def _pip_download_cuda_wheels(dest_root: Path, cb: ProgressCb = None) -> None:
    """CUDA-DLLs via pip download (Wheels) nach nvidia/*/bin entpacken."""
    import subprocess
    import sys

    tmp = Path(tempfile.mkdtemp(prefix="aufzeichnen_cuda_"))
    try:
        _log(cb, t("eng.fetch_cuda_pip"))
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "download",
            "--only-binary=:all:",
            "--dest",
            str(tmp),
            *_CUDA_WHEELS,
        ]
        # Frozen EXE: sys.executable ist die GUI – pip fehlt. Dann python vom PATH.
        if getattr(sys, "frozen", False):
            py = shutil.which("python") or shutil.which("py")
            if not py:
                raise RuntimeError(t("eng.fetch_cuda_no_pip"))
            cmd[0] = py
            if Path(py).name.lower() == "py":
                cmd = [py, "-3", "-m", "pip", "download", "--only-binary=:all:", "--dest", str(tmp), *_CUDA_WHEELS]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or t("eng.fetch_cuda_pip_fail"))[:400])
        # Wheels sind zip: nvidia/.../bin/*.dll
        for wheel in tmp.glob("*.whl"):
            _log(cb, t("eng.fetch_extract") + f" {wheel.name}")
            with zipfile.ZipFile(wheel, "r") as zf:
                for name in zf.namelist():
                    # nvidia/cublas/bin/cublas64_12.dll
                    parts = Path(name).parts
                    if len(parts) < 4:
                        continue
                    if parts[0] != "nvidia" or parts[2] != "bin":
                        continue
                    if not parts[-1] or name.endswith("/"):
                        continue
                    target = dest_root.joinpath(*parts[1:])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(name) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ensure_cuda_libs(cb: ProgressCb = None) -> bool:
    """cuBLAS/cudart bereitstellen (System-Link oder pip-Download). True wenn Ordner da."""
    dest = writable_nvidia_root()
    if (dest / "cublas" / "bin" / "cublas64_12.dll").is_file() or (
        dest / "cublas" / "bin" / "libcublas.so.12"
    ).is_file():
        return True
    for src in discover_system_nvidia_roots():
        if _link_or_copy_nvidia(src, dest, cb):
            return True
    try:
        _pip_download_cuda_wheels(dest, cb)
    except Exception as exc:  # noqa: BLE001
        _log(cb, t("eng.fetch_fail", err=str(exc)))
        return False
    return (dest / "cublas" / "bin").is_dir()
