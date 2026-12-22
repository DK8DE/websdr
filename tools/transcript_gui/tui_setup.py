#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Konsolen-Setup (Textual) – Total-Commander-ähnliche Zwei-Panel-Oberfläche."""

from __future__ import annotations

import json
from typing import Any, Literal, Optional

from .i18n import t
from .settings import (
    DEVICES,
    MODELS,
    TRANSCRIPT_LANGS,
    enabled_pis,
    load_settings,
    new_pi_id,
    normalize_pi_entry,
    normalize_pis,
    save_settings,
)


def _engine_opts() -> list[tuple[str, str]]:
    return [
        ("faster_whisper", t("engine.fw_compact")),
        ("whisper_cpp", t("engine.cpp_compact")),
    ]


# Help body is English on purpose (short operator guide).
_HELP_TEXT_EN = """\
Transcript Setup — Help
=======================

What this screen does
---------------------
Configure which Raspberry Pi(s) to watch over SSH, and how speech-to-text
runs on this machine (engine, model, device, language, threads).

Press F10 (or s) to save. Press Q to quit. Esc closes this help;
on the main screen Esc asks to quit.


Adding a Pi (left panel)
------------------------
1. Press F2 Add (or the Add button).
2. Enter Name, Host/IP, SSH Port (usually 22), User, and Password.
3. Enable "Monitor" so the Pi is polled for new archive jobs.
4. Press F4 Test to verify SSH and discover the recordings path.
5. Press F10 Save.

You can monitor several Pis. F3 Edit / F8 Delete act on the highlighted row.


Engines — when to use which
---------------------------
• faster-whisper (GPU)
  Best choice if this PC/Pi has a working NVIDIA CUDA GPU.
  Much faster on long recordings. Needs the CUDA-capable build /
  runtime. Device: use "cuda" or "auto" (auto picks CUDA if available).

• whisper.cpp (CPU)
  Use on machines without a usable GPU, on Raspberry Pi (especially
  32-bit / armv7), or when CUDA is unavailable. Slower, but reliable.
  Device should be "cpu" (or "auto"). Threads: 2–4 on a Pi, more on a PC.


Device
------
• auto  — prefer CUDA for faster-whisper if present, else CPU
• cuda  — force GPU (faster-whisper only; ignore with whisper.cpp)
• cpu   — force CPU


Models (quality vs speed)
-------------------------
• tiny  — fastest, weakest accuracy; OK for tests / clear speech
• base  — balanced compromise for everyday use
• small — best quality of the three; slower, uses more RAM/VRAM

Start with "base". Switch to "small" if transcripts miss words;
use "tiny" only when you need maximum speed.


Language
--------
Set to the spoken language of the recordings (e.g. de, en).
Wrong language hurts accuracy.


Keys
----
F1  Help (this window)     Esc  Close help / quit ask
F2  Add Pi                 F3   Edit Pi
F4  Test SSH               F8   Delete Pi
F10 Save                   Q    Quit
"""


def run_setup_tui() -> int:
    try:
        from textual import work
        from textual.app import App, ComposeResult
        from textual.binding import Binding
        from textual.containers import Horizontal, Vertical, VerticalScroll
        from textual.screen import ModalScreen
        from textual.widgets import (
            Button,
            Checkbox,
            DataTable,
            Input,
            Label,
            Select,
            Static,
        )
    except ImportError:
        print(t("cli.need_textual"), flush=True)
        return 1

    # Teilblock-Unicode (▉▁…) fehlt oft in Pi-/SSH-Fonts → □-Tofu.
    # Nur Leerzeichen: Thumb bleibt farbig (reverse), ohne Sonderglyphs.
    from textual.scrollbar import ScrollBarRender

    ScrollBarRender.HORIZONTAL_BARS = [" "] * 8
    ScrollBarRender.VERTICAL_BARS = [" "] * 8
    ScrollBarRender.BLANK_GLYPH = " "

    class PiEditScreen(ModalScreen[Optional[dict[str, Any]]]):
        CSS = """
        PiEditScreen {
            align: center middle;
            background: #000080 70%;
            scrollbar-size-horizontal: 0;
            scrollbar-size-vertical: 1;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-corner-color: #000080;
        }
        #pi-edit {
            width: 64; height: auto; max-height: 90%;
            border: solid #c0c0c0;
            background: #000080;
            padding: 1 2;
            scrollbar-size-horizontal: 0;
            scrollbar-size-vertical: 1;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-corner-color: #000080;
        }
        #pi-edit .title {
            background: #00aaaa; color: #000000; text-style: bold;
            text-align: center; margin-bottom: 1; padding: 0 1;
        }
        #pi-edit Label { color: #ffff55; margin-top: 1; text-style: bold; }
        /* Nur Linienrahmen (kein tall/heavy → keine Block-Quadrate) */
        #pi-edit Input, #pi-edit Checkbox {
            background: #000080;
            color: #ffffff;
            border: solid #c0c0c0;
        }
        #pi-edit Input:focus, #pi-edit Checkbox:focus {
            background: #000080;
            color: #ffffff;
            border: double #00aaaa;
        }
        #pi-edit Checkbox { padding: 0 1; height: 3; }
        #pi-edit .row { height: auto; margin-top: 1; align: left middle; }
        #pi-edit Button {
            background: #00aaaa;
            color: #000000;
            border: solid #c0c0c0;
            text-style: bold;
            margin-right: 1;
            min-width: 12;
            height: 3;
        }
        #pi-edit Button:focus {
            background: #ffff55;
            color: #000000;
            border: double #ffff55;
            text-style: bold reverse;
        }
        #pi-edit Button:hover {
            background: #55ffff;
            color: #000000;
            border: solid #55ffff;
        }
        """

        def __init__(self, pi: dict[str, Any] | None = None) -> None:
            super().__init__()
            self._pi = dict(pi or {})

        def compose(self) -> ComposeResult:
            p = self._pi
            with Vertical(id="pi-edit"):
                yield Static(t("cli.tui_pi_edit"), classes="title")
                yield Label(t("settings.pi_name"))
                yield Input(str(p.get("name") or ""), id="name")
                yield Label(t("settings.host"))
                yield Input(str(p.get("host") or ""), id="host")
                yield Label(t("settings.pi_port"))
                yield Input(str(p.get("port") or 22), id="port")
                yield Label(t("settings.user"))
                yield Input(str(p.get("user") or "dk8de"), id="user")
                yield Label(t("settings.password"))
                yield Input(str(p.get("password") or ""), id="password", password=True)
                yield Checkbox(
                    t("settings.pi_enabled"),
                    value=bool(p.get("enabled", True)),
                    id="enabled",
                )
                with Horizontal(classes="row"):
                    yield Button(t("cli.tui_ok"), id="ok")
                    yield Button(t("cli.tui_cancel"), id="cancel")

        def on_button_pressed(self, event: Button.Pressed) -> None:
            if event.button.id == "cancel":
                self.dismiss(None)
                return
            name = self.query_one("#name", Input).value.strip()
            host = self.query_one("#host", Input).value.strip()
            user = self.query_one("#user", Input).value.strip() or "dk8de"
            password = self.query_one("#password", Input).value
            try:
                port = int(self.query_one("#port", Input).value.strip() or "22")
            except ValueError:
                port = 22
            enabled = self.query_one("#enabled", Checkbox).value
            if not host:
                self.app.notify(t("cli.tui_host_required"), severity="error")
                return
            out = normalize_pi_entry(
                {
                    "id": self._pi.get("id") or new_pi_id(),
                    "name": name or host,
                    "host": host,
                    "port": port,
                    "user": user,
                    "password": password,
                    "enabled": enabled,
                    "ssh_recordings_root": self._pi.get("ssh_recordings_root") or "",
                    "storage_target": self._pi.get("storage_target") or "",
                    "storage_label": self._pi.get("storage_label") or "",
                }
            )
            self.dismiss(out)

    class HelpScreen(ModalScreen[None]):
        """Kurze Hilfe (Englisch); Esc oder Close schließt."""

        CSS = """
        HelpScreen {
            align: center middle;
            background: #000080 70%;
            scrollbar-size-horizontal: 0;
            scrollbar-size-vertical: 1;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-corner-color: #000080;
        }
        #help-box {
            width: 78;
            height: 80%;
            max-height: 32;
            border: solid #c0c0c0;
            background: #000080;
            padding: 0 0 0 0;
        }
        #help-box .title {
            dock: top;
            height: 1;
            background: #00aaaa;
            color: #000000;
            text-style: bold;
            text-align: center;
            padding: 0 1;
        }
        #help-scroll {
            height: 1fr;
            padding: 1 2;
            background: #000080;
            scrollbar-size-horizontal: 0;
            scrollbar-size-vertical: 1;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
        }
        #help-body {
            width: 100%;
            height: auto;
            color: #ffffff;
            background: #000080;
        }
        #help-box .row {
            dock: bottom;
            height: 3;
            align: center middle;
            padding: 0 1;
        }
        #help-box Button {
            background: #00aaaa;
            color: #000000;
            border: solid #c0c0c0;
            text-style: bold;
            min-width: 14;
            height: 3;
        }
        #help-box Button:focus {
            background: #ffff55;
            color: #000000;
            border: double #ffff55;
        }
        """

        BINDINGS = [
            Binding("escape", "close_help", show=False),
            Binding("q", "close_help", show=False),
            Binding("f1", "close_help", show=False),
        ]

        def compose(self) -> ComposeResult:
            with Vertical(id="help-box"):
                yield Static(f" F1 {t('cli.tui_help')} ", classes="title")
                with VerticalScroll(id="help-scroll"):
                    yield Static(_HELP_TEXT_EN, id="help-body")
                with Horizontal(classes="row"):
                    yield Button(f"Esc {t('cli.tui_help_close')}", id="close")

        def on_mount(self) -> None:
            self.query_one("#close", Button).focus()

        def action_close_help(self) -> None:
            self.dismiss(None)

        def on_button_pressed(self, event: Button.Pressed) -> None:
            if event.button.id == "close":
                self.dismiss(None)

    class QuitAskScreen(ModalScreen[Optional[Literal["save", "discard"]]]):
        """Bei ungespeicherten Änderungen: Speichern / Nicht speichern / Abbrechen."""

        CSS = """
        QuitAskScreen { align: center middle; background: #000080 70%; }
        #quit-ask {
            width: 52; height: auto;
            border: solid #c0c0c0;
            background: #000080;
            padding: 1 2;
        }
        #quit-ask .title {
            background: #00aaaa; color: #000000; text-style: bold;
            text-align: center; margin-bottom: 1; padding: 0 1;
        }
        #quit-ask .msg { color: #ffffff; margin-bottom: 1; }
        #quit-ask .row { height: auto; align: left middle; }
        #quit-ask Button {
            background: #00aaaa; color: #000000; border: solid #c0c0c0;
            text-style: bold; margin-right: 1; min-width: 14; height: 3;
        }
        #quit-ask Button:focus {
            background: #ffff55; color: #000000; border: double #ffff55;
        }
        """

        def compose(self) -> ComposeResult:
            with Vertical(id="quit-ask"):
                yield Static(t("cli.tui_quit"), classes="title")
                yield Static(t("cli.tui_quit_ask"), classes="msg")
                with Horizontal(classes="row"):
                    yield Button(t("cli.tui_quit_save"), id="save")
                    yield Button(t("cli.tui_quit_discard"), id="discard")
                    yield Button(t("cli.tui_quit_abort"), id="abort")

        def on_button_pressed(self, event: Button.Pressed) -> None:
            bid = event.button.id
            if bid == "save":
                self.dismiss("save")
            elif bid == "discard":
                self.dismiss("discard")
            else:
                self.dismiss(None)

        def on_mount(self) -> None:
            self.query_one("#save", Button).focus()

    class SetupApp(App[int]):
        # Midnight-Commander-Optik: Linienrahmen (solid/double), blauer Feldgrund
        CSS = """
        Screen {
            background: #000080;
            color: #ffffff;
            /* MC-Farben; Größe pro Widget (eine Achse → kein Eckquadrat) */
            scrollbar-background: #000080;
            scrollbar-background-hover: #000080;
            scrollbar-background-active: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-color-hover: #ffffff;
            scrollbar-color-active: #00aaaa;
            scrollbar-corner-color: #000080;
        }
        #menubar {
            dock: top;
            height: 1;
            background: #00aaaa;
            color: #000000;
            text-style: bold;
            padding: 0 1;
        }
        #main { height: 1fr; layout: horizontal; }
        .panel {
            width: 1fr;
            height: 1fr;
            border: solid #c0c0c0;
            background: #000080;
        }
        .panel-title {
            dock: top;
            height: 1;
            background: #00aaaa;
            color: #000000;
            text-style: bold;
            text-align: center;
            padding: 0 1;
        }
        .panel-foot {
            dock: bottom;
            height: 1;
            background: #000080;
            color: #00aaaa;
            padding: 0 1;
        }
        /* Tabelle: nur horizontal (viele Spalten) → kein Corner-Quadrat rechts */
        #pi-table {
            height: 1fr;
            background: #000080;
            color: #ffffff;
            scrollbar-size-horizontal: 1;
            scrollbar-size-vertical: 0;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-color-hover: #ffffff;
            scrollbar-color-active: #00aaaa;
            scrollbar-corner-color: #000080;
        }
        DataTable {
            background: #000080;
            color: #ffffff;
            scrollbar-size-horizontal: 1;
            scrollbar-size-vertical: 0;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-corner-color: #000080;
        }
        DataTable > .datatable--cursor {
            background: #00aaaa;
            color: #000000;
            text-style: bold;
        }
        DataTable > .datatable--hover { background: #0000aa; color: #ffffff; }
        DataTable > .datatable--header {
            background: #000080;
            color: #ffff55;
            text-style: bold;
        }
        /* Rechts: nur vertikal → kein Corner-Quadrat unten */
        #right-scroll {
            height: 1fr;
            padding: 0 1 1 1;
            background: #000080;
            scrollbar-size-horizontal: 0;
            scrollbar-size-vertical: 1;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-color-hover: #ffffff;
            scrollbar-color-active: #00aaaa;
            scrollbar-corner-color: #000080;
        }
        #right-scroll Label {
            color: #ffff55;
            margin-top: 1;
            text-style: bold;
            background: #000080;
        }
        /* Select/Input: blauer Feldgrund, weiße Schrift – kein schwarzer Innengrund */
        #right-scroll Select, #right-scroll Input {
            width: 100%;
            background: #000080;
            color: #ffffff;
            border: solid #c0c0c0;
        }
        #right-scroll Select:focus, #right-scroll Input:focus {
            background: #000080;
            color: #ffffff;
            border: double #00aaaa;
        }
        SelectCurrent {
            background: #000080;
            color: #ffffff;
            border: solid #c0c0c0;
        }
        Select:focus > SelectCurrent {
            background: #000080;
            color: #ffffff;
            border: double #00aaaa;
        }
        SelectOverlay, OptionList {
            background: #000080;
            color: #ffffff;
            border: solid #c0c0c0;
            scrollbar-size-horizontal: 0;
            scrollbar-size-vertical: 1;
            scrollbar-background: #000080;
            scrollbar-color: #c0c0c0;
            scrollbar-corner-color: #000080;
        }
        SelectOverlay > .option-list--option-highlighted,
        OptionList > .option-list--option-highlighted {
            background: #00aaaa;
            color: #000000;
        }
        #status {
            dock: bottom;
            height: 1;
            background: #000080;
            color: #00ff00;
            padding: 0 1;
        }
        #fn-bar {
            dock: bottom;
            height: 1;
            layout: horizontal;
            background: #000080;
        }
        #fn-bar Button {
            width: 1fr;
            height: 1;
            min-width: 0;
            margin: 0 1 0 0;
            background: #00aaaa;
            color: #000000;
            border: none;
            text-style: bold;
        }
        #fn-bar Button:last-child { margin-right: 0; }
        #fn-bar Button:hover, #fn-bar Button:focus {
            background: #ffff55;
            color: #000000;
        }
        """
        # show=False → keine zweite Hilfe-Zeile (Footer entfällt)
        BINDINGS = [
            Binding("f1", "show_help", show=False),
            Binding("f2", "add_pi", show=False),
            Binding("f3", "edit_pi", show=False),
            Binding("f4", "test_pi", show=False),
            Binding("f8", "del_pi", show=False),
            Binding("f10", "save", show=False),
            Binding("q", "quit_ask", show=False),
            Binding("s", "save", show=False),
            Binding("escape", "quit_ask", show=False),
        ]

        def __init__(self) -> None:
            super().__init__()
            self.settings = load_settings()
            self._pis: list[dict[str, Any]] = normalize_pis(self.settings)
            self._selected: int = -1
            self._saved_snap: str = ""

        def compose(self) -> ComposeResult:
            yield Static(
                f"  {t('cli.tui_title')}                          ",
                id="menubar",
            )
            with Horizontal(id="main"):
                with Vertical(classes="panel", id="left"):
                    yield Static(f" {t('cli.tui_pis')} ", classes="panel-title")
                    yield DataTable(
                        id="pi-table",
                        cursor_type="row",
                        zebra_stripes=False,
                    )
                    yield Static("", id="left-foot", classes="panel-foot")
                with Vertical(classes="panel", id="right"):
                    yield Static(f" {t('cli.tui_engine')} ", classes="panel-title")
                    with VerticalScroll(id="right-scroll"):
                        yield Label(t("main.engine"))
                        yield Select(
                            [(lab, val) for val, lab in _engine_opts()],
                            value=str(self.settings.get("engine") or "faster_whisper"),
                            id="engine",
                            allow_blank=False,
                        )
                        yield Label(t("main.model"))
                        yield Select(
                            [(m, m) for m in MODELS],
                            value=str(self.settings.get("model") or "small"),
                            id="model",
                            allow_blank=False,
                        )
                        yield Label(t("settings.device"))
                        yield Select(
                            [(d, d) for d in DEVICES],
                            value=str(self.settings.get("device") or "auto"),
                            id="device",
                            allow_blank=False,
                        )
                        yield Label(t("main.language"))
                        yield Select(
                            [(x, x) for x in TRANSCRIPT_LANGS],
                            value=str(self.settings.get("language") or "de"),
                            id="language",
                            allow_blank=False,
                        )
                        yield Label(t("settings.threads"))
                        yield Input(str(self.settings.get("threads") or 4), id="threads")
                    yield Static("", id="right-foot", classes="panel-foot")
            yield Static("", id="status")
            with Horizontal(id="fn-bar"):
                yield Button(f"F1 {t('cli.tui_help')}", id="help")
                yield Button(f"F2 {t('cli.tui_add')}", id="add")
                yield Button(f"F3 {t('cli.tui_edit')}", id="edit")
                yield Button(f"F4 {t('cli.tui_test')}", id="test")
                yield Button(f"F8 {t('cli.tui_del')}", id="del")
                yield Button(f"F10 {t('cli.tui_save')}", id="save")
                yield Button(f"Q {t('cli.tui_quit')}", id="quit")

        def on_mount(self) -> None:
            self.title = t("cli.tui_title")
            table = self.query_one("#pi-table", DataTable)
            table.add_columns(
                "·",
                t("settings.pi_name"),
                "Host",
                "User",
                "Port",
                "Pfad",
            )
            self._reload_list()
            self._saved_snap = self._snapshot()
            table.focus()

        def _snapshot(self) -> str:
            """Aktueller Zustand zum Dirty-Vergleich."""
            try:
                self._collect_engine()
            except Exception:
                pass
            payload = {
                "pis": self._pis,
                "engine": self.settings.get("engine"),
                "model": self.settings.get("model"),
                "device": self.settings.get("device"),
                "language": self.settings.get("language"),
                "threads": self.settings.get("threads"),
            }
            return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)

        def _is_dirty(self) -> bool:
            return self._snapshot() != self._saved_snap

        def _reload_list(self) -> None:
            table = self.query_one("#pi-table", DataTable)
            table.clear()
            for pi in self._pis:
                en = "✓" if pi.get("enabled") else "·"
                path = str(pi.get("storage_label") or pi.get("ssh_recordings_root") or "—")
                if len(path) > 28:
                    path = path[:25] + "…"
                table.add_row(
                    en,
                    str(pi.get("name") or pi.get("host") or ""),
                    str(pi.get("host") or ""),
                    str(pi.get("user") or ""),
                    str(pi.get("port") or 22),
                    path,
                )
            self._selected = 0 if self._pis else -1
            if self._pis:
                table.move_cursor(row=0)
            n = len(self._pis)
            foot = self.query_one("#left-foot", Static)
            foot.update(f" {n} Pi(s) ")
            self.query_one("#right-foot", Static).update(
                f" {self.settings.get('engine')}/{self.settings.get('model')} "
            )

        def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
            if event.cursor_row is None:
                self._selected = -1
            else:
                self._selected = int(event.cursor_row)

        def _collect_engine(self) -> None:
            eng = self.query_one("#engine", Select).value
            model = self.query_one("#model", Select).value
            device = self.query_one("#device", Select).value
            lang = self.query_one("#language", Select).value
            if eng != Select.BLANK:
                self.settings["engine"] = str(eng)
            if model != Select.BLANK:
                self.settings["model"] = str(model)
            if device != Select.BLANK:
                self.settings["device"] = str(device)
            if lang != Select.BLANK:
                self.settings["language"] = str(lang)
            try:
                self.settings["threads"] = max(
                    1,
                    min(16, int(self.query_one("#threads", Input).value.strip() or "4")),
                )
            except ValueError:
                self.settings["threads"] = 4

        def _set_status(self, msg: str) -> None:
            self.query_one("#status", Static).update(msg)

        def _sel_ok(self) -> bool:
            if self._selected < 0 or self._selected >= len(self._pis):
                self.notify(t("cli.tui_select_pi"), severity="warning")
                return False
            return True

        def action_save(self) -> None:
            self._do_save()

        def action_quit_ask(self) -> None:
            self._quit_ask()

        def action_add_pi(self) -> None:
            self._add_pi()

        def action_edit_pi(self) -> None:
            self._edit_pi()

        def action_del_pi(self) -> None:
            self._del_pi()

        def action_test_pi(self) -> None:
            self._test_pi_action()

        def action_show_help(self) -> None:
            self._show_help()

        def _do_save(self, *, quiet: bool = False) -> None:
            self._collect_engine()
            self.settings["pis"] = [dict(p) for p in self._pis]
            path = save_settings(self.settings)
            self.settings = load_settings()
            self._pis = normalize_pis(self.settings)
            self._reload_list()
            self._saved_snap = self._snapshot()
            n = len(enabled_pis(self.settings))
            msg = t("cli.tui_saved", path=str(path), n=n)
            self._set_status(msg)
            if not quiet:
                self.notify(t("settings.saved"))

        def _del_pi(self) -> None:
            if not self._sel_ok():
                return
            del self._pis[self._selected]
            self._reload_list()

        def on_button_pressed(self, event: Button.Pressed) -> None:
            bid = event.button.id
            if bid == "help":
                self._show_help()
            elif bid == "save":
                self._do_save()
            elif bid == "quit":
                self._quit_ask()
            elif bid == "add":
                self._add_pi()
            elif bid == "edit":
                self._edit_pi()
            elif bid == "del":
                self._del_pi()
            elif bid == "test":
                self._test_pi_action()

        @work
        async def _show_help(self) -> None:
            await self.push_screen_wait(HelpScreen())

        @work
        async def _quit_ask(self) -> None:
            if not self._is_dirty():
                self.exit(0)
                return
            choice = await self.push_screen_wait(QuitAskScreen())
            if choice == "save":
                self._do_save(quiet=True)
                self.exit(0)
            elif choice == "discard":
                self.exit(0)
            # None = Abbrechen → im Setup bleiben

        @work
        async def _add_pi(self) -> None:
            result = await self.push_screen_wait(PiEditScreen())
            if result:
                self._pis.append(result)
                self._reload_list()

        @work
        async def _edit_pi(self) -> None:
            if not self._sel_ok():
                return
            result = await self.push_screen_wait(PiEditScreen(self._pis[self._selected]))
            if result:
                self._pis[self._selected] = result
                self._reload_list()

        def _test_pi_action(self) -> None:
            if not self._sel_ok():
                return
            self._collect_engine()
            self.settings["pis"] = [dict(p) for p in self._pis]
            self._test_pi(self._pis[self._selected])

        @work(exclusive=True, thread=True)
        def _test_pi(self, pi: dict[str, Any]) -> None:
            from .settings import pi_settings_probe
            from .ssh_bridge import connect_and_discover

            if not str(pi.get("password") or "").strip():
                msg = t("cli.tui_need_password")

                def _nopw() -> None:
                    self._set_status(msg)
                    self.notify(msg, severity="warning")

                self.call_from_thread(_nopw)
                return

            self.call_from_thread(self._set_status, t("cli.tui_testing"))
            try:
                bridge, info = connect_and_discover(
                    pi_settings_probe(pi, self.settings)
                )
                try:
                    label = f"{info.get('target')}: {info.get('rec_root')}"
                    pi["ssh_recordings_root"] = str(info.get("rec_root") or "")
                    pi["storage_target"] = str(info.get("target") or "")
                    pi["storage_label"] = label

                    def _ok() -> None:
                        self._set_status(t("cli.tui_test_ok", label=label))
                        self.notify(
                            t("cli.tui_test_ok", label=label), severity="information"
                        )
                        self._reload_list()

                    self.call_from_thread(_ok)
                finally:
                    bridge.close()
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)

                def _fail() -> None:
                    self._set_status(t("cli.tui_test_fail", msg=msg))
                    self.notify(msg, severity="error")

                self.call_from_thread(_fail)

    app = SetupApp()
    result = app.run()
    return int(result or 0)
