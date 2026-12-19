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
    """Быстрый график: все кривые строятся по лог-сетке (≤480 точек) с кэшем координат."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(340)
        self.data: dict = {}
        self.fit: Optional[dict] = None
        self.smooth_frac = 3
        self.mode = "transfer"          # transfer | rta
        self.grid = room_eq.log_grid(20.0, 20000.0, 48)
        self._grid_lf = np.log2(self.grid)
        self._xs: Optional[np.ndarray] = None
        self._hover_x: Optional[int] = None
        self._sm: Optional[np.ndarray] = None
        self._fit_lf: Optional[np.ndarray] = None
        self._fit_pv: Optional[np.ndarray] = None
        self.setMouseTracking(True)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.update()

    def set_data(self, data: dict, fit: Optional[dict] = None) -> None:
        self.data = data
        self.fit = fit
        self._recompute()
        self.update()

    def _recompute(self) -> None:
        """Тяжёлые расчёты — только при новых данных, а не на каждом repaint/движении мыши."""
        self._sm = None
        self._fit_lf = self._fit_pv = None
        if not self.data or "freq" not in self.data:
            return
        freqs = self.data["freq"]
        if self.mode == "rta":
            _, self._sm = room_eq.smooth_log(freqs, self.data["rta"], self.smooth_frac, grid=self.grid,
                                             weights=np.maximum(self.data["coh"], 0.2))
        else:
            _, self._sm = room_eq.smooth_log(freqs, self.data["mag"], self.smooth_frac, grid=self.grid,
                                             weights=np.maximum(self.data["coh"] - 0.25, 0.0))
        if self.fit is not None:
            self._fit_lf = np.log2(self.fit["grid"])
            self._fit_pv = np.nan_to_num(self.fit["predicted"], nan=0.0)

    def resizeEvent(self, e) -> None:
        left, right = 52.0, 18.0
        plot_w = max(50.0, self.width() - left - right)
        lf0, lf1 = math.log10(20.0), math.log10(20000.0)
        self._xs = left + ((np.log10(self.grid) - lf0) / (lf1 - lf0)) * plot_w
        super().resizeEvent(e)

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
        if self._xs is None or len(self._xs) != len(self.grid):
            self.resizeEvent(None)
        xs = self._xs

        # ── сетка частот ──
        octaves = [20, 31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
        p.setFont(self.font())
        for f in octaves:
            x = left + (math.log10(f / 20.0) / 3.0) * plot_w
            p.setPen(QPen(QColor("#2b2d31"), 1))
            p.drawLine(QPointF(x, top), QPointF(x, sub_y + sub_h))
            label = f"{f / 1000:g}k" if f >= 1000 else f"{f:g}"
            p.setPen(QColor("#8d929a"))
            p.drawText(QPointF(x - 14, h - 6), label)

        d = self.data
        if not d or "freq" not in d or self._sm is None:
            p.setPen(QColor("#6d717a"))
            p.drawText(self.rect().adjusted(0, 0, 0, -20), Qt.AlignCenter,
                       "Запустите генератор сигнала и выберите вход микрофона")
            return

        y_min, y_max = (-90.0, 0.0) if self.mode == "rta" else (-30.0, 15.0)
        span = y_max - y_min
        curves = [(self._sm, QColor("#3fc7eb"), 2, "Спектр микрофона" if self.mode == "rta" else "АЧХ системы")]
        if self.fit is not None and self.mode == "transfer":
            curves += [(self.fit["target"], QColor("#7f8b97"), 1, "Цель"),
                       (self.fit["eq_db"], QColor("#f8a532"), 2, "Рекомендованный EQ"),
                       (self.fit["predicted"], QColor("#48dd80"), 2, "Ожидается после EQ")]

        for db in range(int(y_min), int(y_max) + 1, 10):
            y = top + (y_max - db) / span * mag_h
            p.setPen(QPen(QColor("#2b2d31"), 1))
            p.drawLine(QPointF(left, y), QPointF(left + plot_w, y))
            p.setPen(QColor("#8d929a"))
            p.drawText(QPointF(4, y + 4), f"{db:+d}")

        def draw_curve(vals, color, thick, dash=False):
            poly = QPolygonF()
            v = np.clip(np.nan_to_num(vals, nan=y_min), y_min, y_max)
            ys = top + (y_max - v) / span * mag_h
            for x, yy in zip(xs, ys):
                poly.append(QPointF(float(x), float(yy)))
            pen = QPen(color, thick)
            if dash:
                pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            if len(poly) > 1:
                p.drawPolyline(poly)

        for i, (vals, color, thick, _name) in enumerate(curves):
            draw_curve(vals, color, thick, dash=(i == 1 and self.fit is not None and self.mode == "transfer"))

        lx = left + 8.0
        for _vals, color, _t, name in curves:
            p.setPen(QPen(color, 3))
            p.drawLine(QPointF(lx, top + 6), QPointF(lx + 16, top + 6))
            p.setPen(QColor("#b5bac1"))
            p.drawText(QPointF(lx + 20, top + 10), name)
            lx += 22 + p.fontMetrics().horizontalAdvance(name)

        # ── нижняя панель: когерентность и ФЧХ по той же лог-сетке ──
        p.setPen(QPen(QColor("#2b2d31"), 1))
        p.drawRect(QRectF(left, sub_y, plot_w, sub_h))
        p.setPen(QColor("#8d929a"))
        p.drawText(QPointF(2, sub_y + 10), "γ²")
        p.drawText(QPointF(2, sub_y + sub_h), "°")

        freqs = d["freq"]
        mask = (freqs >= 20.0) & (freqs <= 20000.0)
        f_m = freqs[mask]
        coh_m = d["coh"][mask]
        coh_poly = QPolygonF()
        for f, c in zip(f_m[::max(1, len(f_m) // 480)], coh_m[::max(1, len(f_m) // 480)]):
            x = left + (math.log10(f / 20.0) / 3.0) * plot_w
            coh_poly.append(QPointF(x, sub_y + (1.0 - float(c)) * sub_h))
        if len(coh_poly) > 1:
            p.setPen(QPen(QColor("#b47aff"), 1.5))
            p.drawPolyline(coh_poly)

        if self.mode == "transfer":
            ph_m = d["phase"][mask]
            ph_poly = QPolygonF()
            step = max(1, len(f_m) // 480)
            for f, ph in zip(f_m[::step], ph_m[::step]):
                x = left + (math.log10(f / 20.0) / 3.0) * plot_w
                y = sub_y + (180.0 - float(ph)) / 360.0 * sub_h
                ph_poly.append(QPointF(x, y))
            p.setPen(QPen(QColor("#f2d43b"), 1))
            if len(ph_poly) > 1:
                p.drawPolyline(ph_poly)

        if self._hover_x is not None and left <= self._hover_x <= left + plot_w:
            f = self._x_to_freq(self._hover_x, left, plot_w)
            lf = math.log2(f)
            p.setPen(QPen(QColor("#5c5f66"), 1, Qt.DotLine))
            p.drawLine(QPointF(self._hover_x, top), QPointF(self._hover_x, sub_y + sub_h))
            info = f"{f:.0f} Гц"
            if self._sm is not None and np.isfinite(self._sm).any():
                good = np.isfinite(self._sm)
                info += f"  АЧХ {float(np.interp(lf, self._grid_lf[good], self._sm[good])):+.1f} дБ"
            if self._fit_lf is not None and len(self._fit_lf) > 1:
                info += f"  → {float(np.interp(lf, self._fit_lf, self._fit_pv)):+.1f} дБ"
            p.setPen(QColor("#e6eaee"))
            p.drawText(QPointF(min(self._hover_x + 8, left + plot_w - 230), top + mag_h - 8), info)

    def mouseMoveEvent(self, e) -> None:
        x = int(e.position().x())
        if x != self._hover_x:
            self._hover_x = x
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
        # Собственный поток диалога (если выбрано устройство, отличное от основного движка)
        self._own_stream = None          # sd.Stream (дуплекс) или sd.OutputStream / sd.InputStream
        self._aux_stream = None          # второй поток при смешанных хост-API
        self._own_kind = ""              # "duplex" | "out" | "in"
        self._own_sig = room_eq.TestSignal(self.sr)
        self._own_sig.active = True
        from collections import deque
        self._usb_q = deque(maxlen=32)
        self._ref_q = deque(maxlen=32)
        self._last_seen = -1
        self._engine_noise = False
        self._engine_mic = False

        self.setWindowTitle("Настройка звука — акустика и эквалайзер")
        self.resize(1180, 840)
        self.setMinimumSize(920, 660)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # ── Генератор: независимое устройство воспроизведения и канал ──
        gen_box = QGroupBox("Тестовый сигнал — устройство воспроизведения и канал")
        g_lay = FlowLayout(gen_box)
        self.noise_dev_combo = QComboBox()
        self.noise_dev_combo.setMinimumWidth(230)
        self.kind_combo = QComboBox()
        for k, label in (("pink", "Розовый шум"), ("white", "Белый шум"), ("sine", "Тон 1 кГц"),
                         ("sweep", "Лог-свип 20–20k")):
            self.kind_combo.addItem(label, k)
        self.level_spin = QDoubleSpinBox()
        self.level_spin.setRange(-60.0, -6.0)
        self.level_spin.setValue(-20.0)
        self.level_spin.setSuffix(" дБFS")
        self.out_combo = QComboBox()
        self.out_combo.setMinimumWidth(160)
        self.stereo_chk = QCheckBox("на пару (L/R)")
        self.stereo_chk.setChecked(True)
        self.gen_btn = QPushButton("▶ Запустить шум")
        self.gen_btn.setCheckable(True)
        self.gen_btn.setStyleSheet("QPushButton:checked { background: #2f6b4f; color: white; font-weight: 700; }")
        for lbl, w in (("Устройство", self.noise_dev_combo), ("Сигнал", self.kind_combo),
                       ("Уровень", self.level_spin), ("Канал", self.out_combo)):
            g_lay.addWidget(QLabel(lbl))
            g_lay.addWidget(w)
        g_lay.addWidget(self.stereo_chk)
        g_lay.addWidget(self.gen_btn)
        root.addWidget(gen_box)

        # ── Микрофон: независимое устройство ввода ──
        mic_box = QGroupBox("Измерительный микрофон — устройство ввода и канал")
        m_lay = FlowLayout(mic_box)
        self.src_combo = QComboBox()
        self.src_combo.setMinimumWidth(230)
        self.mic_ch_combo = QComboBox()
        self.mic_ch_combo.setMinimumWidth(170)
        self.mic_ch_combo.setToolTip("Канал пульта, в который воткнут измерительный микрофон")
        self.ch_spin = QSpinBox()
        self.ch_spin.setRange(1, 2)
        self.ch_spin.setValue(1)
        self.gain_spin = QDoubleSpinBox()
        self.gain_spin.setRange(-24.0, 60.0)
        self.gain_spin.setValue(0.0)
        self.gain_spin.setSuffix(" дБ")
        for lbl, w in (("Устройство", self.src_combo), ("Канал микрофона", self.mic_ch_combo),
                       ("", self.ch_spin), ("Чувствит.", self.gain_spin)):
            m_lay.addWidget(QLabel(lbl))
            m_lay.addWidget(w)
        root.addWidget(mic_box)

        warn = QLabel("💡 Шум и микрофон могут быть на РАЗНЫХ устройствах (например, шум → Avid, микрофон → встроенный). "
                      "Если выбрано одно и то же не-ASIO устройство — открывается один дуплексный поток. "
                      "Начинайте с −20…−30 дБFS; при закрытии окна шум выключается.")
        warn.setObjectName("caption")
        warn.setStyleSheet("color: #d9a441; letter-spacing: 0;")
        warn.setWordWrap(True)
        root.addWidget(warn)

        # ── График ──
        self.plot = RoomPlot()
        root.addWidget(self.plot, 1)
        self.stats = QLabel("Запустите генератор")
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
        self._fill_device_lists()
        self._refresh_channel_lists()

        self.gen_btn.toggled.connect(self._toggle_gen)
        self.noise_dev_combo.currentIndexChanged.connect(self._devices_changed)
        self.src_combo.currentIndexChanged.connect(self._devices_changed)
        self.mic_ch_combo.currentIndexChanged.connect(self._devices_changed)
        self.ch_spin.valueChanged.connect(self._devices_changed)
        self.kind_combo.currentIndexChanged.connect(self._apply_params)
        self.out_combo.currentIndexChanged.connect(self._apply_params)
        self.level_spin.valueChanged.connect(self._apply_params)
        self.stereo_chk.toggled.connect(lambda _c: (self._refresh_channel_lists(), self._devices_changed()))
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.fft_combo.currentIndexChanged.connect(self._fft_changed)
        self.smooth_combo.currentIndexChanged.connect(
            lambda _: setattr(self.plot, "smooth_frac", int(self.smooth_combo.currentData())) or self.plot.update())
        self.reset_btn.clicked.connect(self._reset_avg)
        self.fit_btn.clicked.connect(self._fit_eq)
        self.x32_btn.clicked.connect(self._apply_x32)
        self.track_btn.clicked.connect(self._apply_track)
        self.copy_btn.clicked.connect(self._copy_table)

        self._rebuild_streams()
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    # ── списки устройств ──
    def _fill_device_lists(self) -> None:
        from audio_engine import list_output_devices
        self.noise_dev_combo.blockSignals(True)
        self.noise_dev_combo.clear()
        self.noise_dev_combo.addItem("Как у Concert DAW (основной движок)", None)
        for d in list_output_devices():
            if "x-usb" in d.name.lower() or "x-live" in d.name.lower():
                continue
            self.noise_dev_combo.addItem(f"[{d.hostapi}] {d.name}", d.index)
        self.noise_dev_combo.setCurrentIndex(0)
        self.noise_dev_combo.blockSignals(False)

        self.src_combo.blockSignals(True)
        self.src_combo.clear()
        if self.engine.device is not None and self.engine.device.is_x32:
            self.src_combo.addItem(f"Вход пульта {self.engine.device.name}", None)
        else:
            self.src_combo.addItem("Основной движок (если открыт вход X32)", None)
        for idx, label in room_eq_devices():
            self.src_combo.addItem(label, idx)
        want = default_room_mic_index()
        if not (self.engine.device is not None and self.engine.device.is_x32):
            for i in range(1, self.src_combo.count()):
                if self.src_combo.itemData(i) == want:
                    self.src_combo.setCurrentIndex(i)
                    break
        self.src_combo.blockSignals(False)

    def _refresh_channel_lists(self) -> None:
        try:
            names = self.main._console_channel_names()
        except Exception:
            names = {}
        has_x32 = bool(self.osc.sock is not None) and not self.engine.stereo_mix
        prev_out = self.out_combo.currentData() or 1
        prev_in = self.mic_ch_combo.currentData() or 1
        pair = self.stereo_chk.isChecked()
        self.out_combo.blockSignals(True)
        self.out_combo.clear()
        for n in range(1, 33):
            nm = names.get(n, "") if has_x32 else ""
            suffix = f" — {nm}" if nm else ""
            label = (f"Out {n:02d}–{n + 1:02d}{suffix}" if (pair and n < 32) else f"Out {n:02d}{suffix}")
            self.out_combo.addItem(label, n)
        self.out_combo.setCurrentIndex(max(0, self.out_combo.findData(prev_out)))
        self.out_combo.blockSignals(False)

        self.mic_ch_combo.blockSignals(True)
        self.mic_ch_combo.clear()
        for n in range(1, 33):
            nm = names.get(n, "") if has_x32 else ""
            self.mic_ch_combo.addItem(f"Канал {n:02d}" + (f" — {nm}" if nm else ""), n)
        self.mic_ch_combo.setCurrentIndex(max(0, self.mic_ch_combo.findData(prev_in)))
        self.mic_ch_combo.blockSignals(False)
        if hasattr(self, "x32_btn"):
            self.x32_btn.setEnabled(bool(self.osc.sock is not None))

    # ── управление потоками (без зависаний и конфликтов) ──
    def _close_own(self) -> None:
        for attr in ("_own_stream", "_aux_stream"):
            st = getattr(self, attr, None)
            setattr(self, attr, None)
            if st is not None:
                for fn in ("stop", "close"):
                    try:
                        getattr(st, fn)()
                    except Exception:
                        pass
        self._own_kind = ""
        self._usb_q.clear()
        self._ref_q.clear()

    @staticmethod
    def _wasapi_extra(idx: int):
        import sounddevice as sd
        try:
            info = sd.query_devices(idx)
            if "wasapi" in sd.query_hostapis(info["hostapi"])["name"].lower():
                return sd.WasapiSettings(auto_convert=True)
        except Exception:
            pass
        return None

    def _open_out(self, idx: int, ch: int):
        import sounddevice as sd
        extra = self._wasapi_extra(idx)
        try:
            return sd.OutputStream(device=idx, channels=ch, samplerate=int(self.sr), dtype="float32",
                                   latency=0.04, extra_settings=extra, callback=self._own_out_cb)
        except Exception:
            native = int(sd.query_devices(idx)["default_samplerate"]) or 44100
            if native == int(self.sr):
                raise
            return sd.OutputStream(device=idx, channels=ch, samplerate=native, dtype="float32",
                                   latency=0.04, extra_settings=extra, callback=self._own_out_cb)

    def _open_in(self, idx: int, ch: int):
        import sounddevice as sd
        extra = self._wasapi_extra(idx)
        try:
            return sd.InputStream(device=idx, channels=ch, samplerate=int(self.sr), dtype="float32",
                                  latency=0.04, extra_settings=extra, callback=self._on_mic_block)
        except Exception:
            native = int(sd.query_devices(idx)["default_samplerate"]) or 44100
            if native == int(self.sr):
                raise
            return sd.InputStream(device=idx, channels=ch, samplerate=native, dtype="float32",
                                  latency=0.04, extra_settings=extra, callback=self._on_mic_block)

    def _open_duplex(self, idx: int, in_ch: int, out_ch: int):
        import sounddevice as sd
        extra = self._wasapi_extra(idx)

        def cb(indata, outdata, frames, _t, _s):
            outdata.fill(0.0)
            sig = self._own_sig.render(frames)
            n = min(frames, outdata.shape[0])
            outdata[:n, 0] += sig[:n]
            if outdata.shape[1] > 1:
                outdata[:n, 1] += sig[:n]
            self._ref_q.append(sig[:n].copy())
            self._on_mic_block(indata, frames)

        try:
            return sd.Stream(device=(idx, idx), channels=(in_ch, out_ch), samplerate=int(self.sr),
                             dtype="float32", latency=0.04, extra_settings=extra, callback=cb)
        except Exception:
            native = int(sd.query_devices(idx)["default_samplerate"]) or 44100
            if native == int(self.sr):
                raise
            return sd.Stream(device=(idx, idx), channels=(in_ch, out_ch), samplerate=native,
                             dtype="float32", latency=0.04, extra_settings=extra, callback=cb)

    def _own_out_cb(self, outdata, frames, _t, _s) -> None:
        outdata.fill(0.0)
        sig = self._own_sig.render(frames)
        n = min(frames, outdata.shape[0])
        outdata[:n, 0] += sig[:n]
        if outdata.shape[1] > 1:
            outdata[:n, 1] += sig[:n]
        self._ref_q.append(sig[:n].copy())

    def _on_mic_block(self, indata, _frames, _t=None, _s=None) -> None:
        if len(self._usb_q) < 32:
            self._usb_q.append(indata[:, 0].copy())

    def _devices_changed(self, *_a) -> None:
        self._refresh_channel_lists()
        self._rebuild_streams()

    def _rebuild_streams(self) -> None:
        """Перестраивает тракт генератора и микрофона по выбранным устройствам.
        ASIO никогда не открывается вторым клиентом; для одной не-ASIO карты — один дуплекс."""
        on = self.gen_btn.isChecked()
        if self._engine_noise:
            self.engine.set_test_signal(False)
            self._engine_noise = False
        if self._engine_mic:
            self.engine.set_mic_tap(0)
            self._engine_mic = False
        self._close_own()

        noise_idx = self.noise_dev_combo.currentData()
        mic_idx = self.src_combo.currentData()
        m_ch = int(self.mic_ch_combo.currentData() or 1) if mic_idx is None else int(self.ch_spin.value())

        # Конфликт двух разных ASIO-устройств невозможен
        if noise_idx is not None and self.engine.device is not None and self.engine.device.is_asio:
            if noise_idx != self.engine.device.index:
                self.stats.setText("⚠ Основной движок занимает ASIO-пульт. Выберите «Как у Concert DAW» "
                                   "или остановите звук в основных настройках.")
                return
            noise_idx = None
        if mic_idx is not None and self.engine.device is not None and self.engine.device.is_asio \
                and mic_idx == self.engine.device.index:
            mic_idx = None

        # Шум на выбранном устройстве + микрофон на выбранном устройстве → один дуплексный поток
        # (вход и выход одной USB-карты в Windows — разные индексы, поэтому объединяем всегда).
        if on and noise_idx is not None and mic_idx is not None:
            try:
                st = self._open_duplex_pair(mic_idx, noise_idx, m_ch)
                st.start()
                self._own_stream, self._own_kind = st, "duplex"
            except Exception:
                # Разные хост-API (например, WASAPI + MME) не дают дуплекс — два отдельных потока
                try:
                    self._aux_stream = self._open_in(mic_idx, m_ch)
                    self._aux_stream.start()
                    st = self._open_out(noise_idx, 2)
                    st.start()
                    self._own_stream, self._own_kind = st, "out"
                except Exception as exc:
                    self._close_own()
                    self.stats.setText(f"Не удалось открыть устройства: {exc}")
        else:
            if on and noise_idx is not None:
                try:
                    st = self._open_out(noise_idx, 2)
                    st.start()
                    self._own_stream, self._own_kind = st, "out"
                except Exception as exc:
                    self.stats.setText(f"Не удалось открыть устройство генератора: {exc}")
            elif on:
                self._apply_engine_noise()

            if mic_idx is None:
                self.engine.set_mic_tap(m_ch)
                self._engine_mic = True
            else:
                try:
                    st = self._open_in(mic_idx, m_ch)
                    st.start()
                    self._own_stream, self._own_kind = st, "in"
                except Exception as exc:
                    self.stats.setText(f"Не удалось открыть микрофон: {exc}")
        self._apply_params()
        self._reset_avg()

    def _open_duplex_pair(self, in_idx: int, out_idx: int, in_ch: int):
        """Дуплексный поток, где вход и выход — РАЗНЫЕ не-ASIO устройства (PortAudio это умеет)."""
        import sounddevice as sd
        extra = self._wasapi_extra(in_idx)

        def cb(indata, outdata, frames, _t, _s):
            outdata.fill(0.0)
            sig = self._own_sig.render(frames)
            n = min(frames, outdata.shape[0])
            outdata[:n, 0] += sig[:n]
            if outdata.shape[1] > 1:
                outdata[:n, 1] += sig[:n]
            self._ref_q.append(sig[:n].copy())
            self._on_mic_block(indata, frames)

        return sd.Stream(device=(in_idx, out_idx), channels=(in_ch, 2), samplerate=int(self.sr),
                         dtype="float32", latency=0.04, extra_settings=extra, callback=cb)

    def _apply_engine_noise(self) -> None:
        self.engine.set_test_signal(self.gen_btn.isChecked(), self.kind_combo.currentData(),
                                    self.level_spin.value(), self.out_combo.currentData(),
                                    self.stereo_chk.isChecked())
        self._engine_noise = True

    def _apply_params(self, *_a) -> None:
        kind = self.kind_combo.currentData()
        lvl = self.level_spin.value()
        out = int(self.out_combo.currentData() or 1)
        stereo = self.stereo_chk.isChecked()
        if self._engine_noise:
            self._apply_engine_noise()
        else:
            self._own_sig.set(True, kind, lvl, out, stereo)
            self._own_sig._pos = 0

    def _toggle_gen(self, on: bool) -> None:
        self._rebuild_streams()
        self.gen_btn.setText("■ Остановить шум" if on else "▶ Запустить шум")
        if on and self._engine_noise and self.main.engine.is_playing:
            QMessageBox.information(self, "Генератор", "Сейчас играет трек — тестовый сигнал смешивается с ним. "
                                    "Для чистой калибровки остановите воспроизведение или выберите отдельное устройство.")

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

    @staticmethod
    def _drain(q) -> np.ndarray:
        blocks = []
        while q:
            try:
                blocks.append(q.popleft())
            except IndexError:
                break
        return np.concatenate(blocks).astype(np.float32) if blocks else np.zeros(0, np.float32)

    # ── цикл опроса ──
    def _tick(self) -> None:
        gain = 10.0 ** (self.gain_spin.value() / 20.0)
        if self._engine_mic:
            ref, mic = self.engine.read_taps(16384)
        else:
            ref = self.engine.read_ref(16384) if self._engine_noise else self._drain(self._ref_q)
            mic = self._drain(self._usb_q)
        if mic.size:
            mic = mic * gain
            self.analyzer.feed(ref, mic)
        if self._engine_noise and not self.engine.is_open and self.gen_btn.isChecked():
            self.stats.setText("⚠ Звуковой поток Concert DAW не открыт — генератор не звучит. "
                               "Выберите устройство в Настройки → Звук или отдельную карту выше.")
            return
        if self.analyzer.frames_seen == self._last_seen:
            return
        self._last_seen = self.analyzer.frames_seen
        res = self.analyzer.result()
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
            vals = [str(i + 1), f"{b['freq']:,.0f}", f"{b['gain']:+.1f}", f"{b['q']:.2f}", "PEQ"]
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
        self.gen_btn.blockSignals(True)
        self.gen_btn.setChecked(False)
        self.gen_btn.blockSignals(False)
        if self._engine_noise:
            self.engine.set_test_signal(False)
            self._engine_noise = False
        if self._engine_mic:
            self.engine.set_mic_tap(0)
            self._engine_mic = False
        self._close_own()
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
