"""
gui_update.py — Кнопка версии в строке состояния и окно «Обновление программы».

* При запуске (через 10 с, в фоне, не чаще раза в сутки, если включено) программа спрашивает
  GitHub, нет ли новой версии. Есть — кнопка версии подсвечивается: «⬆ Обновление 1.1.0».
* Клик по кнопке — окно: текущая и новая версия, что нового, «Обновить сейчас»,
  «Пропустить версию», автопроверка и **выбор любой версии из репозитория** (включая откат).
* Установка: скачивание (с прогрессом) → программа закрывается → новые файлы ставятся
  отдельным процессом (с резервной копией и откатом при ошибке) → программа запускается снова.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSplitter,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

import updater
from version import APP_NAME, REPO, VERSION


class UpdateChecker:
    """Фоновая проверка: результат забирает GUI-таймер (никаких вызовов Qt из потока)."""

    def __init__(self) -> None:
        self.info: Optional[updater.UpdateInfo] = None
        self.error = ""
        self.busy = False
        self.checked_at = 0.0

    def start(self) -> None:
        if self.busy:
            return
        self.busy = True

        def run():
            try:
                self.info, self.error = updater.check(), ""
            except Exception as exc:
                self.info, self.error = None, str(exc)
            self.checked_at = time.time()
            self.busy = False
        threading.Thread(target=run, daemon=True, name="update-check").start()


class UpdateButton(QPushButton):
    """Кнопка в строке состояния: «v1.0.0» или «⬆ Обновление 1.1.0»."""

    def __init__(self, parent_window, can_quit: Callable[[], str], last_check_get: Callable[[], float],
                 last_check_set: Callable[[float], None], auto_get: Callable[[], bool] = lambda: True):
        super().__init__(f"v{VERSION}")
        self.win = parent_window
        self.can_quit = can_quit
        self.last_get, self.last_set = last_check_get, last_check_set
        self.checker = UpdateChecker()
        self.setFlat(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.clear_highlight()
        self.clicked.connect(self.open_dialog)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._poll)
        if REPO and not REPO.startswith("OWNER/") and auto_get() and time.time() - self.last_get() > 20 * 3600:
            QTimer.singleShot(10000, self._auto_check)

    def _auto_check(self) -> None:
        cfg = getattr(self.win, "cfg", None)
        if cfg is not None and not getattr(cfg, "update_auto", True):
            return
        self.checker.start()
        self._timer.start()

    def _is_ignored(self, version: str) -> bool:
        cfg = getattr(self.win, "cfg", None)
        return version in (getattr(cfg, "update_ignored", None) or [])

    def _poll(self) -> None:
        if self.checker.busy:
            return
        self._timer.stop()
        self.last_set(self.checker.checked_at)
        info = self.checker.info
        if info is not None and info.newer and not self._is_ignored(info.version):
            self.setText(f"⬆ Обновление {info.version}")
            self.setToolTip(f"Доступна версия {info.version}. Клик — подробности и установка")
            self.setStyleSheet("QPushButton{padding:2px 10px;color:#1b1705;background:#f7c948;border:none;"
                               "border-radius:4px;font-weight:800}")
        else:
            self.clear_highlight()

    def clear_highlight(self) -> None:
        self.setText(f"v{VERSION}")
        self.setStyleSheet("QPushButton{padding:2px 8px;color:#7f8b97;border:none;background:transparent}"
                           "QPushButton:hover{color:#e6eaee}")
        self.setToolTip(f"{APP_NAME} {VERSION}. Клик — проверить обновления и выбрать версию")

    def open_dialog(self) -> None:
        UpdateDialog(self, self.win).exec()


# ══════════════════════════════════════════════════════════════════════════════
# Выбор версии из репозитория GitHub (обновление или откат)
# ══════════════════════════════════════════════════════════════════════════════
class VersionPickerDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Версии {APP_NAME} — GitHub ({REPO})")
        self.resize(680, 440)
        self.chosen: Optional[updater.UpdateInfo] = None
        self._versions: list[updater.UpdateInfo] = []

        lay = QVBoxLayout(self)
        self.status = QLabel("Загружаю список версий с GitHub…")
        lay.addWidget(self.status)
        split = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Версия", "Тип", "Дата", ""])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        split.addWidget(self.table)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setPlaceholderText("Описание изменений выбранной версии")
        split.addWidget(self.notes)
        split.setSizes([220, 160])
        lay.addWidget(split, 1)

        row = QHBoxLayout()
        row.addStretch(1)
        self.install_btn = QPushButton("Установить выбранную")
        self.install_btn.setEnabled(False)
        self.install_btn.clicked.connect(self._accept)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        row.addWidget(self.install_btn)
        row.addWidget(cancel)
        lay.addLayout(row)

        self.table.itemSelectionChanged.connect(self._selected)
        self._loader = UpdateChecker()
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(150)
        self._poll_timer.timeout.connect(self._poll)
        self._start_load()

    def _start_load(self) -> None:
        if self._loader.busy:
            return
        self._loader.busy = True

        def run():
            try:
                self._loader.info, self._loader.error = updater.list_versions(REPO), ""
            except Exception as exc:
                self._loader.info, self._loader.error = None, str(exc)
            self._loader.busy = False
        threading.Thread(target=run, daemon=True, name="version-list").start()
        self._poll_timer.start()

    def _poll(self) -> None:
        if self._loader.busy:
            return
        self._poll_timer.stop()
        if self._loader.error:
            self.status.setText(f"Не удалось загрузить список: {self._loader.error}")
            return
        self._versions = self._loader.info or []
        self.table.setRowCount(len(self._versions))
        for i, v in enumerate(self._versions):
            if v.version == VERSION:
                mark = " ← установлена"
            elif v.newer:
                mark = "новее"
            else:
                mark = "можно откатиться"
            vals = [f"v{v.version}{mark}", "релиз" if v.kind == "release" else "тег", v.published or "—"]
            for c, text in enumerate(vals):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(Qt.UserRole, v)
                self.table.setItem(i, c, item)
        self.status.setText(f"Найдено версий: {len(self._versions)}. Выберите нужную — даже более старую, чем текущая.")

    def _selected(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._versions):
            self.install_btn.setEnabled(False)
            return
        v = self._versions[row]
        self.notes.setPlainText(v.notes or "(описание изменений не указано)")
        same = v.version == VERSION
        self.install_btn.setEnabled(not same)
        self.install_btn.setText("Уже установлена" if same else
                                 (f"Обновиться до {v.version}" if v.newer else f"Откатиться до {v.version}"))

    def _accept(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._versions):
            v = self._versions[row]
            if v.version != VERSION:
                self.chosen = v
                self.accept()


class UpdateDialog(QDialog):
    def __init__(self, button: UpdateButton, parent=None):
        super().__init__(parent)
        self.button = button
        self.setWindowTitle(f"Обновление — {APP_NAME}")
        lay = QVBoxLayout(self)
        self.head = QLabel(f"<b>{APP_NAME}</b> — установлена версия <b>{VERSION}</b>")
        lay.addWidget(self.head)
        self.state = QLabel("Проверяю GitHub…")
        self.state.setWordWrap(True)
        lay.addWidget(self.state)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.hide()
        lay.addWidget(self.notes, 1)
        self.bar = QProgressBar()
        self.bar.hide()
        lay.addWidget(self.bar)

        row = QHBoxLayout()
        self.page_btn = QPushButton("Страница на GitHub")
        self.page_btn.clicked.connect(self._open_page)
        row.addWidget(self.page_btn)
        self.versions_btn = QPushButton("Выбрать версию…")
        self.versions_btn.setToolTip("Список всех версий на GitHub — обновиться или откатиться на старую")
        self.versions_btn.clicked.connect(self._pick_version)
        row.addWidget(self.versions_btn)
        self.skip_btn = QPushButton("Пропустить версию")
        self.skip_btn.setToolTip("Не подсвечивать эту версию как доступную для обновления")
        self.skip_btn.setEnabled(False)
        self.skip_btn.clicked.connect(self._skip)
        row.addWidget(self.skip_btn)
        row.addStretch(1)
        self.update_btn = QPushButton("Обновить сейчас")
        self.update_btn.setEnabled(False)
        self.update_btn.clicked.connect(self._update)
        row.addWidget(self.update_btn)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        lay.addLayout(row)

        self.auto_chk = QCheckBox("Проверять обновления автоматически при запуске")
        cfg = getattr(self.button.win, "cfg", None)
        self.auto_chk.setChecked(bool(getattr(cfg, "update_auto", True)))
        self.auto_chk.toggled.connect(self._auto_toggled)
        lay.addWidget(self.auto_chk)

        self.resize(640, 440)
        self._info: Optional[updater.UpdateInfo] = None
        self._dl: dict = {}
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._poll)
        self.button.checker.start()
        self._timer.start()

    def _open_page(self) -> None:
        url = self._info.page if self._info and self._info.page else f"https://github.com/{REPO}/releases"
        QDesktopServices.openUrl(QUrl(url))

    def _auto_toggled(self, on: bool) -> None:
        cfg = getattr(self.button.win, "cfg", None)
        if cfg is not None:
            cfg.update_auto = bool(on)
            save = getattr(self.button.win, "_schedule_save", None)
            if callable(save):
                save()

    def _skip(self) -> None:
        if self._info is None:
            return
        cfg = getattr(self.button.win, "cfg", None)
        if cfg is not None:
            ignored = list(getattr(cfg, "update_ignored", []) or [])
            if self._info.version not in ignored:
                ignored.append(self._info.version)
            cfg.update_ignored = ignored
            save = getattr(self.button.win, "_schedule_save", None)
            if callable(save):
                save()
        self.button.clear_highlight()
        self.state.setText(f"Версия {self._info.version} пропущена — подсветка обновления отключена. "
                           "Выбрать её вручную можно кнопкой «Выбрать версию…».")
        self.update_btn.setEnabled(False)
        self.skip_btn.setEnabled(False)

    def _pick_version(self) -> None:
        dlg = VersionPickerDialog(self)
        if dlg.exec() and dlg.chosen is not None:
            self._info = dlg.chosen
            self._show_info(self._info)

    def _show_info(self, info: updater.UpdateInfo) -> None:
        self._info = info
        self.notes.setPlainText(info.notes or "(описание изменений не указано)")
        self.notes.show()
        if info.older:
            self.state.setText(f"Выбрана более старая версия <b>{info.version}</b> — будет выполнен <b>откат</b>. "
                               "Перед заменой файлов создаётся резервная копия.")
            self.update_btn.setText(f"Откатиться до {info.version}")
        else:
            self.state.setText(f"Выбрана версия <b>{info.version}</b>. Настройки и ваши файлы сохранятся.")
            self.update_btn.setText(f"Обновить до {info.version}")
        self.update_btn.setEnabled(info.version != VERSION)
        self.skip_btn.setEnabled(info.newer and not self.button._is_ignored(info.version))

    def _poll(self) -> None:
        if self._dl:
            d = self._dl
            if d.get("total"):
                self.bar.setMaximum(d["total"])
                self.bar.setValue(d.get("done", 0))
            if "result" in d or "error" in d:
                self._timer.stop()
                self._finish_download()
            return
        ch = self.button.checker
        if ch.busy:
            return
        self._timer.stop()
        self.button._poll()
        info = ch.info
        if info is None:
            self.state.setText(f"Не удалось проверить: {ch.error}")
            return
        self._info = info
        if not info.newer:
            self.state.setText(f"У вас последняя версия ({VERSION}). Кнопка «Выбрать версию…» позволяет откатиться.")
            return
        if self.button._is_ignored(info.version):
            self.state.setText(f"Доступна версия <b>{info.version}</b> (вы её пропустили).")
        else:
            self.state.setText(f"Доступна новая версия <b>{info.version}</b>. Настройки и ваши файлы сохранятся.")
        self._show_info(info)

    def _update(self) -> None:
        busy = self.button.can_quit()
        if busy:
            QMessageBox.information(self, "Обновление", busy)
            return
        if self._info is None or self._info.version == VERSION:
            return
        self.update_btn.setEnabled(False)
        self.state.setText("Скачиваю обновление…")
        self.bar.setValue(0)
        self.bar.show()
        d = self._dl = {"done": 0, "total": 0}

        def progress(done, total):
            d["done"], d["total"] = done, total

        def run():
            try:
                d["result"] = updater.download(self._info, progress)
            except Exception as exc:
                d["error"] = str(exc)
        threading.Thread(target=run, daemon=True, name="update-download").start()
        self._timer.start()

    def _finish_download(self) -> None:
        d = self._dl
        if "error" in d:
            self.state.setText(f"Скачать не удалось: {d['error']}")
            self.update_btn.setEnabled(True)
            self._dl = {}
            return
        src: Path = d["result"]
        if QMessageBox.question(self, "Обновление", f"Версия {self._info.version} скачана.\n\n"
                                "Программа закроется, обновится и откроется снова (около минуты). "
                                "Продолжить?") != QMessageBox.StandardButton.Yes:
            self.state.setText("Обновление отложено — нажмите кнопку установки, когда будет удобно.")
            self.update_btn.setEnabled(True)
            self._dl = {}
            return
        updater.launch_apply(src)
        self.accept()
        win = self.button.win
        win.close()                      # обычное закрытие: настройки сохраняются
        QApplication.quit()
