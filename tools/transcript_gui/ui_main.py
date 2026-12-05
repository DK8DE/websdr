#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hauptfenster der PC-Transkript-GUI (minimale Einstellungen)."""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .engines import check_engine_ready, detect_device, faster_whisper_available
from .settings import load_settings, save_settings
from .ssh_bridge import connect_and_discover
from .worker import TranscriptWorker, WorkerThread

ENGINE_LABELS = [
    ("faster_whisper", "faster-whisper — GPU/schnell (empfohlen)"),
    ("whisper_cpp", "whisper.cpp — wie auf dem Pi"),
]
MODEL_LABELS = [
    ("small", "small — beste Qualität (langsamer)"),
    ("base", "base — Kompromiss"),
    ("tiny", "tiny — schnell, schwächer"),
]


class SettingsDialog(QDialog):
    def __init__(self, settings: dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Einstellungen")
        self._s = dict(settings)
        self._discovered: dict[str, Any] = {}
        layout = QVBoxLayout(self)

        pi = QGroupBox("Raspberry Pi (SSH)")
        form = QFormLayout(pi)
        self.host = QLineEdit(str(self._s.get("pi_host") or ""))
        self.user = QLineEdit(str(self._s.get("ssh_user") or "dk8de"))
        self.password = QLineEdit(str(self._s.get("ssh_password") or ""))
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.storage_lbl = QLabel(str(self._s.get("storage_label") or "noch nicht ermittelt"))
        self.storage_lbl.setWordWrap(True)
        self.btn_connect = QPushButton("Verbinden & Speicher ermitteln")
        self.btn_connect.clicked.connect(self._on_connect)
        form.addRow("IP / Host", self.host)
        form.addRow("Benutzer (Pi)", self.user)
        form.addRow("Passwort", self.password)
        form.addRow("Speicherziel", self.storage_lbl)
        form.addRow("", self.btn_connect)
        hint = QLabel(
            "NAS wird bevorzugt, sonst USB/HDD. Audio kommt per SFTP; "
            "die Warteschlange läuft über SSH (kein separates Web-Passwort)."
        )
        hint.setWordWrap(True)
        form.addRow(hint)
        layout.addWidget(pi)

        eng = QGroupBox("Transkription (optional hier)")
        eform = QFormLayout(eng)
        self.engine = QComboBox()
        for val, lab in ENGINE_LABELS:
            self.engine.addItem(lab, val)
        eidx = self.engine.findData(str(self._s.get("engine") or "faster_whisper"))
        self.engine.setCurrentIndex(max(0, eidx))
        self.model = QComboBox()
        for val, lab in MODEL_LABELS:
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
        eform.addRow("Engine", self.engine)
        eform.addRow("Modell", self.model)
        eform.addRow("Device", self.device)
        eform.addRow("Threads", self.threads)
        eform.addRow("Sprache", self.language)
        layout.addWidget(eng)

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
            QMessageBox.warning(self, "Verbinden", "IP, Benutzer und Passwort angeben.")
            return
        self.btn_connect.setEnabled(False)
        self.storage_lbl.setText("Verbinde…")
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
                "Verbunden",
                f"Speicherziel: {label}\n\n"
                f"(NAS wird bevorzugt, sonst USB; Fallback lokal)",
            )
        except Exception as exc:  # noqa: BLE001
            self.storage_lbl.setText("Fehler")
            QMessageBox.warning(self, "Verbinden", str(exc))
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
        self.setWindowTitle("Aufzeichnen – PC-Transkript")
        self.resize(1100, 720)
        self.settings = load_settings()
        self.worker = TranscriptWorker()
        self.worker.configure(self.settings)
        self._thread: Optional[WorkerThread] = None

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)

        bar = QHBoxLayout()
        self.engine_box = QComboBox()
        for val, lab in ENGINE_LABELS:
            self.engine_box.addItem(lab, val)
        self.model_box = QComboBox()
        for val, lab in MODEL_LABELS:
            self.model_box.addItem(lab, val)
        self.device_lbl = QLabel("")
        self.btn_refresh = QPushButton("Aktualisieren")
        self.btn_start = QPushButton("Abarbeiten")
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.setEnabled(False)
        self.btn_settings = QPushButton("Einstellungen…")
        bar.addWidget(QLabel("Engine"))
        bar.addWidget(self.engine_box, 2)
        bar.addWidget(QLabel("Modell"))
        bar.addWidget(self.model_box, 2)
        bar.addWidget(self.device_lbl)
        bar.addStretch(1)
        bar.addWidget(self.btn_refresh)
        bar.addWidget(self.btn_start)
        bar.addWidget(self.btn_stop)
        bar.addWidget(self.btn_settings)
        layout.addLayout(bar)

        self.status_lbl = QLabel("")
        layout.addWidget(self.status_lbl)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Stem", "Relais", "Tag", "Dauer", "Start", "Hinweis"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 3)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont("Consolas", 9))
        layout.addWidget(self.log, 2)

        self.btn_refresh.clicked.connect(self.on_refresh)
        self.btn_start.clicked.connect(self.on_start)
        self.btn_stop.clicked.connect(self.on_stop)
        self.btn_settings.clicked.connect(self.on_settings)
        self.engine_box.currentIndexChanged.connect(self._sync_toolbar_to_settings)
        self.model_box.currentIndexChanged.connect(self._sync_toolbar_to_settings)

        self.worker.log.connect(self._append_log)
        self.worker.error.connect(self._on_error)
        self.worker.queue_updated.connect(self._fill_table)
        self.worker.storage_updated.connect(self._on_storage)
        self.worker.job_started.connect(lambda s: self.status_lbl.setText(f"Läuft: {s}"))
        self.worker.job_finished.connect(self._on_job_finished)
        self.worker.idle.connect(self._on_idle)

        self._apply_settings_to_ui()
        self._update_device_hint()

    def _apply_settings_to_ui(self) -> None:
        eidx = self.engine_box.findData(str(self.settings.get("engine") or "faster_whisper"))
        self.engine_box.setCurrentIndex(max(0, eidx))
        midx = self.model_box.findData(str(self.settings.get("model") or "small"))
        self.model_box.setCurrentIndex(max(0, midx))
        host = self.settings.get("pi_host") or "?"
        stor = self.settings.get("storage_label") or "Speicher noch nicht ermittelt"
        self.status_lbl.setText(f"Pi {host} · {stor}")

    def _sync_toolbar_to_settings(self) -> None:
        self.settings["engine"] = self.engine_box.currentData()
        self.settings["model"] = self.model_box.currentData()
        save_settings(self.settings)
        self.worker.configure(self.settings)
        self._update_device_hint()

    def _update_device_hint(self) -> None:
        eng = self.engine_box.currentData()
        if eng != "faster_whisper":
            self.device_lbl.setText("whisper.cpp (CPU)")
            return
        if not faster_whisper_available():
            self.device_lbl.setText("faster-whisper fehlt")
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
        QMessageBox.warning(self, "Fehler", msg)

    def _on_storage(self, info: dict) -> None:
        label = f"{info.get('target')}: {info.get('rec_root')}"
        self.settings["ssh_recordings_root"] = str(info.get("rec_root") or "")
        self.settings["storage_target"] = str(info.get("target") or "")
        self.settings["storage_label"] = label
        save_settings(self.settings)
        host = self.settings.get("pi_host") or "?"
        self.status_lbl.setText(f"Pi {host} · {label}")

    def _on_job_finished(self, stem: str, ok: bool, msg: str) -> None:
        mark = "OK" if ok else "FAIL"
        self.status_lbl.setText(f"{mark}: {stem}")

    def _on_idle(self) -> None:
        self.btn_start.setEnabled(True)
        self.btn_refresh.setEnabled(True)
        self.btn_stop.setEnabled(False)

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
                str(job.get("start_utc") or job.get("created_utc") or "")[:19],
                str(job.get("error") or ""),
            ]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(v))
        self.status_lbl.setText(f"{len(jobs)} offene Jobs")

    def _busy(self) -> bool:
        t = self._thread
        if t is None:
            return False
        try:
            return bool(t.isRunning())
        except RuntimeError:
            # C++-Objekt schon per deleteLater weg
            self._thread = None
            return False

    def _on_thread_finished(self) -> None:
        self._thread = None

    def _start_thread(self, mode: str) -> None:
        if self._busy():
            return
        self._sync_toolbar_to_settings()
        self.worker.configure(self.settings)
        self._thread = WorkerThread(self.worker, mode=mode)
        self._thread.finished.connect(self._on_thread_finished)
        self._thread.finished.connect(self._thread.deleteLater)
        # Aktualisieren: nur Refresh sperren – Abarbeiten bleibt nutzbar
        # Abarbeiten: Start/Refresh sperren, Stop freigeben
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

    def on_refresh(self) -> None:
        if self._need_credentials():
            QMessageBox.information(
                self,
                "Einstellungen",
                "Bitte zuerst IP, Pi-Benutzer und Passwort unter Einstellungen setzen "
                "und „Verbinden & Speicher ermitteln“ klicken.",
            )
            self.on_settings()
            return
        self._start_thread("refresh")

    def on_start(self) -> None:
        if self._need_credentials():
            QMessageBox.information(
                self,
                "Einstellungen",
                "Bitte zuerst IP, Pi-Benutzer und Passwort unter Einstellungen setzen.",
            )
            self.on_settings()
            return
        eng = self.engine_box.currentData()
        model = self.model_box.currentData()
        err = check_engine_ready(eng, model, str(self.settings.get("device") or "auto"))
        if err:
            if eng == "faster_whisper" and "nicht installiert" in err:
                alt = check_engine_ready("whisper_cpp", model, "auto")
                if not alt:
                    ret = QMessageBox.question(
                        self,
                        "Engine",
                        f"{err}\n\nAuf whisper.cpp umschalten?",
                    )
                    if ret == QMessageBox.StandardButton.Yes:
                        self.engine_box.setCurrentIndex(
                            self.engine_box.findData("whisper_cpp")
                        )
                        self._sync_toolbar_to_settings()
                    else:
                        return
                else:
                    QMessageBox.warning(self, "Engine", f"{err}\n{alt}")
                    return
            else:
                QMessageBox.warning(self, "Engine", err)
                return
        self.worker.request_stop()
        self._start_thread("batch")

    def on_stop(self) -> None:
        self.worker.request_stop()
        self._append_log("Stop angefordert…")

    def on_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.settings.update(dlg.values())
        save_settings(self.settings)
        self.worker.configure(self.settings)
        self._apply_settings_to_ui()
        self._update_device_hint()
        self._append_log("Einstellungen gespeichert.")
