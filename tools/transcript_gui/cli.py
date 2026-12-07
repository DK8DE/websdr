#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Linux/Headless CLI für PC-Transkript:

  python -m tools.transcript_gui.cli setup
  python -m tools.transcript_gui.cli run
  python -m tools.transcript_gui.cli status
"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent.parent
if not getattr(sys, "frozen", False):
    if str(_REPO) not in sys.path:
        sys.path.insert(0, str(_REPO))
    if str(_REPO / "pi") not in sys.path:
        sys.path.insert(0, str(_REPO / "pi"))


def _bootstrap() -> None:
    from tools.transcript_gui.engines import ensure_tools_path
    from tools.transcript_gui.paths import ensure_runtime_env
    from tools.transcript_gui.i18n import set_locale
    from tools.transcript_gui.settings import load_settings

    ensure_runtime_env()
    ensure_tools_path()
    settings = load_settings()
    set_locale(str(settings.get("ui_lang") or "system"))
    _maybe_notify_update()


def _print(msg: str) -> None:
    print(msg, flush=True)


_update_checked = False


def _maybe_notify_update() -> None:
    global _update_checked
    if _update_checked:
        return
    _update_checked = True
    try:
        from tools.transcript_gui.i18n import t
        from tools.transcript_gui.update_check import check_for_update

        info = check_for_update()
    except Exception:  # noqa: BLE001
        return
    if info is None or not info.newer:
        return
    _print(
        t(
            "update.cli_available",
            local=info.local_version,
            remote=info.remote_version,
            url=info.html_url,
        )
    )


def cmd_setup(_args: argparse.Namespace) -> int:
    _bootstrap()
    from tools.transcript_gui.tui_setup import run_setup_tui

    return run_setup_tui()


def cmd_status(_args: argparse.Namespace) -> int:
    _bootstrap()
    from tools.transcript_gui.batch_runner import BatchCallbacks, BatchRunner, config_is_ready
    from tools.transcript_gui.i18n import t
    from tools.transcript_gui.settings import load_settings, save_settings

    settings = load_settings()
    if not config_is_ready(settings):
        _print(t("cli.need_setup"))
        return 2

    runner = BatchRunner(
        BatchCallbacks(
            on_log=_print,
            on_error=lambda e: _print(f"ERROR: {e}"),
        )
    )
    runner.configure(settings)
    try:
        jobs = runner.refresh_queue()
        total = max(len(jobs), int(runner.queue_total or 0))
    finally:
        save_settings(runner.settings)
        runner.close_bridges()

    _print(t("cli.status_header", n=total))
    for job in jobs[:50]:
        dur = float(job.get("duration_s") or 0)
        dur_s = f"{dur:.0f}s" if dur else "—"
        _print(
            "  {pi}  {stem}  {relay}  {day}  {dur}  {start}".format(
                pi=str(job.get("pi_name") or job.get("pi_host") or "—")[:16],
                stem=str(job.get("stem") or "")[:40],
                relay=str(job.get("relay_name") or job.get("relay") or "")[:12],
                day=str(job.get("day") or "")[:10],
                dur=dur_s,
                start=str(job.get("start_utc") or job.get("created_utc") or "")[:16].replace(
                    "T", " "
                ),
            )
        )
    if total > 50:
        _print(t("cli.status_more", n=total - 50))
    return 0


def cmd_run(_args: argparse.Namespace) -> int:
    _bootstrap()
    from tools.transcript_gui.batch_runner import BatchCallbacks, BatchRunner, config_is_ready
    from tools.transcript_gui.i18n import t
    from tools.transcript_gui.settings import load_settings, save_settings

    settings = load_settings()
    if not config_is_ready(settings):
        _print(t("cli.need_setup"))
        return 2

    runner = BatchRunner()
    stop_flag = {"v": False}

    def on_queue(jobs: list) -> None:
        _print(t("cli.queue_open", n=max(len(jobs), int(runner.queue_total or 0))))

    def on_job_started(stem: str) -> None:
        _print(t("main.running", stem=stem))

    def on_job_finished(stem: str, ok: bool, msg: str) -> None:
        mark = t("main.ok") if ok else t("main.fail")
        extra = f" ({msg})" if msg and not ok else ""
        _print(f"{mark}: {stem}{extra}")

    runner.cb = BatchCallbacks(
        on_log=_print,
        on_queue=on_queue,
        on_job_started=on_job_started,
        on_job_finished=on_job_finished,
        on_storage=lambda _i: None,
        on_status_summary=lambda s: _print(s) if s else None,
        on_error=lambda e: _print(f"ERROR: {e}"),
        should_stop=lambda: stop_flag["v"],
    )
    runner.configure(settings)

    def _handle_sig(_signum, _frame) -> None:
        if stop_flag["v"]:
            return
        stop_flag["v"] = True
        runner.request_stop()
        _print(t("main.stop_req"))

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    _print(t("cli.run_start"))
    try:
        runner.run_batch()
    finally:
        save_settings(runner.settings)
        runner.close_bridges()
    _print(t("cli.run_done"))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="transcript-cli",
        description="Transcript CLI (no GUI)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_setup = sub.add_parser("setup", help="Konsolen-Setup (TUI)")
    p_setup.set_defaults(func=cmd_setup)

    p_run = sub.add_parser("run", help="Warteschlange abarbeiten")
    p_run.set_defaults(func=cmd_run)

    p_status = sub.add_parser("status", help="Offene Jobs anzeigen")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
