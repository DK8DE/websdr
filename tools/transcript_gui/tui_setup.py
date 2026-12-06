#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Konsolen-Setup (Textual) für PC-Transkript-CLI."""

from __future__ import annotations

from typing import Any, Optional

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


def run_setup_tui() -> int:
    try:
        from textual.app import App, ComposeResult
        from textual.binding import Binding
        from textual.containers import Horizontal, Vertical, VerticalScroll
        from textual.screen import ModalScreen
        from textual.widgets import (
            Button,
            Checkbox,
            Footer,
            Header,
            Input,
            Label,
            ListItem,
            ListView,
            Select,
            Static,
        )
    except ImportError:
        print(t("cli.need_textual"), flush=True)
        return 1

    class PiEditScreen(ModalScreen[Optional[dict[str, Any]]]):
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
                    yield Button(t("cli.tui_ok"), variant="primary", id="ok")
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

    class SetupApp(App[int]):
        CSS = """
        Screen { layout: vertical; }
        #body { height: 1fr; padding: 1; }
        #pi-list { height: 12; border: solid $accent; }
        .row { height: auto; margin-top: 1; }
        .title { text-style: bold; margin-bottom: 1; }
        #status { color: $text-muted; margin-top: 1; }
        #pi-edit {
            width: 60; height: auto; border: thick $accent;
            padding: 1; background: $surface;
        }
        Select { width: 100%; margin-bottom: 1; }
        """
        BINDINGS = [
            Binding("q", "quit_nosave", show=True),
            Binding("s", "save", show=True),
        ]

        def __init__(self) -> None:
            super().__init__()
            self.settings = load_settings()
            self._pis: list[dict[str, Any]] = normalize_pis(self.settings)
            self._selected: int = -1

        def compose(self) -> ComposeResult:
            yield Header(show_clock=False)
            with VerticalScroll(id="body"):
                yield Static(t("cli.tui_title"), classes="title")
                yield Static(t("cli.tui_pis"))
                yield ListView(id="pi-list")
                with Horizontal(classes="row"):
                    yield Button(t("cli.tui_add"), id="add")
                    yield Button(t("cli.tui_edit"), id="edit")
                    yield Button(t("cli.tui_del"), id="del")
                    yield Button(t("cli.tui_test"), id="test")
                yield Static(t("cli.tui_engine"), classes="title")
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
                with Horizontal(classes="row"):
                    yield Button(t("cli.tui_save"), variant="success", id="save")
                    yield Button(t("cli.tui_quit"), id="quit")
                yield Static("", id="status")
            yield Footer()

        def on_mount(self) -> None:
            self.title = t("cli.tui_title")
            self._reload_list()

        def _reload_list(self) -> None:
            lv = self.query_one("#pi-list", ListView)
            lv.clear()
            for pi in self._pis:
                en = "✓" if pi.get("enabled") else "·"
                label = (
                    f"{en} {pi.get('name') or pi.get('host')}  "
                    f"{pi.get('user')}@{pi.get('host')}:{pi.get('port')}"
                )
                lv.append(ListItem(Label(label)))
            self._selected = -1

        def on_list_view_selected(self, event: ListView.Selected) -> None:
            idx = event.list_view.index
            self._selected = int(idx) if idx is not None else -1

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

        def action_save(self) -> None:
            self._do_save()

        def action_quit_nosave(self) -> None:
            self.exit(0)

        def _do_save(self) -> None:
            self._collect_engine()
            self.settings["pis"] = list(self._pis)
            path = save_settings(self.settings)
            self.settings = load_settings()
            self._pis = normalize_pis(self.settings)
            self._reload_list()
            n = len(enabled_pis(self.settings))
            self._set_status(t("cli.tui_saved", path=str(path), n=n))
            self.notify(t("settings.saved"))

        async def on_button_pressed(self, event: Button.Pressed) -> None:
            bid = event.button.id
            if bid == "save":
                self._do_save()
            elif bid == "quit":
                self.exit(0)
            elif bid == "add":
                result = await self.push_screen_wait(PiEditScreen())
                if result:
                    self._pis.append(result)
                    self._reload_list()
            elif bid == "edit":
                if self._selected < 0 or self._selected >= len(self._pis):
                    self.notify(t("cli.tui_select_pi"), severity="warning")
                    return
                result = await self.push_screen_wait(
                    PiEditScreen(self._pis[self._selected])
                )
                if result:
                    self._pis[self._selected] = result
                    self._reload_list()
            elif bid == "del":
                if self._selected < 0 or self._selected >= len(self._pis):
                    self.notify(t("cli.tui_select_pi"), severity="warning")
                    return
                del self._pis[self._selected]
                self._reload_list()
            elif bid == "test":
                if self._selected < 0 or self._selected >= len(self._pis):
                    self.notify(t("cli.tui_select_pi"), severity="warning")
                    return
                await self._test_pi(self._pis[self._selected])

        async def _test_pi(self, pi: dict[str, Any]) -> None:
            from .settings import pi_settings_probe
            from .ssh_bridge import connect_and_discover

            self._set_status(t("cli.tui_testing"))
            try:
                bridge, info = connect_and_discover(pi_settings_probe(pi))
                try:
                    label = f"{info.get('target')}: {info.get('rec_root')}"
                    pi["ssh_recordings_root"] = str(info.get("rec_root") or "")
                    pi["storage_target"] = str(info.get("target") or "")
                    pi["storage_label"] = label
                    self._set_status(t("cli.tui_test_ok", label=label))
                    self.notify(
                        t("cli.tui_test_ok", label=label), severity="information"
                    )
                finally:
                    bridge.close()
            except Exception as exc:  # noqa: BLE001
                self._set_status(t("cli.tui_test_fail", msg=str(exc)))
                self.notify(str(exc), severity="error")

    app = SetupApp()
    result = app.run()
    return int(result or 0)
