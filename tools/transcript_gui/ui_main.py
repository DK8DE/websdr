#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hauptfenster der PC-Transkript-GUI (Multi-Pi)."""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import QDate, QObject, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QFont, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .batch_runner import config_is_ready
from .engines import ensure_engine_ready
from .i18n import set_locale, t
from .settings import (
    enabled_pis,
    load_settings,
    new_pi_id,
    normalize_pi_entry,
    normalize_pis,
    pi_settings_probe,
    save_settings,
)
from .ssh_bridge import connect_and_discover
from .version import get_local_version
from .worker import TranscriptWorker, WorkerThread


def _beta_range_label(day_from: str, day_to: str) -> str:
    if day_from and day_to:
        return f"{day_from} … {day_to}"
    if day_from:
        return t("main.beta_range_from_only", day=day_from)
    if day_to:
        return t("main.beta_range_to_only", day=day_to)
    return t("main.beta_range_all")


class BetaRequeueDialog(QDialog):
    """Zeitraum (UTC-Tag der Aufnahme) für die Beta-Neuberechnung."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("main.beta_requeue_title"))
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        hint = QLabel(t("main.beta_range_hint"))
        hint.setWordWrap(True)
        lay.addWidget(hint)

        today = QDate.currentDate()
        self.chk_all = QCheckBox(t("main.beta_range_all_chk"))
        lay.addWidget(self.chk_all)

        form = QFormLayout()
        self.d_from = QDateEdit(today.addDays(-7))
        self.d_to = QDateEdit(today)
        for d in (self.d_from, self.d_to):
            d.setCalendarPopup(True)
            d.setDisplayFormat("yyyy-MM-dd")
        form.addRow(t("main.beta_range_from"), self.d_from)
        form.addRow(t("main.beta_range_to"), self.d_to)
        lay.addLayout(form)

        self.chk_empty = QCheckBox(t("main.beta_include_empty"))
        self.chk_empty.setToolTip(t("main.beta_include_empty_tip"))
        lay.addWidget(self.chk_empty)

        relay_hint = QLabel(t("main.beta_relay_hint"))
        relay_hint.setWordWrap(True)
        lay.addWidget(relay_hint)

        self.chk_all.toggled.connect(self._on_all_toggled)

        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _on_all_toggled(self, on: bool) -> None:
        self.d_from.setEnabled(not on)
        self.d_to.setEnabled(not on)

    def _accept(self) -> None:
        if not self.chk_all.isChecked() and self.d_from.date() > self.d_to.date():
            QMessageBox.warning(
                self, t("main.beta_requeue_title"), t("main.beta_range_invalid")
            )
            return
        self.accept()

    def values(self) -> dict[str, Any]:
        if self.chk_all.isChecked():
            day_from = day_to = ""
        else:
            day_from = self.d_from.date().toString("yyyy-MM-dd")
            day_to = self.d_to.date().toString("yyyy-MM-dd")
        return {
            "day_from": day_from,
            "day_to": day_to,
            "include_empty": bool(self.chk_empty.isChecked()),
        }


class _UpdateCheckWorker(QObject):
    finished = Signal(object)

    def run(self) -> None:
        try:
            from .update_check import check_for_update

            self.finished.emit(check_for_update())
        except Exception:  # noqa: BLE001
            self.finished.emit(None)


def _engine_labels(*, compact: bool) -> list[tuple[str, str]]:
    if compact:
        return [
            ("faster_whisper", t("engine.fw_compact")),
            ("whisper_cpp", t("engine.cpp_compact")),
        ]
    return [
        ("faster_whisper", t("engine.fw_full")),
        ("whisper_cpp", t("engine.cpp_full")),
    ]


def _model_labels(*, compact: bool) -> list[tuple[str, str]]:
    if compact:
        return [
            ("small", t("model.small_compact")),
            ("base", t("model.base_compact")),
            ("tiny", t("model.tiny_compact")),
        ]
    return [
        ("small", t("model.small_full")),
        ("base", t("model.base_full")),
        ("tiny", t("model.tiny_full")),
    ]


def _lang_labels() -> list[tuple[str, str]]:
    return [
        ("de", t("settings.lang_de")),
        ("en", t("settings.lang_en")),
    ]


def _is_dark_palette(widget: QWidget) -> bool:
    c = widget.palette().color(QPalette.ColorRole.Window)
    return int(c.lightness()) < 128


def _meta_label_style(widget: QWidget, *, weight: int = 600, size_px: int | None = None) -> str:
    fg = "#d6d6d6" if _is_dark_palette(widget) else "#111111"
    parts = [f"color: {fg};", f"font-weight: {weight};"]
    if size_px:
        parts.append(f"font-size: {size_px}px;")
    return " ".join(parts)


def _refill_combo(box: QComboBox, items: list[tuple[str, str]], current: Any) -> None:
    box.blockSignals(True)
    box.clear()
    for val, lab in items:
        box.addItem(lab, val)
    idx = box.findData(current)
    box.setCurrentIndex(max(0, idx))
    box.blockSignals(False)


class PiEditDialog(QDialog):
    def __init__(self, pi: dict[str, Any] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("settings.pi_edit_title"))
        self._id = str((pi or {}).get("id") or new_pi_id())
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(str((pi or {}).get("name") or ""))
        self.host = QLineEdit(str((pi or {}).get("host") or ""))
        self.user = QLineEdit(str((pi or {}).get("user") or "dk8de"))
        self.password = QLineEdit(str((pi or {}).get("password") or ""))
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(int((pi or {}).get("port") or 22))
        self.enabled = QCheckBox(t("settings.pi_enabled"))
        self.enabled.setChecked(bool((pi or {}).get("enabled", True)))
        form.addRow(t("settings.pi_name"), self.name)
        form.addRow(t("settings.host"), self.host)
        form.addRow(t("settings.user"), self.user)
        form.addRow(t("settings.password"), self.password)
        form.addRow(t("settings.pi_port"), self.port)
        form.addRow(self.enabled)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict[str, Any] | None:
        return normalize_pi_entry(
            {
                "id": self._id,
                "name": self.name.text().strip() or self.host.text().strip(),
                "host": self.host.text().strip(),
                "user": self.user.text().strip() or "dk8de",
                "password": self.password.text(),
                "port": int(self.port.value()),
                "enabled": bool(self.enabled.isChecked()),
            }
        )


class SettingsDialog(QDialog):
    def __init__(self, settings: dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("settings.title"))
        self.resize(640, 560)
        self._s = dict(settings)
        self._pis: list[dict[str, Any]] = [dict(p) for p in normalize_pis(self._s)]
        layout = QVBoxLayout(self)

        pi = QGroupBox(t("settings.pi_group"))
        pv = QVBoxLayout(pi)
        self.pi_table = QTableWidget(0, 5)
        self.pi_table.setHorizontalHeaderLabels(
            [
                t("settings.col_name"),
                t("settings.col_host"),
                t("settings.col_user"),
                t("settings.col_enabled"),
                t("settings.col_storage"),
            ]
        )
        self.pi_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pi_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.pi_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pi_table.verticalHeader().setVisible(False)
        hdr = self.pi_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        pv.addWidget(self.pi_table)
        row = QHBoxLayout()
        self.btn_pi_add = QPushButton(t("settings.pi_add"))
        self.btn_pi_edit = QPushButton(t("settings.pi_edit"))
        self.btn_pi_del = QPushButton(t("settings.pi_del"))
        self.btn_pi_test = QPushButton(t("settings.pi_test"))
        for b in (self.btn_pi_add, self.btn_pi_edit, self.btn_pi_del, self.btn_pi_test):
            row.addWidget(b)
        row.addStretch(1)
        pv.addLayout(row)
        hint = QLabel(t("settings.pi_hint"))
        hint.setWordWrap(True)
        pv.addWidget(hint)
        layout.addWidget(pi)

        self.btn_pi_add.clicked.connect(self._on_pi_add)
        self.btn_pi_edit.clicked.connect(self._on_pi_edit)
        self.btn_pi_del.clicked.connect(self._on_pi_del)
        self.btn_pi_test.clicked.connect(self._on_pi_test)
        self.pi_table.doubleClicked.connect(lambda *_: self._on_pi_edit())

        eng = QGroupBox(t("settings.eng_group"))
        eform = QFormLayout(eng)
        self.engine = QComboBox()
        for val, lab in _engine_labels(compact=False):
            self.engine.addItem(lab, val)
        eidx = self.engine.findData(str(self._s.get("engine") or "faster_whisper"))
        self.engine.setCurrentIndex(max(0, eidx))
        self.model = QComboBox()
        for val, lab in _model_labels(compact=False):
            self.model.addItem(lab, val)
        midx = self.model.findData(str(self._s.get("model") or "small"))
        self.model.setCurrentIndex(max(0, midx))
        self.device = QComboBox()
        for val, lab in (("auto", "auto"), ("cuda", "cuda"), ("cpu", "cpu")):
            self.device.addItem(lab, val)
        didx = self.device.findData(str(self._s.get("device") or "auto"))
        self.device.setCurrentIndex(max(0, didx))
        self.threads = QSpinBox()
        self.threads.setRange(1, 16)
        self.threads.setValue(int(self._s.get("threads") or 4))
        self.language = QComboBox()
        for val, lab in _lang_labels():
            self.language.addItem(lab, val)
        lidx = self.language.findData(str(self._s.get("language") or "de"))
        self.language.setCurrentIndex(max(0, lidx))
        self.ui_lang = QComboBox()
        for val, key in (
            ("system", "settings.ui_lang_system"),
            ("de", "settings.ui_lang_de"),
            ("en", "settings.ui_lang_en"),
        ):
            self.ui_lang.addItem(t(key), val)
        uidx = self.ui_lang.findData(str(self._s.get("ui_lang") or "system"))
        self.ui_lang.setCurrentIndex(max(0, uidx))
        eform.addRow(t("settings.engine"), self.engine)
        eform.addRow(t("settings.model"), self.model)
        eform.addRow(t("settings.device"), self.device)
        eform.addRow(t("settings.threads"), self.threads)
        eform.addRow(t("settings.language"), self.language)
        eform.addRow(t("settings.ui_lang"), self.ui_lang)
        layout.addWidget(eng)

        auto = QGroupBox(t("settings.auto_group"))
        aform = QFormLayout(auto)
        self.auto_enabled = QCheckBox(t("settings.auto_enable"))
        self.auto_enabled.setChecked(bool(self._s.get("auto_process_enabled")))
        self.auto_threshold = QSpinBox()
        self.auto_threshold.setRange(1, 500)
        self.auto_threshold.setValue(int(self._s.get("auto_process_threshold") or 4))
        self.auto_threshold.setSuffix(t("settings.auto_suffix_jobs"))
        self.refresh_sec = QSpinBox()
        self.refresh_sec.setRange(5, 120)
        self.refresh_sec.setValue(int(self._s.get("auto_refresh_sec") or 10))
        self.refresh_sec.setSuffix(t("settings.refresh_suffix"))
        aform.addRow(self.auto_enabled)
        aform.addRow(t("settings.auto_threshold"), self.auto_threshold)
        aform.addRow(t("settings.refresh"), self.refresh_sec)
        ahint = QLabel(t("settings.auto_hint"))
        ahint.setWordWrap(True)
        aform.addRow(ahint)
        layout.addWidget(auto)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._reload_pi_table()

    def _reload_pi_table(self) -> None:
        self.pi_table.setRowCount(0)
        for pi in self._pis:
            r = self.pi_table.rowCount()
            self.pi_table.insertRow(r)
            vals = [
                str(pi.get("name") or ""),
                str(pi.get("host") or ""),
                str(pi.get("user") or ""),
                t("settings.yes") if pi.get("enabled") else t("settings.no"),
                str(pi.get("storage_label") or "—"),
            ]
            for c, v in enumerate(vals):
                self.pi_table.setItem(r, c, QTableWidgetItem(v))

    def _selected_pi_index(self) -> int:
        rows = self.pi_table.selectionModel().selectedRows()
        if not rows:
            return -1
        return int(rows[0].row())

    def _on_pi_add(self) -> None:
        dlg = PiEditDialog(None, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        if not vals:
            QMessageBox.warning(self, t("settings.pi_edit_title"), t("settings.connect_need"))
            return
        self._pis.append(vals)
        self._reload_pi_table()

    def _on_pi_edit(self) -> None:
        idx = self._selected_pi_index()
        if idx < 0 or idx >= len(self._pis):
            return
        dlg = PiEditDialog(self._pis[idx], self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        if not vals:
            QMessageBox.warning(self, t("settings.pi_edit_title"), t("settings.connect_need"))
            return
        # keep storage fields
        for k in ("ssh_recordings_root", "storage_target", "storage_label"):
            if self._pis[idx].get(k) and not vals.get(k):
                vals[k] = self._pis[idx].get(k)
        if not str(vals.get("password") or "").strip() and str(
            self._pis[idx].get("password") or ""
        ).strip():
            vals["password"] = self._pis[idx].get("password")
        self._pis[idx] = vals
        self._reload_pi_table()

    def _on_pi_del(self) -> None:
        idx = self._selected_pi_index()
        if idx < 0 or idx >= len(self._pis):
            return
        name = self._pis[idx].get("name") or self._pis[idx].get("host")
        ret = QMessageBox.question(
            self, t("settings.pi_del"), t("settings.pi_del_confirm", name=name)
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        del self._pis[idx]
        self._reload_pi_table()

    def _on_pi_test(self) -> None:
        idx = self._selected_pi_index()
        if idx < 0 or idx >= len(self._pis):
            QMessageBox.information(self, t("settings.connect_title"), t("settings.pi_select"))
            return
        pi = self._pis[idx]
        probe = pi_settings_probe(pi, self._s)
        if not probe.get("pi_host") or not probe.get("ssh_user"):
            QMessageBox.warning(self, t("settings.connect_title"), t("settings.connect_need"))
            return
        if not str(probe.get("ssh_password") or "").strip() and not str(
            probe.get("ssh_key_path") or ""
        ).strip():
            QMessageBox.warning(
                self,
                t("settings.connect_title"),
                t("settings.connect_need"),
            )
            return
        self.btn_pi_test.setEnabled(False)
        try:
            bridge, info = connect_and_discover(probe)
            bridge.close()
            label = f"{info.get('target')}: {info.get('rec_root')}"
            pi["ssh_recordings_root"] = str(info.get("rec_root") or "")
            pi["storage_target"] = str(info.get("target") or "")
            pi["storage_label"] = label
            self._reload_pi_table()
            QMessageBox.information(
                self,
                t("settings.connected_title"),
                t("settings.connected_body", label=label),
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, t("settings.connect_title"), str(exc))
        finally:
            self.btn_pi_test.setEnabled(True)

    def values(self) -> dict[str, Any]:
        return {
            "pis": [dict(p) for p in self._pis],
            "audio_mode": "ssh",
            "engine": self.engine.currentData(),
            "model": self.model.currentData(),
            "device": self.device.currentData(),
            "threads": int(self.threads.value()),
            "language": self.language.currentData() or "de",
            "ui_lang": self.ui_lang.currentData() or "system",
            "auto_process_enabled": bool(self.auto_enabled.isChecked()),
            "auto_process_threshold": int(self.auto_threshold.value()),
            "auto_refresh_sec": int(self.refresh_sec.value()),
        }


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(t("app.title_ver", version=get_local_version()))
        self.resize(640, 740)
        self.setMinimumWidth(520)
        self.settings = load_settings()
        set_locale(str(self.settings.get("ui_lang") or "system"))
        self.setWindowTitle(t("app.title_ver", version=get_local_version()))
        self.worker = TranscriptWorker()
        self.worker.configure(self.settings)
        self._thread: Optional[WorkerThread] = None
        self._update_thread: Optional[QThread] = None
        self._last_queue_count = 0
        self._queue_total = 0
        self._quiet_errors = False
        self._auto_kick_pending = False
        self._halt_auto = False  # Stop: Auto startet nicht von allein neu
        self._last_status_summary = ""

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.ctrl = QGroupBox(t("main.control"))
        ctrl_l = QVBoxLayout(self.ctrl)
        ctrl_l.setSpacing(6)

        eng_row = QFormLayout()
        eng_row.setContentsMargins(0, 0, 0, 0)
        eng_row.setHorizontalSpacing(8)
        eng_row.setVerticalSpacing(4)
        self.engine_box = QComboBox()
        for val, lab in _engine_labels(compact=True):
            self.engine_box.addItem(lab, val)
        self.engine_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.model_box = QComboBox()
        for val, lab in _model_labels(compact=True):
            self.model_box.addItem(lab, val)
        self.model_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.lang_box = QComboBox()
        for val, lab in _lang_labels():
            self.lang_box.addItem(lab, val)
        self.lang_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._engine_row_label = QLabel(t("main.engine"))
        self._model_row_label = QLabel(t("main.model"))
        self._lang_row_label = QLabel(t("main.language"))
        eng_row.addRow(self._engine_row_label, self.engine_box)
        eng_row.addRow(self._model_row_label, self.model_box)
        eng_row.addRow(self._lang_row_label, self.lang_box)
        ctrl_l.addLayout(eng_row)

        meta_row = QHBoxLayout()
        self.queue_count_lbl = QLabel(t("main.open_dash"))
        self.queue_count_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        meta_row.addStretch(1)
        meta_row.addWidget(self.queue_count_lbl)
        ctrl_l.addLayout(meta_row)

        auto_row = QHBoxLayout()
        self.auto_chk = QCheckBox(t("main.auto"))
        self.auto_chk.setToolTip(t("main.auto_tip"))
        self.auto_threshold = QSpinBox()
        self.auto_threshold.setRange(1, 500)
        self.auto_threshold.setFixedWidth(64)
        self.auto_threshold.setToolTip(t("main.auto_thr_tip"))
        self.auto_status_lbl = QLabel("")
        self.auto_ab_lbl = QLabel(t("main.ab"))
        self.auto_offen_lbl = QLabel(t("main.offen"))
        auto_row.addWidget(self.auto_chk)
        auto_row.addWidget(self.auto_ab_lbl)
        auto_row.addWidget(self.auto_threshold)
        auto_row.addWidget(self.auto_offen_lbl)
        auto_row.addStretch(1)
        auto_row.addWidget(self.auto_status_lbl)
        ctrl_l.addLayout(auto_row)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        ctrl_l.addWidget(line)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.btn_refresh = QPushButton(t("main.refresh"))
        self.btn_start = QPushButton(t("main.start"))
        self.btn_stop = QPushButton(t("main.stop"))
        self.btn_stop.setEnabled(False)
        self.btn_settings = QPushButton(t("main.settings"))
        self.btn_beta_requeue = QPushButton(t("main.beta_requeue"))
        self.btn_beta_requeue.setToolTip(t("main.beta_requeue_tip"))
        for b in (self.btn_refresh, self.btn_start, self.btn_stop):
            b.setMinimumHeight(28)
            btn_row.addWidget(b, 1)
        ctrl_l.addLayout(btn_row)
        self.btn_settings.setMinimumHeight(28)
        self.btn_beta_requeue.setMinimumHeight(28)
        ctrl_l.addWidget(self.btn_settings)
        ctrl_l.addWidget(self.btn_beta_requeue)
        layout.addWidget(self.ctrl)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)
        self._apply_meta_label_styles()

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            [
                t("main.col_pi"),
                t("main.col_stem"),
                t("main.col_relay"),
                t("main.col_day"),
                t("main.col_dur"),
                t("main.col_start"),
            ]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, 3)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        self.log.setMaximumHeight(180)
        self.log.setPlaceholderText(t("main.log_ph"))
        layout.addWidget(self.log, 1)

        self.btn_refresh.clicked.connect(self.on_refresh)
        self.btn_start.clicked.connect(lambda: self.on_start(silent=False))
        self.btn_stop.clicked.connect(self.on_stop)
        self.btn_settings.clicked.connect(self.on_settings)
        self.btn_beta_requeue.clicked.connect(self.on_beta_requeue)
        self.engine_box.currentIndexChanged.connect(self._sync_toolbar_to_settings)
        self.model_box.currentIndexChanged.connect(self._sync_toolbar_to_settings)
        self.lang_box.currentIndexChanged.connect(self._sync_toolbar_to_settings)
        self.auto_chk.toggled.connect(self._on_auto_toggled)
        self.auto_threshold.valueChanged.connect(self._on_auto_threshold_changed)

        self.worker.log.connect(self._append_log)
        self.worker.error.connect(self._on_error)
        self.worker.queue_total.connect(self._on_queue_total)
        self.worker.queue_updated.connect(self._fill_table)
        self.worker.storage_updated.connect(self._on_storage)
        self.worker.status_summary.connect(self._on_status_summary)
        self.worker.job_started.connect(
            lambda s: self.status_lbl.setText(t("main.running", stem=s))
        )
        self.worker.job_finished.connect(self._on_job_finished)
        self.worker.idle.connect(self._on_idle)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._on_poll_tick)

        self._apply_settings_to_ui()
        self._restart_poll_timer()
        if not self._need_credentials():
            QTimer.singleShot(400, self._silent_refresh)
        QTimer.singleShot(900, self._start_update_check)

    def _start_update_check(self) -> None:
        if self._update_thread is not None:
            return
        thread = QThread(self)
        worker = _UpdateCheckWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_update_check_done)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda: setattr(self, "_update_thread", None))
        self._update_thread = thread
        thread.start()

    def _on_update_check_done(self, info: object) -> None:
        if info is None:
            return
        newer = getattr(info, "newer", False)
        if not newer:
            return
        local = str(getattr(info, "local_version", "") or "")
        remote = str(getattr(info, "remote_version", "") or "")
        url = str(getattr(info, "html_url", "") or "")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(t("update.available_title"))
        box.setText(t("update.available_body", local=local, remote=remote))
        open_btn = box.addButton(t("update.open_release"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(t("update.later"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is open_btn and url:
            QDesktopServices.openUrl(QUrl(url))

    def _retranslate_ui(self) -> None:
        self.setWindowTitle(t("app.title_ver", version=get_local_version()))
        self.ctrl.setTitle(t("main.control"))
        self._engine_row_label.setText(t("main.engine"))
        self._model_row_label.setText(t("main.model"))
        self._lang_row_label.setText(t("main.language"))
        cur_e = self.engine_box.currentData()
        cur_m = self.model_box.currentData()
        cur_l = self.lang_box.currentData()
        _refill_combo(self.engine_box, _engine_labels(compact=True), cur_e)
        _refill_combo(self.model_box, _model_labels(compact=True), cur_m)
        _refill_combo(self.lang_box, _lang_labels(), cur_l)
        self.auto_chk.setText(t("main.auto"))
        self.auto_chk.setToolTip(t("main.auto_tip"))
        self.auto_threshold.setToolTip(t("main.auto_thr_tip"))
        self.auto_ab_lbl.setText(t("main.ab"))
        self.auto_offen_lbl.setText(t("main.offen"))
        self.btn_refresh.setText(t("main.refresh"))
        self.btn_start.setText(t("main.start"))
        self.btn_stop.setText(t("main.stop"))
        self.btn_settings.setText(t("main.settings"))
        self.btn_beta_requeue.setText(t("main.beta_requeue"))
        self.btn_beta_requeue.setToolTip(t("main.beta_requeue_tip"))
        self.log.setPlaceholderText(t("main.log_ph"))
        self.table.setHorizontalHeaderLabels(
            [
                t("main.col_pi"),
                t("main.col_stem"),
                t("main.col_relay"),
                t("main.col_day"),
                t("main.col_dur"),
                t("main.col_start"),
            ]
        )
        self.queue_count_lbl.setText(t("main.open_count", n=self._last_queue_count))
        self._update_auto_status()
        self._apply_settings_to_ui()

    def _apply_meta_label_styles(self) -> None:
        self.queue_count_lbl.setStyleSheet(_meta_label_style(self, weight=700, size_px=13))
        self.auto_status_lbl.setStyleSheet(_meta_label_style(self, weight=600))
        self.status_lbl.setStyleSheet(_meta_label_style(self, weight=600))
        muted = _meta_label_style(self, weight=500)
        self.auto_ab_lbl.setStyleSheet(muted)
        self.auto_offen_lbl.setStyleSheet(muted)

    def changeEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtCore import QEvent

        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            self._apply_meta_label_styles()

    def _pi_status_text(self) -> str:
        pis = enabled_pis(self.settings)
        if not pis:
            return t("main.no_pis")
        if len(pis) == 1:
            p = pis[0]
            stor = p.get("storage_label") or self.settings.get("storage_label") or "—"
            return t("main.status_pi", host=p.get("name") or p.get("host"), stor=stor)
        return t("main.status_multi", n=len(pis))

    def _apply_settings_to_ui(self) -> None:
        eidx = self.engine_box.findData(str(self.settings.get("engine") or "faster_whisper"))
        self.engine_box.setCurrentIndex(max(0, eidx))
        midx = self.model_box.findData(str(self.settings.get("model") or "small"))
        self.model_box.setCurrentIndex(max(0, midx))
        lidx = self.lang_box.findData(str(self.settings.get("language") or "de"))
        self.lang_box.setCurrentIndex(max(0, lidx))
        self.auto_chk.blockSignals(True)
        self.auto_threshold.blockSignals(True)
        self.auto_chk.setChecked(bool(self.settings.get("auto_process_enabled")))
        self.auto_threshold.setValue(int(self.settings.get("auto_process_threshold") or 4))
        self.auto_chk.blockSignals(False)
        self.auto_threshold.blockSignals(False)
        self.status_lbl.setText(self._pi_status_text())
        self._update_auto_status()

    def _sync_toolbar_to_settings(self) -> None:
        self.settings["engine"] = self.engine_box.currentData()
        self.settings["model"] = self.model_box.currentData()
        self.settings["language"] = self.lang_box.currentData() or "de"
        self.settings["auto_process_enabled"] = bool(self.auto_chk.isChecked())
        self.settings["auto_process_threshold"] = int(self.auto_threshold.value())
        save_settings(self.settings)
        self.worker.configure(self.settings)
        self._update_auto_status()

    def _on_auto_toggled(self, checked: bool) -> None:
        self.settings["auto_process_enabled"] = bool(checked)
        save_settings(self.settings)
        self.worker.configure(self.settings)
        if checked:
            # Auto wieder einschalten = Pause nach Stop aufheben
            self._halt_auto = False
        self._update_auto_status()
        state = t("main.auto_on") if checked else t("main.auto_off_word")
        self._append_log(
            t("main.auto_log", state=state, thr=self.auto_threshold.value())
        )
        if checked:
            self._maybe_auto_start()

    def _on_auto_threshold_changed(self, value: int) -> None:
        self.settings["auto_process_threshold"] = int(value)
        save_settings(self.settings)
        self.worker.configure(self.settings)
        self._update_auto_status()
        if self.auto_chk.isChecked():
            self._maybe_auto_start()

    def _update_auto_status(self) -> None:
        thr = int(self.auto_threshold.value())
        n = self._last_queue_count
        if self._halt_auto and self.auto_chk.isChecked():
            self.auto_status_lbl.setText(t("main.auto_paused"))
        elif self.auto_chk.isChecked():
            self.auto_status_lbl.setText(
                t("main.auto_wait", thr=thr) if n < thr else t("main.auto_active", thr=thr)
            )
        else:
            self.auto_status_lbl.setText(t("main.auto_off"))

    def _restart_poll_timer(self) -> None:
        sec = int(self.settings.get("auto_refresh_sec") or 10)
        self._poll_timer.stop()
        self._poll_timer.start(max(5, sec) * 1000)

    def _append_log(self, msg: str) -> None:
        self.log.append(msg)

    def _on_error(self, msg: str) -> None:
        self._append_log(f"ERROR: {msg}")
        if not self._quiet_errors:
            QMessageBox.warning(self, t("main.error_title"), msg)

    def _on_storage(self, info: dict) -> None:
        pi_id = str(info.get("pi_id") or "")
        label = f"{info.get('target')}: {info.get('rec_root')}"
        pis = normalize_pis(self.settings)
        for p in pis:
            if pi_id and p.get("id") == pi_id:
                p["ssh_recordings_root"] = str(info.get("rec_root") or "")
                p["storage_target"] = str(info.get("target") or "")
                p["storage_label"] = label
                break
        self.settings["pis"] = pis
        save_settings(self.settings)
        self.status_lbl.setText(self._pi_status_text())

    def _on_status_summary(self, text: str) -> None:
        self._last_status_summary = text
        if not self._busy():
            self.status_lbl.setText(text or self._pi_status_text())

    def _on_job_finished(self, stem: str, ok: bool, msg: str) -> None:
        mark = t("main.ok") if ok else t("main.fail")
        self.status_lbl.setText(f"{mark}: {stem}")

    def _on_idle(self) -> None:
        self.btn_start.setEnabled(True)
        self.btn_refresh.setEnabled(True)
        self.btn_beta_requeue.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self._quiet_errors = False
        QTimer.singleShot(200, self._maybe_auto_start)

    def _fill_table(self, jobs: list) -> None:
        self.table.setRowCount(0)
        for job in jobs:
            r = self.table.rowCount()
            self.table.insertRow(r)
            dur = float(job.get("duration_s") or 0)
            dur_s = f"{dur:.0f}s" if dur else "—"
            vals = [
                str(job.get("pi_name") or job.get("pi_host") or "—"),
                str(job.get("stem") or ""),
                str(job.get("relay_name") or job.get("relay") or ""),
                str(job.get("day") or ""),
                dur_s,
                str(job.get("start_utc") or job.get("created_utc") or "")[:16].replace(
                    "T", " "
                ),
            ]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(v))
        # Tabelle zeigt max. 500; Zähler/Auto-Schwelle nutzen die echte Gesamtzahl
        n = max(len(jobs), int(self._queue_total or 0))
        self._last_queue_count = n
        self.queue_count_lbl.setText(t("main.open_count", n=n))
        pis_n = len(enabled_pis(self.settings))
        line = t("main.status_jobs_multi", n=n, pis=pis_n)
        if self._last_status_summary:
            line = self._last_status_summary
        self.status_lbl.setText(line)
        self._update_auto_status()
        if not self._busy():
            QTimer.singleShot(0, self._maybe_auto_start)

    def _on_queue_total(self, n: int) -> None:
        self._queue_total = max(0, int(n))

    def _busy(self) -> bool:
        th = self._thread
        if th is None:
            return False
        try:
            return bool(th.isRunning())
        except RuntimeError:
            self._thread = None
            return False

    def _on_thread_finished(self) -> None:
        self._thread = None

    def _start_thread(
        self,
        mode: str,
        *,
        quiet: bool = False,
        requeue_opts: Optional[dict[str, Any]] = None,
    ) -> None:
        if self._busy():
            return
        self._sync_toolbar_to_settings()
        self.worker.configure(self.settings)
        self._quiet_errors = quiet
        self._thread = WorkerThread(self.worker, mode=mode, requeue_opts=requeue_opts)
        self._thread.finished.connect(self._on_thread_finished)
        self._thread.finished.connect(self._thread.deleteLater)
        if mode == "batch":
            self.btn_start.setEnabled(False)
            self.btn_refresh.setEnabled(False)
            self.btn_beta_requeue.setEnabled(False)
            self.btn_stop.setEnabled(True)
        else:
            self.btn_refresh.setEnabled(False)
            self.btn_beta_requeue.setEnabled(mode != "beta_requeue")
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)
        self._thread.start()

    def _need_credentials(self) -> bool:
        return not config_is_ready(self.settings)

    def _silent_refresh(self) -> None:
        if self._busy() or self._need_credentials():
            return
        self._start_thread("refresh", quiet=True)

    def _on_poll_tick(self) -> None:
        if self._busy() or self._need_credentials():
            return
        self._silent_refresh()

    def _maybe_auto_start(self) -> None:
        if self._auto_kick_pending or self._halt_auto:
            return
        if not self.auto_chk.isChecked():
            return
        if self._busy() or self._need_credentials():
            return
        thr = int(self.auto_threshold.value())
        if self._last_queue_count < thr:
            return
        self._auto_kick_pending = True
        try:
            self._append_log(
                t("main.auto_kick", n=self._last_queue_count, thr=thr)
            )
            self.on_start(silent=True)
        finally:
            self._auto_kick_pending = False

    def on_refresh(self) -> None:
        if self._need_credentials():
            QMessageBox.information(
                self,
                t("main.need_settings_title"),
                t("main.need_settings_body"),
            )
            self.on_settings()
            return
        self._start_thread("refresh", quiet=False)

    def on_start(self, *, silent: bool = False) -> None:
        if self._need_credentials():
            if silent:
                return
            QMessageBox.information(
                self,
                t("main.need_settings_title"),
                t("main.need_settings_short"),
            )
            self.on_settings()
            return
        if self._busy():
            return
        if not silent:
            self._halt_auto = False
            self._update_auto_status()
        eng = self.engine_box.currentData()
        model = self.model_box.currentData()
        device = str(self.settings.get("device") or "auto")
        if not silent and eng == "whisper_cpp":
            self._append_log(t("eng.fetch_start"))
        err = ensure_engine_ready(
            eng, model, device, fetch=True, progress=self._append_log
        )
        if err:
            if silent:
                self._append_log(t("main.auto_stopped", err=err))
                return
            fw_missing = (
                "faster-whisper" in err.lower()
                or "nicht installiert" in err.lower()
                or "not installed" in err.lower()
            )
            if eng == "faster_whisper" and fw_missing:
                self._append_log(t("eng.fetch_start"))
                alt = ensure_engine_ready(
                    "whisper_cpp", model, "auto", fetch=True, progress=self._append_log
                )
                if not alt:
                    ret = QMessageBox.question(
                        self,
                        t("main.engine_title"),
                        t("main.engine_switch", err=err),
                    )
                    if ret == QMessageBox.StandardButton.Yes:
                        self.engine_box.setCurrentIndex(
                            self.engine_box.findData("whisper_cpp")
                        )
                        self._sync_toolbar_to_settings()
                    else:
                        return
                else:
                    QMessageBox.warning(
                        self, t("main.engine_title"), f"{err}\n{alt}"
                    )
                    return
            else:
                QMessageBox.warning(self, t("main.engine_title"), err)
                return
        self._start_thread("batch", quiet=silent)

    def on_stop(self) -> None:
        self._halt_auto = True
        self.worker.request_stop()
        self._update_auto_status()
        self._append_log(t("main.stop_req"))

    def on_beta_requeue(self) -> None:
        if self._need_credentials():
            QMessageBox.information(
                self, t("main.need_settings_title"), t("main.need_settings_body")
            )
            return
        if self._thread is not None and self._thread.isRunning():
            QMessageBox.information(
                self, t("main.beta_requeue_title"), t("main.beta_requeue_busy")
            )
            return
        dlg = BetaRequeueDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        opts = dlg.values()
        ret = QMessageBox.question(
            self,
            t("main.beta_requeue_title"),
            t(
                "main.beta_requeue_confirm",
                range=_beta_range_label(opts["day_from"], opts["day_to"]),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._append_log(
            t(
                "main.beta_requeue_start",
                range=_beta_range_label(opts["day_from"], opts["day_to"]),
            )
        )
        self._start_thread("beta_requeue", quiet=False, requeue_opts=opts)

    def on_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_vals = dlg.values()
        old_lang = str(self.settings.get("ui_lang") or "system")
        self.settings.update(new_vals)
        save_settings(self.settings)
        self.settings = load_settings()
        self.worker.configure(self.settings)
        new_lang = str(self.settings.get("ui_lang") or "system")
        if new_lang != old_lang:
            set_locale(new_lang)
            self._retranslate_ui()
        else:
            self._apply_settings_to_ui()
        self._restart_poll_timer()
        self._append_log(t("settings.saved"))
        if not self._need_credentials():
            self._silent_refresh()
