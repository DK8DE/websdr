#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kommandozeile für den SQLite-Katalog (Wartung, Sicherung, Wiederherstellung).

  python3 db_tools.py status                 Zustand, Größen, Zähler
  python3 db_tools.py check [--full]         Integritätsprüfung
  python3 db_tools.py backup [--tag NAME]    Snapshot anlegen (+ auf USB/NAS spiegeln)
  python3 db_tools.py list                   Snapshots auflisten
  python3 db_tools.py restore [NAME|PFAD]    wiederherstellen (Standard: neuester)
  python3 db_tools.py rebuild                Katalog aus den Dateien neu aufbauen
  python3 db_tools.py migrate                Einmal-Migration (Altbestand) ausführen
  python3 db_tools.py verify                 Katalog mit lokalen Dateien abgleichen
  python3 db_tools.py config-history         Config-Verlauf auflisten
  python3 db_tools.py config-restore [ID]    config.json aus dem Verlauf wiederherstellen
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import db_backup  # noqa: E402
import db_migrate  # noqa: E402


def _cfg():
    from config_loader import load_config

    return load_config()


def cmd_status(_a) -> int:
    cfg = _cfg()
    print(f"DB-Datei      : {db.DB_PATH}  ({db.db_size_bytes() // 1024} kB)")
    ok, msg = db.integrity_ok(quick=True)
    print(f"Integrität    : {msg}")
    ms = db_migrate.migration_status()
    print(f"Migration     : {'fertig' if ms['done'] else 'AUSSTEHEND'}  ({ms['state'] or '-'})")
    print(f"Aufnahmen     : {ms['recordings']}  (flach noch: {ms['flat_left']})")
    for t, c in db.queue_counts().items():
        print(f"Ziel {t:<4}     : {c}")
    info = db.kv_get("db_backup_info") or {}
    print(f"Letzte Sich.  : {info.get('ts', '-')}  {info.get('name', '')}  ok={info.get('ok')}")
    for e in db_backup.list_snapshots(cfg.raw)[:10]:
        print(f"  {e['where']:<6} {e['name']}  {e['size'] // 1024} kB")
    return 0 if ok else 1


def cmd_check(a) -> int:
    ok, msg = db.integrity_ok(quick=not a.full)
    print(msg)
    return 0 if ok else 1


def cmd_backup(a) -> int:
    info = db_backup.backup_now(_cfg().raw, tag=a.tag or "")
    print(info)
    return 0 if info.get("ok") else 1


def cmd_list(_a) -> int:
    for e in db_backup.list_snapshots(_cfg().raw):
        print(f"{e['iso']}  {e['where']:<6} {e['size'] // 1024:>7} kB  {e['name']}")
    return 0


def cmd_restore(a) -> int:
    ok, msg = db_backup.restore_snapshot(a.name or "latest", _cfg())
    print(msg)
    return 0 if ok else 1


def cmd_rebuild(a) -> int:
    def prog(what, n):
        print(f"\r{what}: {n}", end="", flush=True)
        if a.task and n % 2000 == 0:
            db.kv_set("db_task", {"name": "rebuild", "state": "running", "utc": db.utc_now(), "msg": f"{what}: {n}"})

    if a.task:
        db.kv_set("db_task", {"name": "rebuild", "state": "running", "utc": db.utc_now(), "msg": ""})
    ok, msg = db_backup.rebuild(_cfg(), progress=prog)
    if a.task:
        db.kv_set("db_task", {"name": "rebuild", "state": "ok" if ok else "error", "utc": db.utc_now(), "msg": msg})
    print()
    print(msg)
    return 0 if ok else 1


def cmd_migrate(_a) -> int:
    done = db_migrate.migrate_if_needed(_cfg())
    print("Migration ausgeführt" if done else "Nichts zu tun")
    return 0


def cmd_verify(_a) -> int:
    n = db_backup.verify_local_presence(Path(_cfg().recordings_dir))
    print(f"{n} Zeilen korrigiert")
    return 0


def cmd_config_history(_a) -> int:
    for h in db.config_history_list(30):
        print(f"{h['id']:>4}  {h['ts']}  {h['source']:<9} {h['size']} B")
    return 0


def cmd_config_restore(a) -> int:
    ok, msg = db_backup.restore_config(a.id)
    print(msg)
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="WebSDR Katalog-Datenbank")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("check")
    p.add_argument("--full", action="store_true")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("backup")
    p.add_argument("--tag", default="")
    p.set_defaults(fn=cmd_backup)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    p = sub.add_parser("restore")
    p.add_argument("name", nargs="?", default="")
    p.set_defaults(fn=cmd_restore)
    p = sub.add_parser("rebuild")
    p.add_argument("--task", action="store_true", help="Fortschritt für die Weboberfläche protokollieren")
    p.set_defaults(fn=cmd_rebuild)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    sub.add_parser("verify").set_defaults(fn=cmd_verify)
    sub.add_parser("config-history").set_defaults(fn=cmd_config_history)
    p = sub.add_parser("config-restore")
    p.add_argument("id", nargs="?", type=int, default=None, help="Eintrag aus config-history (Standard: neuester)")
    p.set_defaults(fn=cmd_config_restore)
    a = ap.parse_args()
    return int(a.fn(a))


if __name__ == "__main__":
    sys.exit(main())
