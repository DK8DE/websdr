# Pflichtinhalte für Install / Release

Diese Dateien müssen im Git und im Release-`tar.gz` liegen:

| Pfad | Zweck |
|------|--------|
| `VERSION` | Semver (eine Zeile) |
| `requirements.txt` | pip |
| `config.example.json` | Erst-Config |
| `ftp.example.json` | FTP-Vorlage |
| `nas.example.json` | NAS-Vorlage |
| `pi/` | Laufzeitcode → `~/websdr/bin/` |
| `pi/websdr_update.py` | Update-Check/Apply |
| `pi/websdr_update_apply.sh` | sudo Apply |
| `pi/web_config/` | Config-UI |
| `site/` | Player |
| `install/install.sh` | Neuinstallation |
| `packaging/` | systemd, sudoers, udev, modprobe, journald |
| `.github/workflows/release.yml` | Release-CI |

**Nicht** im Release (gitignore / Exclude): `EINRICHTUNG.md`, `pi/config.json`, `pi/sdr_config.env`, `auth.json`, `ftp.json`, `nas.json`, `recordings/`, `logs/`, `venv/`, `.git`.
