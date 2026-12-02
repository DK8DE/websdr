#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WebSDR-Update: GitHub Releases prüfen und nach Bestätigung einspielen.

Umgebung:
  WEBSDR_GITHUB_REPO=owner/websdr  (Default: DK8DE/websdr)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME, SERVICE_PREFIX  # noqa: E402

VERSION_FILE = HOME / "VERSION"
STAGING = Path("/var/tmp/websdr-update-staging")
APPLY_SH = HOME / "bin" / "websdr_update_apply.sh"
DEFAULT_GITHUB_REPO = "DK8DE/websdr"


def current_version() -> str:
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip() or "0.0.0"
    except OSError:
        return "0.0.0"


def github_repo() -> str:
    return (
        os.environ.get("WEBSDR_GITHUB_REPO")
        or os.environ.get("WEBSDR_UPDATE_REPO")
        or os.environ.get("AUFZEICHNEN_GITHUB_REPO")
        or DEFAULT_GITHUB_REPO
    ).strip()


def _parse_ver(v: str) -> tuple[int, ...]:
    v = v.lstrip("vV").strip()
    parts = re.findall(r"\d+", v)
    return tuple(int(x) for x in parts[:3]) or (0, 0, 0)


def is_newer(remote: str, local: str) -> bool:
    return _parse_ver(remote) > _parse_ver(local)


def _http_json(url: str, *, timeout: float = 12.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "websdr-update",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_update(*, timeout: float = 12.0) -> dict[str, Any]:
    """GitHub latest release prüfen."""
    local = current_version()
    repo = github_repo()
    out: dict[str, Any] = {
        "ok": True,
        "current": local,
        "latest": None,
        "newer": False,
        "repo": repo,
        "home": str(HOME),
        "service_prefix": SERVICE_PREFIX,
        "asset_url": None,
        "asset_name": None,
        "notes": "",
        "release_url": None,
        "changelog_url": None,
        "error": None,
    }
    if not repo or "/" not in repo:
        out["ok"] = False
        out["error"] = (
            "Kein GitHub-Repo konfiguriert (WEBSDR_GITHUB_REPO=owner/websdr)."
        )
        return out
    out["changelog_url"] = f"https://github.com/{repo}/releases"
    try:
        data = _http_json(
            f"https://api.github.com/repos/{repo}/releases/latest",
            timeout=timeout,
        )
    except urllib.error.HTTPError as exc:
        out["ok"] = False
        # 404 = noch kein Release
        if exc.code == 404:
            out["error"] = "Kein GitHub-Release gefunden."
        else:
            out["error"] = f"GitHub HTTP {exc.code}"
        return out
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["error"] = str(exc)
        return out

    tag = str(data.get("tag_name") or "").lstrip("v")
    out["latest"] = tag
    out["notes"] = (data.get("body") or "")[:2000]
    out["newer"] = bool(tag and is_newer(tag, local))
    html_url = str(data.get("html_url") or "").strip()
    out["release_url"] = html_url or None
    out["changelog_url"] = html_url or f"https://github.com/{repo}/releases"

    assets = data.get("assets") or []
    chosen = None
    for a in assets:
        name = str(a.get("name") or "")
        if name.endswith(".tar.gz") and "websdr" in name.lower():
            chosen = a
            break
    if chosen is None and assets:
        for a in assets:
            if str(a.get("name") or "").endswith(".tar.gz"):
                chosen = a
                break
    if chosen:
        out["asset_url"] = chosen.get("browser_download_url")
        out["asset_name"] = chosen.get("name")
    elif out["newer"]:
        out["ok"] = False
        out["error"] = "Release ohne .tar.gz-Asset"
    return out


def _download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "websdr-update"})
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as f:
        shutil.copyfileobj(resp, f)


def prepare_staging(asset_url: str) -> Path:
    """Archive laden und nach /var/tmp/websdr-update-staging entpacken."""
    STAGING.parent.mkdir(parents=True, exist_ok=True)
    if STAGING.exists():
        shutil.rmtree(STAGING, ignore_errors=True)
    work = Path(tempfile.mkdtemp(prefix="websdr-upd-"))
    try:
        tar_path = work / "release.tar.gz"
        _download(asset_url, tar_path)
        extract = work / "extract"
        extract.mkdir()
        with tarfile.open(tar_path, "r:gz") as tf:
            tf.extractall(extract)
        # flaches oder verschachteltes Layout finden
        root = extract
        children = [p for p in extract.iterdir() if p.is_dir()]
        if len(children) == 1 and (children[0] / "pi").is_dir():
            root = children[0]
        elif len(children) == 1 and (children[0] / "bin").is_dir():
            root = children[0]

        STAGING.mkdir(parents=True, exist_ok=True)
        if (root / "pi").is_dir():
            shutil.copytree(root / "pi", STAGING / "bin")
        elif (root / "bin").is_dir():
            shutil.copytree(root / "bin", STAGING / "bin")
        else:
            raise RuntimeError("Archiv ohne pi/ oder bin/")
        if (root / "site").is_dir():
            shutil.copytree(root / "site", STAGING / "site")
        else:
            raise RuntimeError("Archiv ohne site/")
        for name in ("VERSION", "requirements.txt"):
            src = root / name
            if src.is_file():
                shutil.copy2(src, STAGING / name)
        if (root / "packaging").is_dir():
            shutil.copytree(root / "packaging", STAGING / "packaging")
        # install-whisper.sh u. a. für Transkript-Binary nach Updates
        if (root / "install").is_dir():
            shutil.copytree(root / "install", STAGING / "install")
            whisper_sh = STAGING / "install" / "install-whisper.sh"
            if whisper_sh.is_file():
                dest = STAGING / "bin" / "install_whisper.sh"
                shutil.copy2(whisper_sh, dest)
                dest.chmod(dest.stat().st_mode | 0o111)
        # Apply-Skript soll dasselbe Home treffen wie die laufende Instanz
        (STAGING / "target_home").write_text(str(HOME) + "\n", encoding="utf-8")
        (STAGING / "service_prefix").write_text(SERVICE_PREFIX + "\n", encoding="utf-8")
        return STAGING
    finally:
        shutil.rmtree(work, ignore_errors=True)


def apply_update(*, asset_url: Optional[str] = None) -> tuple[bool, str]:
    info = check_update() if not asset_url else None
    url = asset_url or (info or {}).get("asset_url")
    if not url:
        return False, (info or {}).get("error") or "Keine Download-URL"
    try:
        prepare_staging(str(url))
    except Exception as exc:  # noqa: BLE001
        return False, f"Download/Staging fehlgeschlagen: {exc}"

    # Neues Apply-Skript aus Staging vor sudo übernehmen (z. B. verzögerter Web-Restart),
    # sonst läuft noch die alte Version von der Festplatte.
    staged_apply = STAGING / "bin" / "websdr_update_apply.sh"
    if staged_apply.is_file():
        try:
            APPLY_SH.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staged_apply, APPLY_SH)
            APPLY_SH.chmod(0o755)
        except OSError:
            pass
    if not APPLY_SH.is_file():
        return False, f"Apply-Skript fehlt: {APPLY_SH}"
    try:
        r = subprocess.run(
            ["sudo", "-n", "bash", str(APPLY_SH)],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "apply fehlgeschlagen").strip()
        return False, err
    # FTP-Seite neu spiegeln wenn möglich
    try:
        from ftp_upload import queue_site_resync

        queue_site_resync(full=True)
    except Exception:
        pass
    return True, (r.stdout or "Update OK").strip()


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="WebSDR Update")
    ap.add_argument("--check", action="store_true", help="Nur prüfen")
    ap.add_argument("--apply", action="store_true", help="Einspielen")
    args = ap.parse_args()
    if args.apply:
        ok, msg = apply_update()
        print(msg)
        raise SystemExit(0 if ok else 1)
    info = check_update()
    print(json.dumps(info, indent=2, ensure_ascii=False))
    raise SystemExit(0 if info.get("ok") else 1)


if __name__ == "__main__":
    main()
