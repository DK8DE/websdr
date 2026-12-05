#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hauptfenster der PC-Transkript-GUI (minimale Einstellungen)."""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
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

from .engines import detect_device, ensure_engine_ready, faster_whisper_available
from .i18n import set_locale, t
from .settings import load_settings, save_settings
from .ssh_bridge import connect_and_discover
from .worker import TranscriptWorker, WorkerThread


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


class SettingsDialog(QDialog):
    def __init__(self, settings: dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("settings.title"))
        self._s = dict(settings)
        self._discovered: dict[str, Any] = {}
        layout = QVBoxLayout(self)

        pi = QGroupBox(t("settings.pi_group"))
        form = QFormLayout(pi)
        self.host = QLineEdit(str(self._s.get("pi_host") or ""))
        self.user = QLineEdit(str(self._s.get("ssh_user") or "dk8de"))
        self.password = QLineEdit(str(self._s.get("ssh_password") or ""))
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.storage_lbl = QLabel(
            str(self._s.get("storage_label") or t("settings.storage_unknown"))
        )
        self.storage_lbl.setWordWrap(True)
        self.btn_connect = QPushButton(t("settings.connect"))
        self.btn_connect.clicked.connect(self._on_connect)
        form.addRow(t("settings.host"), self.host)
        form.addRow(t("settings.user"), self.user)
        form.addRow(t("settings.password"), self.password)
        form.addRow(t("settings.storage"), self.storage_lbl)
        form.addRow("", self.btn_connect)
        hint = QLabel(t("settings.pi_hint"))
        hint.setWordWrap(True)
        form.addRow(hint)
        layout.addWidget(pi)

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
        self.language = QLineEdit(str(self._s.get("language") or "de"))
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

    def _on_connect(self) -> None:
        host = self.host.text().strip()
        user = self.user.text().strip()
        pw = self.password.text()
        if not host or not user or not pw:
            QMessageBox.warning(
                self, t("settings.connect_title"), t("settings.connect_need")
            )
            return
        self.btn_connect.setEnabled(False)
        self.storage_lbl.setText(t("settings.connecting"))
        try:
            probe = {
                "pi_host": host,
                "ssh_user": user,
                "ssh_password": pw,
                "ssh_port": 22,
            }
            bridge, info = connect_and_discover(probe)
            bridge.close()
            self._discovered = info
            label = f"{info.get('target')}: {info.get('rec_root')}"
            self.storage_lbl.setText(label)
            QMessageBox.information(
                self,
                t("settings.connected_title"),
                t("settings.connected_body", label=label),
            )
        except Exception as exc:  # noqa: BLE001
            self.storage_lbl.setText(t("settings.error"))
            QMessageBox.warning(self, t("settings.connect_title"), str(exc))
        finally:
            self.btn_connect.setEnabled(True)

    def values(self) -> dict[str, Any]:
        out = {
            "pi_host": self.host.text().strip(),
            "ssh_user": self.user.text().strip() or "dk8de",
            "ssh_password": self.password.text(),
            "ssh_port": 22,
            "audio_mode": "ssh",
            "engine": self.engine.currentData(),
            "model": self.model.currentData(),
            "device": self.device.currentData(),
            "threads": int(self.threads.value()),
            "language": self.language.text().strip() or "de",
            "ui_lang": self.ui_lang.currentData() or "system",
            "auto_process_enabled": bool(self.auto_enabled.isChecked()),
            "auto_process_threshold": int(self.auto_threshold.value()),
            "auto_refresh_sec": int(self.refresh_sec.value()),
        }
        if self._discovered:
            out["ssh_recordings_root"] = str(self._discovered.get("rec_root") or "")
            out["storage_target"] = str(self._discovered.get("target") or "")
            out["storage_label"] = (
                f"{self._discovered.get('target')}: {self._discovered.get('rec_root')}"
            )
        elif self._s.get("ssh_recordings_root"):
            out["ssh_recordings_root"] = self._s.get("ssh_recordings_root")
            out["storage_target"] = self._s.get("storage_target")
            out["storage_label"] = self._s.get("storage_label")
        return out


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(t("app.title"))
        self.resize(560, 720)
        self.setMinimumWidth(480)
        self.settings = load_settings()
        set_locale(str(self.settings.get("ui_lang") or "system"))
        self.worker = TranscriptWorker()
        self.worker.configure(self.settings)
        self._thread: Optional[WorkerThread] = None
        self._last_queue_count = 0
        self._quiet_errors = False
        self._auto_kick_pending = False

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
        self._eng_form = eng_row
        self._engine_row_label = QLabel(t("main.engine"))
        self._model_row_label = QLabel(t("main.model"))
        eng_row.addRow(self._engine_row_label, self.engine_box)
        eng_row.addRow(self._model_row_label, self.model_box)
        ctrl_l.addLayout(eng_row)

        meta_row = QHBoxLayout()
        self.device_lbl = QLabel("")
        self.queue_count_lbl = QLabel(t("main.open_dash"))
        self.queue_count_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        meta_row.addWidget(self.device_lbl, 1)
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
        for b in (self.btn_refresh, self.btn_start, self.btn_stop):
            b.setMinimumHeight(28)
            btn_row.addWidget(b, 1)
        ctrl_l.addLayout(btn_row)
        self.btn_settings.setMinimumHeight(28)
        ctrl_l.addWidget(self.btn_settings)
        layout.addWidget(self.ctrl)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)
        self._apply_meta_label_styles()

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            [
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
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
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
        self.engine_box.currentIndexChanged.connect(self._sync_toolbar_to_settings)
        self.model_box.currentIndexChanged.connect(self._sync_toolbar_to_settings)
        self.auto_chk.toggled.connect(self._on_auto_toggled)
        self.auto_threshold.valueChanged.connect(self._on_auto_threshold_changed)

        self.worker.log.connect(self._append_log)
        self.worker.error.connect(self._on_error)
        self.worker.queue_updated.connect(self._fill_table)
        self.worker.storage_updated.connect(self._on_storage)
        self.worker.job_started.connect(
            lambda s: self.status_lbl.setText(t("main.running", stem=s))
        )
        self.worker.job_finished.connect(self._on_job_finished)
        self.worker.idle.connect(self._on_idle)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._on_poll_tick)

        self._apply_settings_to_ui()
        self._update_device_hint()
        self._restart_poll_timer()
        if not self._need_credentials():
            QTimer.singleShot(400, self._silent_refresh)

    def _retranslate_ui(self) -> None:
        """UI-Texte nach Sprachwechsel ohne Neustart."""
        self.setWindowTitle(t("app.title"))
        self.ctrl.setTitle(t("main.control"))
        self._engine_row_label.setText(t("main.engine"))
        self._model_row_label.setText(t("main.model"))
        cur_e = self.engine_box.currentData()
        cur_m = self.model_box.currentData()
        _refill_combo(self.engine_box, _engine_labels(compact=True), cur_e)
        _refill_combo(self.model_box, _model_labels(compact=True), cur_m)
        self.auto_chk.setText(t("main.auto"))
        self.auto_chk.setToolTip(t("main.auto_tip"))
        self.auto_threshold.setToolTip(t("main.auto_thr_tip"))
        self.auto_ab_lbl.setText(t("main.ab"))
        self.auto_offen_lbl.setText(t("main.offen"))
        self.btn_refresh.setText(t("main.refresh"))
        self.btn_start.setText(t("main.start"))
        self.btn_stop.setText(t("main.stop"))
        self.btn_settings.setText(t("main.settings"))
        self.log.setPlaceholderText(t("main.log_ph"))
        self.table.setHorizontalHeaderLabels(
            [
                t("main.col_stem"),
                t("main.col_relay"),
                t("main.col_day"),
                t("main.col_dur"),
                t("main.col_start"),
            ]
        )
        self.queue_count_lbl.setText(t("main.open_count", n=self._last_queue_count))
        self._update_auto_status()
        self._update_device_hint()
        self._apply_settings_to_ui()

    def _apply_meta_label_styles(self) -> None:
        self.device_lbl.setStyleSheet(_meta_label_style(self, weight=600))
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

    def _apply_settings_to_ui(self) -> None:
        eidx = self.engine_box.findData(str(self.settings.get("engine") or "faster_whisper"))
        self.engine_box.setCurrentIndex(max(0, eidx))
        midx = self.model_box.findData(str(self.settings.get("model") or "small"))
        self.model_box.setCurrentIndex(max(0, midx))
        self.auto_chk.blockSignals(True)
        self.auto_threshold.blockSignals(True)
        self.auto_chk.setChecked(bool(self.settings.get("auto_process_enabled")))
        self.auto_threshold.setValue(int(self.settings.get("auto_process_threshold") or 4))
        self.auto_chk.blockSignals(False)
        self.auto_threshold.blockSignals(False)
        host = self.settings.get("pi_host") or "?"
        stor = self.settings.get("storage_label") or t("main.storage_unknown")
        self.status_lbl.setText(t("main.status_pi", host=host, stor=stor))
        self._update_auto_status()

    def _sync_toolbar_to_settings(self) -> None:
        self.settings["engine"] = self.engine_box.currentData()
        self.settings["model"] = self.model_box.currentData()
        self.settings["auto_process_enabled"] = bool(self.auto_chk.isChecked())
        self.settings["auto_process_threshold"] = int(self.auto_threshold.value())
        save_settings(self.settings)
        self.worker.configure(self.settings)
        self._update_device_hint()
        self._update_auto_status()

    def _on_auto_toggled(self, checked: bool) -> None:
        self.settings["auto_process_enabled"] = bool(checked)
        save_settings(self.settings)
        self.worker.configure(self.settings)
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
        if self.auto_chk.isChecked():
            self.auto_status_lbl.setText(
                t("main.auto_wait", thr=thr) if n < thr else t("main.auto_active", thr=thr)
            )
        else:
            self.auto_status_lbl.setText(t("main.auto_off"))

    def _restart_poll_timer(self) -> None:
        sec = int(self.settings.get("auto_refresh_sec") or 10)
        self._poll_timer.stop()
        self._poll_timer.start(max(5, sec) * 1000)

    def _update_device_hint(self) -> None:
        eng = self.engine_box.currentData()
        if eng != "faster_whisper":
            self.device_lbl.setText(t("main.device_cpp"))
            return
        if not faster_whisper_available():
            self.device_lbl.setText(t("main.device_fw_missing"))
            return
        try:
            dev, ctype = detect_device(str(self.settings.get("device") or "auto"))
            self.device_lbl.setText(f"{dev} / {ctype}")
        except Exception as exc:  # noqa: BLE001
            self.device_lbl.setText(str(exc)[:40])

    def _append_log(self, msg: str) -> None:
        self.log.append(msg)

    def _on_error(self, msg: str) -> None:
        self._append_log(f"ERROR: {msg}")
        if not self._quiet_errors:
            QMessageBox.warning(self, t("main.error_title"), msg)

    def _on_storage(self, info: dict) -> None:
        label = f"{info.get('target')}: {info.get('rec_root')}"
        self.settings["ssh_recordings_root"] = str(info.get("rec_root") or "")
        self.settings["storage_target"] = str(info.get("target") or "")
        self.settings["storage_label"] = label
        save_settings(self.settings)
        host = self.settings.get("pi_host") or "?"
        self.status_lbl.setText(t("main.status_pi", host=host, stor=label))

    def _on_job_finished(self, stem: str, ok: bool, msg: str) -> None:
        mark = t("main.ok") if ok else t("main.fail")
        self.status_lbl.setText(f"{mark}: {stem}")

    def _on_idle(self) -> None:
        self.btn_start.setEnabled(True)
        self.btn_refresh.setEnabled(True)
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
        n = len(jobs)
        self._last_queue_count = n
        self.queue_count_lbl.setText(t("main.open_count", n=n))
        host = self.settings.get("pi_host") or "?"
        stor = self.settings.get("storage_label") or ""
        line = t("main.status_jobs", n=n, host=host)
        if stor:
            line += f" · {stor}"
        self.status_lbl.setText(line)
        self._update_auto_status()
        if not self._busy():
            QTimer.singleShot(0, self._maybe_auto_start)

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

    def _start_thread(self, mode: str, *, quiet: bool = False) -> None:
        if self._busy():
            return
        self._sync_toolbar_to_settings()
        self.worker.configure(self.settings)
        self._quiet_errors = quiet
        self._thread = WorkerThread(self.worker, mode=mode)
        self._thread.finished.connect(self._on_thread_finished)
        self._thread.finished.connect(self._thread.deleteLater)
        if mode == "batch":
            self.btn_start.setEnabled(False)
            self.btn_refresh.setEnabled(False)
            self.btn_stop.setEnabled(True)
        else:
            self.btn_refresh.setEnabled(False)
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)
        self._thread.start()

    def _need_credentials(self) -> bool:
        if not str(self.settings.get("pi_host") or "").strip():
            return True
        if not str(self.settings.get("ssh_user") or "").strip():
            return True
        if not str(self.settings.get("ssh_password") or ""):
            return True
        return False

    def _silent_refresh(self) -> None:
        if self._busy() or self._need_credentials():
            return
        self._start_thread("refresh", quiet=True)

    def _on_poll_tick(self) -> None:
        if self._busy() or self._need_credentials():
            return
        self._silent_refresh()

    def _maybe_auto_start(self) -> None:
        if self._auto_kick_pending:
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
        eng = self.engine_box.currentData()
        model = self.model_box.currentData()
        device = str(self.settings.get("device") or "auto")
        # Fehlende Parts (whisper-cli/Modelle) automatisch nachziehen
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
        self.worker.request_stop()
        self._append_log(t("main.stop_req"))

    def on_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_vals = dlg.values()
        old_lang = str(self.settings.get("ui_lang") or "system")
        self.settings.update(new_vals)
        save_settings(self.settings)
        self.worker.configure(self.settings)
        new_lang = str(self.settings.get("ui_lang") or "system")
        if new_lang != old_lang:
            set_locale(new_lang)
            self._retranslate_ui()
        else:
            self._apply_settings_to_ui()
            self._update_device_hint()
        self._restart_poll_timer()
        self._append_log(t("settings.saved"))
        if not self._need_credentials():
            self._silent_refresh()
