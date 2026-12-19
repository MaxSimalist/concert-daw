"""Раздел «Настройка звука» (2.0.0): тест акустики в стиле Smaart.

Генератор розового/белого шума, тона и свипа → измерительный микрофон (вход X-USB
или отдельный USB-микрофон) → АЧХ, ФЧХ, когерентность и задержка → автоподбор PEQ
с применением на пульт X32 или на дорожку Concert DAW.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QMessageBox, QPushButton, QSpinBox, QSplitter,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import room_eq
from gui_layout import FlowLayout
from gui_widgets import no_focus

FFT_SIZES = (4096, 8192, 16384, 32768, 65536)


def caption(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("caption")
    return lbl


# ══════════════════════════════════════════════════════════════════════════════
# График АЧХ / ФЧХ / когерентности
# ══════════════════════════════════════════════════════════════════════════════
class RoomPlot(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(340)
        self.data: dict = {}
        self.fit: Optional[dict] = None
        self.smooth_frac = 3
        self.mode = "transfer"          # transfer | rta
        self.grid = room_eq.log_grid(20.0, 20000.0, 48)
        self._hover_x: Optional[int] = None
        self.setMouseTracking(True)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.update()

    def set_data(self, data: dict, fit: Optional[dict] = None) -> None:
        self.data = data
        self.fit = fit
        self.update()

    def _freq_to_x(self, f: float, left: float, width: float) -> float:
        return left + (math.log10(max(f, 20.0) / 20.0) / 3.0) * width

    def _x_to_freq(self, x: float, left: float, width: float) -> float:
        return 20.0 * (10.0 ** ((x - left) / max(width, 1.0) * 3.0))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#141518"))
        left, right = 52.0, 18.0
        top = 12.0
        plot_w = max(50.0, w - left - right)
        mag_h = (h - 34.0) * 0.64
        sub_y = top + mag_h + 22.0
        sub_h = max(40.0, h - sub_y - 22.0)

        # ── сетка частот ──
        octaves = [20, 31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
        p.setFont(self.font())
        for f in octaves:
            x = self._freq_to_x(f, left, plot_w)
            p.setPen(QPen(QColor("#2b2d31"), 1))
            p.drawLine(QPointF(x, top), QPointF(x, sub_y + sub_h))
            label = f"{f / 1000:g}k" if f >= 1000 else f"{f:g}"
            p.setPen(QColor("#8d929a"))
            p.drawText(QPointF(x - 14, h - 6), label)

        d = self.data
        if not d or "freq" not in d:
            p.setPen(QColor("#6d717a"))
            p.drawText(self.rect().adjusted(0, 0, 0, -20), Qt.AlignCenter,
                       "Запустите генератор сигнала и выберите вход микрофона")
            return

        freqs = d["freq"]
        if self.mode == "rta":
            grid, sm = room_eq.smooth_log(freqs, d["rta"], self.smooth_frac, grid=self.grid,
                                          weights=np.maximum(d["coh"], 0.2))
            curves = [(d["rta"], QColor("#3fc7eb"), 1, "Спектр микрофона (dB)")]
            y_min, y_max = -90.0, 0.0
        else:
            grid, sm = room_eq.smooth_log(freqs, d["mag"], self.smooth_frac, grid=self.grid,
                                          weights=np.maximum(d["coh"] - 0.25, 0.0))
            curves = [(sm, QColor("#3fc7eb"), 2, "АЧХ системы")]
            if self.fit is not None:
                curves += [(self.fit["target"], QColor("#7f8b97"), 1, "Цель"),
                           (self.fit["eq_db"], QColor("#f8a532"), 2, "Рекомендованный EQ"),
                           (self.fit["predicted"], QColor("#48dd80"), 2, "Ожидается после EQ")]
            y_min, y_max = -30.0, 15.0

        # ── горизонтальная сетка АЧХ ──
        step = 10 if y_max - y_min > 30 else 15
        for db in range(int(y_min), int(y_max) + 1, step):
            y = top + (y_max - db) / (y_max - y_min) * mag_h
            p.setPen(QPen(QColor("#2b2d31"), 1))
            p.drawLine(QPointF(left, y), QPointF(left + plot_w, y))
            p.setPen(QColor("#8d929a"))
            p.drawText(QPointF(4, y + 4), f"{db:+d}")

        def draw_curve(vals, color, thick, dash=False):
            poly = QPolygonF()
            for f, v in zip(grid, vals):
                if np.isfinite(v):
                    y = top + (y_max - np.clip(v, y_min, y_max)) / (y_max - y_min) * mag_h
                    poly.append(QPointF(self._freq_to_x(f, left, plot_w), y))
            pen = QPen(color, thick)
            if dash:
                pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            if len(poly) > 1:
                p.drawPolyline(poly)

        for i, (vals, color, thick, _name) in enumerate(curves):
            draw_curve(vals, color, thick, dash=(i == 1 and self.fit is not None))

        # ── легенда ──
        lx = left + 8.0
        for _vals, color, _t, name in curves:
            p.setPen(QPen(color, 3))
            p.drawLine(QPointF(lx, top + 6), QPointF(lx + 16, top + 6))
            p.setPen(QColor("#b5bac1"))
            p.drawText(QPointF(lx + 20, top + 10), name)
            lx += 22 + p.fontMetrics().horizontalAdvance(name)

        # ── нижняя панель: когерентность + ФЧХ ──
        p.setPen(QPen(QColor("#2b2d31"), 1))
        p.drawRect(QRectF(left, sub_y, plot_w, sub_h))
        p.setPen(QColor("#8d929a"))
        p.drawText(QPointF(2, sub_y + 10), "γ²")
        p.drawText(QPointF(2, sub_y + sub_h), "°")

        coh_poly = QPolygonF()
        for f, c in zip(grid, d["coh"]):
            y = sub_y + (1.0 - float(c)) * sub_h
            coh_poly.append(QPointF(self._freq_to_x(f, left, plot_w), y))
        if len(coh_poly) > 1:
            p.setPen(QPen(QColor("#b47aff"), 1.5))
            p.drawPolyline(coh_poly)

        if self.mode == "transfer":
            ph_poly = QPolygonF()
            for f, ph in zip(freqs, d["phase"]):
                if 20 <= f <= 20000:
                    y = sub_y + (180.0 - float(ph)) / 360.0 * sub_h
                    ph_poly.append(QPointF(self._freq_to_x(f, left, plot_w), y))
            p.setPen(QPen(QColor("#f2d43b"), 1))
            if len(ph_poly) > 1:
                p.drawPolyline(ph_poly)

        # ── курсор при наведении ──
        if self._hover_x is not None and left <= self._hover_x <= left + plot_w:
            f = self._x_to_freq(self._hover_x, left, plot_w)
            p.setPen(QPen(QColor("#5c5f66"), 1, Qt.DotLine))
            p.drawLine(QPointF(self._hover_x, top), QPointF(self._hover_x, sub_y + sub_h))
            info = f"{f:.0f} Гц"
            if len(grid) > 1 and np.isfinite(sm[np.argmin(np.abs(grid - f))]):
                info += f"  АЧХ {sm[np.argmin(np.abs(grid - f))]:+.1f} дБ"
            if self.fit is not None and np.isfinite(self.fit["predicted"][np.argmin(np.abs(grid - f))]):
                info += f"  → {self.fit['predicted'][np.argmin(np.abs(grid - f))]:+.1f} дБ"
            p.setPen(QColor("#e6eaee"))
            p.drawText(QPointF(min(self._hover_x + 8, left + plot_w - 230), top + mag_h - 8), info)

    def mouseMoveEvent(self, e) -> None:
        self._hover_x = int(e.position().x())
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hover_x = None
        self.update()


# ══════════════════════════════════════════════════════════════════════════════
# Диалог «Настройка звука»
# ══════════════════════════════════════════════════════════════════════════════
class RoomDialog(QDialog):
    def __init__(self, main, parent=None):
        super().__init__(parent or main)
        self.main = main
        self.engine = main.engine
        self.osc = main.osc
        self.sr = float(self.engine.samplerate)
        self.analyzer = room_eq.TransferAnalyzer(self.sr, 16384, 0.15)
        self.fit: Optional[dict] = None
        self._usb_stream = None
        from collections import deque
        self._usb_q = deque(maxlen=32)

        self.setWindowTitle("Настройка звука — акустика и эквалайзер")
        self.resize(1180, 820)
        self.setMinimumSize(900, 640)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # ── Генератор и вход ──
        top = QHBoxLayout()
        gen_box = QGroupBox("Тестовый сигнал")
        g_lay = FlowLayout(gen_box)
        self.kind_combo = QComboBox()
        for k, label in (("pink", "Розовый шум"), ("white", "Белый шум"), ("sine", "Тон 1 кГц"),
                         ("sweep", "Лог-свип 20–20k")):
            self.kind_combo.addItem(label, k)
        self.level_spin = QDoubleSpinBox()
        self.level_spin.setRange(-60.0, -6.0)
        self.level_spin.setValue(-20.0)
        self.level_spin.setSuffix(" дБFS")
        self.out_combo = QComboBox()
        self.out_combo.setMinimumWidth(190)
        self.stereo_chk = QCheckBox("на пару (L/R)")
        self.stereo_chk.setChecked(True)
        self.stereo_chk.setToolTip("Монофонический шум подаётся сразу на два соседних выхода N и N+1")
        self.gen_btn = QPushButton("▶ Запустить шум")
        self.gen_btn.setCheckable(True)
        self.gen_btn.setStyleSheet("QPushButton:checked { background: #2f6b4f; color: white; font-weight: 700; }")
        for lbl, w in (("Сигнал", self.kind_combo), ("Уровень", self.level_spin),
                       ("Канал отправки", self.out_combo)):
            g_lay.addWidget(QLabel(lbl))
            g_lay.addWidget(w)
        g_lay.addWidget(self.stereo_chk)
        g_lay.addWidget(self.gen_btn)
        top.addWidget(gen_box, 3)

        mic_box = QGroupBox("Измерительный микрофон")
        m_lay = FlowLayout(mic_box)
        self.src_combo = QComboBox()
        self.src_combo.addItem("Вход пульта X32 (X-USB)", "x32")
        for d in room_eq_devices():
            self.src_combo.addItem(f"Микрофон: {d[1]}", ("usb", d[0]))
        if self.engine.device is None or not self.engine.device.is_x32:
            want = default_room_mic_index()
            for i in range(1, self.src_combo.count()):
                data = self.src_combo.itemData(i)
                if isinstance(data, tuple) and data[1] == want:
                    self.src_combo.setCurrentIndex(i)
                    break
            else:
                if self.src_combo.count() > 1:
                    self.src_combo.setCurrentIndex(1)
        self.mic_ch_combo = QComboBox()
        self.mic_ch_combo.setMinimumWidth(170)
        self.mic_ch_combo.setToolTip("Канал пульта, в который воткнут измерительный микрофон "
                                     "(сигнал должен идти на USB-выход этого канала)")
        self.ch_spin = QSpinBox()
        self.ch_spin.setRange(1, 2)
        self.ch_spin.setValue(1)
        self.gain_spin = QDoubleSpinBox()
        self.gain_spin.setRange(-24.0, 60.0)
        self.gain_spin.setValue(0.0)
        self.gain_spin.setSuffix(" дБ")
        for lbl, w in (("Источник", self.src_combo), ("Канал микрофона", self.mic_ch_combo), ("", self.ch_spin),
                       ("Чувствит.", self.gain_spin)):
            m_lay.addWidget(QLabel(lbl))
            m_lay.addWidget(w)
        top.addWidget(mic_box, 3)
        root.addLayout(top)
        self._refresh_channel_lists()

        warn = QLabel("⚠ Начинайте с низкого уровня (−20…−30 дБFS), чтобы не повредить слух и акустику. "
                      "Петля «выход X32 → вход X32» кабелем — калибровка задержки и микрофона.")
        warn.setObjectName("caption")
        warn.setStyleSheet("color: #d9a441; letter-spacing: 0;")
        root.addWidget(warn)

        # ── График ──
        self.plot = RoomPlot()
        root.addWidget(self.plot, 1)
        self.stats = QLabel("Окно: 16384  ·  Режим: АЧХ системы (H1)  ·  Запустите генератор")
        self.stats.setObjectName("caption")
        root.addWidget(self.stats)

        opt = FlowLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("АЧХ системы (генератор + микрофон)", "transfer")
        self.mode_combo.addItem("Спектр микрофона (RTA — любой сигнал)", "rta")
        self.fft_combo = QComboBox()
        for n in FFT_SIZES:
            self.fft_combo.addItem(f"FFT {n // 1024}k", n)
        self.fft_combo.setCurrentIndex(2)
        self.smooth_combo = QComboBox()
        for fr, lbl in ((6, "1/6 окт"), (3, "1/3 окт"), (2, "1/2 окт"), (1, "1 окт")):
            self.smooth_combo.addItem(lbl, fr)
        self.smooth_combo.setCurrentIndex(1)
        self.reset_btn = QPushButton("Сбросить усреднение")
        for lbl, w in (("Режим", self.mode_combo), ("Окно", self.fft_combo), ("Сглаживание", self.smooth_combo)):
            opt.addWidget(QLabel(lbl))
            opt.addWidget(w)
        opt.addWidget(self.reset_btn)
        root.addLayout(opt)

        # ── Рекомендации EQ ──
        eq_box = QGroupBox("Анализ и рекомендации по эквалайзеру")
        eq_lay = QVBoxLayout(eq_box)
        prm = FlowLayout()
        self.tilt_combo = QComboBox()
        self.tilt_combo.addItem("Ровная АЧХ", 0.0)
        self.tilt_combo.addItem("Домовая (−1,5 дБ/окт на ВЧ)", -1.5)
        self.fmin_spin = QDoubleSpinBox()
        self.fmin_spin.setRange(20.0, 1000.0)
        self.fmin_spin.setValue(40.0)
        self.fmin_spin.setSuffix(" Гц")
        self.fmax_spin = QDoubleSpinBox()
        self.fmax_spin.setRange(1000.0, 20000.0)
        self.fmax_spin.setValue(16000.0)
        self.fmax_spin.setSuffix(" Гц")
        self.boost_spin = QDoubleSpinBox()
        self.boost_spin.setRange(0.0, 12.0)
        self.boost_spin.setValue(4.0)
        self.boost_spin.setSuffix(" дБ")
        self.bands_spin = QSpinBox()
        self.bands_spin.setRange(1, 6)
        self.bands_spin.setValue(5)
        self.fit_btn = QPushButton("Подобрать EQ")
        for lbl, w in (("Цель", self.tilt_combo), ("От", self.fmin_spin), ("До", self.fmax_spin),
                       ("Макс. подъём", self.boost_spin), ("Полос PEQ", self.bands_spin)):
            prm.addWidget(QLabel(lbl))
            prm.addWidget(w)
        prm.addWidget(self.fit_btn)
        eq_lay.addLayout(prm)

        split = QSplitter(Qt.Horizontal)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["#", "Частота, Гц", "Усиление, дБ", "Q", "Тип"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setMaximumHeight(190)
        split.addWidget(self.table)

        apply_box = QWidget()
        ap = QVBoxLayout(apply_box)
        self.result_lbl = QLabel("Нажмите «Подобрать EQ» при достаточном накоплении сигнала (когерентность > 0,7).")
        self.result_lbl.setWordWrap(True)
        ap.addWidget(self.result_lbl)
        row1 = FlowLayout()
        self.x32_target = QComboBox()
        self.x32_target.addItem("Main LR (мастер)", "main/st")
        for n in range(1, 17):
            self.x32_target.addItem(f"Bus {n:02d}", f"bus/{n:02d}")
        for n in range(1, 33):
            self.x32_target.addItem(f"Ch {n:02d}", f"ch/{n:02d}")
        self.hpf_chk = QCheckBox("HPF 40 Гц")
        self.hpf_chk.setChecked(True)
        self.x32_btn = QPushButton("На пульт X32")
        row1.addWidget(self.x32_target)
        row1.addWidget(self.hpf_chk)
        row1.addWidget(self.x32_btn)
        ap.addLayout(row1)
        row2 = FlowLayout()
        self.track_btn = QPushButton("На дорожку Concert DAW (4 полосы)")
        self.copy_btn = QPushButton("Копировать таблицу")
        row2.addWidget(self.track_btn)
        row2.addWidget(self.copy_btn)
        ap.addLayout(row2)
        ap.addStretch(1)
        split.addWidget(apply_box)
        split.setSizes([680, 440])
        eq_lay.addWidget(split)
        root.addWidget(eq_box)

        no_focus(self.gen_btn, self.fit_btn, self.x32_btn, self.track_btn, self.copy_btn, self.reset_btn)
        self.gen_btn.toggled.connect(self._toggle_gen)
        self.kind_combo.currentIndexChanged.connect(self._apply_gen_params)
        self.out_combo.currentIndexChanged.connect(self._apply_gen_params)
        self.level_spin.valueChanged.connect(self._apply_gen_params)
        self.stereo_chk.toggled.connect(lambda _c: (self._refresh_channel_lists(), self._apply_gen_params()))
        self.src_combo.currentIndexChanged.connect(self._apply_mic_source)
        self.mic_ch_combo.currentIndexChanged.connect(self._apply_mic_source)
        self.ch_spin.valueChanged.connect(self._apply_mic_source)
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.fft_combo.currentIndexChanged.connect(self._fft_changed)
        self.smooth_combo.currentIndexChanged.connect(
            lambda _: setattr(self.plot, "smooth_frac", int(self.smooth_combo.currentData())) or self.plot.update())
        self.reset_btn.clicked.connect(self._reset_avg)
        self.fit_btn.clicked.connect(self._fit_eq)
        self.x32_btn.clicked.connect(self._apply_x32)
        self.track_btn.clicked.connect(self._apply_track)
        self.copy_btn.clicked.connect(self._copy_table)

        self._apply_mic_source()
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    # ── генератор ──
    def _toggle_gen(self, on: bool) -> None:
        self._apply_gen_params()
        self.gen_btn.setText("■ Остановить шум" if on else "▶ Запустить шум")
        if on and self.main.engine.is_playing:
            QMessageBox.information(self, "Генератор", "Сейчас играет трек — тестовый сигнал смешивается с ним. "
                                    "Для чистой калибровки остановите воспроизведение.")

    def _apply_gen_params(self, *_a) -> None:
        self.engine.set_test_signal(self.gen_btn.isChecked(), self.kind_combo.currentData(),
                                    self.level_spin.value(), self.out_combo.currentData(),
                                    self.stereo_chk.isChecked())

    # ── каналы пульта и микрофон ──
    def _refresh_channel_lists(self) -> None:
        """Подписи каналов отправки шума и входа микрофона — с названиями каналов пульта X32.
        Без пульта: стереовыход звуковой карты ПК (1–2) и любой USB/встроенный микрофон."""
        has_x32 = bool(self.osc.sock is not None) and not self.engine.stereo_mix
        try:
            names = self.main._console_channel_names() if has_x32 else {}
        except Exception:
            names = {}
        prev_out = self.out_combo.currentData() or 1
        prev_in = self.mic_ch_combo.currentData() or 1
        pair = self.stereo_chk.isChecked()
        self.out_combo.blockSignals(True)
        self.out_combo.clear()
        if not has_x32 and self.engine.device is not None and not self.engine.device.is_x32:
            max_ch = max(2, int(self.engine.device.outputs))
            for n in range(1, min(max_ch, 32) + 1):
                self.out_combo.addItem(f"Выход {n}–{n + 1} (звуковая карта)" if n == 1 else f"Выход {n}", n)
        else:
            for n in range(1, 33):
                nm = names.get(n, "")
                suffix = f" — {nm}" if nm else ""
                label = (f"Out {n:02d}–{n + 1:02d}{suffix}" if (pair and n < 32) else f"Out {n:02d}{suffix}")
                self.out_combo.addItem(label, n)
        self.out_combo.setCurrentIndex(max(0, self.out_combo.findData(prev_out)))
        self.out_combo.blockSignals(False)

        self.mic_ch_combo.blockSignals(True)
        self.mic_ch_combo.clear()
        for n in range(1, 33):
            nm = names.get(n, "")
            self.mic_ch_combo.addItem(f"Канал {n:02d}" + (f" — {nm}" if nm else ""), n)
        self.mic_ch_combo.setCurrentIndex(max(0, self.mic_ch_combo.findData(prev_in)))
        self.mic_ch_combo.blockSignals(False)
        if hasattr(self, "x32_btn"):
            self.x32_btn.setEnabled(bool(self.osc.sock is not None))
            self.x32_btn.setToolTip("Записать подобранный EQ на выбранный канал/шину пульта"
                                    if self.osc.sock is not None else "Пульт X32 не подключён — примените EQ к дорожке")

    def _apply_mic_source(self, *_a) -> None:
        self._close_usb()
        src = self.src_combo.currentData()
        if src == "x32":
            self.mic_ch_combo.setVisible(True)
            self.ch_spin.setVisible(False)
            self.engine.set_mic_tap(int(self.mic_ch_combo.currentData()))
        else:
            self.mic_ch_combo.setVisible(False)
            self.ch_spin.setVisible(True)
            self.engine.set_mic_tap(0)
            idx = src[1]
            import sounddevice as sd
            info = sd.query_devices(idx, "input")
            max_ch = max(1, int(info["max_input_channels"]))
            self.ch_spin.setRange(1, max_ch)
            ch = min(int(self.ch_spin.value()), max_ch)
            api_name = sd.query_hostapis(info["hostapi"])["name"].lower()
            extra = None
            if "wasapi" in api_name:
                try:
                    extra = sd.WasapiSettings(auto_convert=True)
                except TypeError:
                    extra = None
            try:
                self._usb_stream = sd.InputStream(device=idx, channels=ch, samplerate=int(self.sr),
                                                  dtype="float32", extra_settings=extra, callback=self._on_usb)
            except Exception:
                native = int(info["default_samplerate"]) or 44100
                self._usb_stream = sd.InputStream(device=idx, channels=ch, samplerate=native,
                                                  dtype="float32", extra_settings=extra, callback=self._on_usb)
            self._usb_stream.start()
        self._reset_avg()

    def _on_usb(self, indata, frames, _t, _s) -> None:
        self._usb_q.append(indata[:, 0].copy())

    def _close_usb(self) -> None:
        if self._usb_stream is not None:
            try:
                self._usb_stream.stop()
                self._usb_stream.close()
            except Exception:
                pass
            self._usb_stream = None
        self._usb_q.clear()

    def _mode_changed(self) -> None:
        self.plot.set_mode(self.mode_combo.currentData())
        self._reset_avg()

    def _fft_changed(self) -> None:
        self.analyzer.set_size(int(self.fft_combo.currentData()))
        self._reset_avg()

    def _reset_avg(self) -> None:
        self.analyzer.reset()
        self.fit = None
        self.plot.set_data({}, None)
        self.table.setRowCount(0)
        self.result_lbl.setText("Усреднение сброшено — накопите сигнал заново.")

    # ── цикл опроса ──
    def _tick(self) -> None:
        if self.engine.song is None and not self.engine.test_sig.active and self.mode_combo.currentData() == "transfer":
            pass
        gain = 10.0 ** (self.gain_spin.value() / 20.0)
        if self.src_combo.currentData() == "x32":
            ref, mic = self.engine.read_taps(16384)
        else:
            ref = self.engine.read_ref(16384)
            blocks = []
            while self._usb_q:
                try:
                    blocks.append(self._usb_q.popleft())
                except IndexError:
                    break
            mic = np.concatenate(blocks).astype(np.float32) if blocks else np.zeros(0, np.float32)
        if mic.size:
            mic = mic * gain
            self.analyzer.feed(ref, mic)
        res = self.analyzer.result()
        if not self.engine.is_open and self.engine.test_sig.active:
            self.stats.setText("⚠ Звуковой поток Concert DAW не открыт — генератор не звучит. "
                               "Выберите устройство в Настройки → Звук.")
            return
        if not res["ready"]:
            return
        self.plot.set_data(res, self.fit)
        band = (res["freq"] >= 100.0) & (res["freq"] <= 10000.0)
        mean_coh = float(np.mean(res["coh"][band]))
        if self.mode_combo.currentData() == "transfer":
            self.stats.setText(
                f"Окно: {self.analyzer.nfft}  ·  Задержка: {res['delay_ms']:.2f} мс  ·  "
                f"Средняя когерентность (0,1–10 кГц): {mean_coh:.2f}  ·  "
                f"Референс: {res['ref_level_db']:.1f} дБ  ·  Микрофон: {res['mic_level_db']:.1f} дБ")

    # ── подбор и применение EQ ──
    def _fit_eq(self) -> None:
        res = self.analyzer.result()
        if not res["ready"]:
            QMessageBox.information(self, "EQ", "Сначала накопите сигнал (несколько секунд шума).")
            return
        self.fit = room_eq.suggest_peq(
            res["freq"], res["mag"], res["coh"], tilt=float(self.tilt_combo.currentData()),
            bands=int(self.bands_spin.value()), fmin=float(self.fmin_spin.value()),
            fmax=float(self.fmax_spin.value()), max_boost=float(self.boost_spin.value()), sr=self.sr)
        bands = self.fit["bands"]
        self.table.setRowCount(len(bands))
        for i, b in enumerate(bands):
            typ = "PEQ"
            vals = [str(i + 1), f"{b['freq']:,.0f}", f"{b['gain']:+.1f}", f"{b['q']:.2f}", typ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignCenter if c != 1 else Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(i, c, item)
        if bands:
            self.result_lbl.setText(
                f"Подобрано {len(bands)} полос. СКО отклонения от цели: {self.fit['rms_before']:.2f} → "
                f"{self.fit['rms_after']:.2f} дБ. Глубокие провалы комнаты лучше не вытягивать усилением.")
        else:
            self.result_lbl.setText("Значимых отклонений от целевой кривой не найдено — АЧХ уже ровная.")
        self.plot.set_data(res, self.fit)

    def _apply_x32(self) -> None:
        if not self.fit or not self.fit["bands"]:
            return
        if self.osc.sock is None:
            QMessageBox.warning(self, "Пульт X32", "Нет связи с пультом по сети — проверьте подключение в настройках.")
            return
        target = self.x32_target.currentData()
        hpf = 40.0 if self.hpf_chk.isChecked() else None
        msgs = room_eq.x32_eq_messages(target, self.fit["bands"], hpf=hpf)
        names = {"main/st": "Main LR (мастер)", **{f"bus/{n:02d}": f"Bus {n:02d}" for n in range(1, 17)},
                 **{f"ch/{n:02d}": f"Ch {n:02d}" for n in range(1, 33)}}
        if QMessageBox.question(self, "Запись EQ на пульт",
                                f"Записать {len(self.fit['bands'])} полос{' + HPF 40 Гц' if hpf else ''} "
                                f"на {names.get(target, target)}?\nТекущие настройки EQ этого канала будут заменены."
                                ) != QMessageBox.StandardButton.Yes:
            return
        for addr, args in msgs:
            self.osc.send(addr, *args)
        self.result_lbl.setText(f"EQ отправлен на {names.get(target, target)} ({len(msgs)} команд OSC). "
                                "Проверьте на пульте и сделайте повторный замер.")

    def _apply_track(self) -> None:
        if not self.fit or not self.fit["bands"]:
            return
        loaded = self.main.engine.song
        if loaded is None:
            QMessageBox.information(self, "Дорожка", "Сначала выберите трек в плейлисте.")
            return
        # Берём до 4 самых сильных полос — столько полос PEQ встроено в дорожку (dsp.py)
        top = sorted(self.fit["bands"], key=lambda b: abs(b["gain"]), reverse=True)[:4]
        top.sort(key=lambda b: b["freq"])
        import dsp
        cfg = loaded.song
        for rt in loaded.tracks:
            fx = dsp.normalize(rt.cfg.fx)
            for b, dst in zip(top, fx["eq"]["bands"]):
                dst.update(type="peak", freq=b["freq"], gain=b["gain"], q=b["q"])
            fx["eq"]["on"] = True
            fx["eq"]["hpf_on"] = bool(self.hpf_chk.isChecked())
            if self.hpf_chk.isChecked():
                fx["eq"]["hpf"] = 40.0
            rt.cfg.fx = fx
        self.main._schedule_save()
        self.result_lbl.setText(f"EQ применён к дорожкам трека «{cfg.name}» (до 4 полос). "
                                "Перезагрузите трек для прослушивания.")

    def _copy_table(self) -> None:
        lines = ["Band\tFreq (Hz)\tGain (dB)\tQ\tType"]
        for r in range(self.table.rowCount()):
            lines.append("\t".join(self.table.item(r, c).text() for c in range(5)))
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.result_lbl.setText("Таблица скопирована в буфер обмена.")

    def closeEvent(self, e) -> None:
        # Безопасность: при закрытии раздела генератор шума всегда выключается
        self.gen_btn.setChecked(False)
        self._toggle_gen(False)
        self.engine.set_mic_tap(0)
        self._close_usb()
        self.timer.stop()
        super().closeEvent(e)


def _is_virtual_mic(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in ("переназначение", "stereo mix", "стерео микшер", "what u hear", "mix"))


def room_eq_devices() -> list[tuple[int, str]]:
    """Реальные микрофоны без дублей MME/DirectSound: ASIO → WASAPI → DirectSound → MME.
    Виртуальные входы (Stereo Mix / «Переназначение…») помечаются и идут в конце списка."""
    try:
        from audio_engine import list_input_devices
        devs = [d for d in list_input_devices() if "x-usb" not in d.name.lower() and "x-live" not in d.name.lower()]
        devs.sort(key=lambda d: _is_virtual_mic(d.name))
        return [(d.index, f"[{d.hostapi}] {d.name}" + (" (виртуальный вход)" if _is_virtual_mic(d.name) else ""))
                for d in devs]
    except Exception:
        return []


def default_room_mic_index() -> int:
    try:
        from audio_engine import default_input_device
        d = default_input_device()
        return d.index if d is not None else -1
    except Exception:
        return -1
