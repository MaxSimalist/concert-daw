"""Акустика и настройка звука (в стиле Smaart): генератор тест-сигналов,
двойной FFT-анализ (АЧХ, ФЧХ, когерентность, задержка) и автоподбор эквалайзера.

Модуль без Qt: используется и интерфейсом (gui_room.py), и аудиодвижком (audio_engine.py).
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

import dsp

EPS = 1e-12


# ══════════════════════════════════════════════════════════════════════════════
# Генератор тест-сигналов
# ══════════════════════════════════════════════════════════════════════════════
class TestSignal:
    """Бесшовный генератор: розовый/белый шум, синус, логарифмический свип.

    Буфер предрассчитан — в аудио-коллбэке только чтение среза и умножение на gain.
    """

    KINDS = ("pink", "white", "sine", "sweep")

    def __init__(self, sr: float = 48000.0):
        self.sr = float(sr)
        self.kind = "pink"
        self.gain_db = -20.0
        self.output = 1            # первый выход (1-based)
        self.stereo = True         # моно-сигнал на пару выходов N и N+1
        self.active = False
        self.tone_freq = 1000.0
        self._pos = 0
        self._phase = 0.0
        self._sweep_pos = 0.0
        self._buffers: dict[str, np.ndarray] = {}
        self._build(sr)

    def _build(self, sr: float) -> None:
        rng = np.random.default_rng(2026)
        n = int(sr * 4)
        # Розовый шум: частотная маска 1/sqrt(f), фаза случайная, края склеены кроссфейдом
        spec = np.fft.rfft(rng.standard_normal(n))
        freqs = np.fft.rfftfreq(n, 1.0 / sr)
        spec[1:] /= np.sqrt(freqs[1:])
        spec[0] = 0.0
        pink = np.fft.irfft(spec, n=n)
        pink = self._seamless(pink, int(sr * 0.05))
        pink /= math.sqrt(float(np.mean(pink * pink)) + EPS)
        white = rng.standard_normal(n).astype(np.float64)
        white /= math.sqrt(float(np.mean(white * white)) + EPS)
        self._buffers["pink"] = pink.astype(np.float32)
        self._buffers["white"] = white.astype(np.float32)
        self._pink_period = len(pink)

    @staticmethod
    def _seamless(x: np.ndarray, fade: int) -> np.ndarray:
        """Склейка конца с началом коротким кроссфейдом — без щелчка при зацикливании."""
        if fade <= 0 or fade * 2 >= len(x):
            return x
        head = x[:fade].copy()
        ramp = np.linspace(0.0, 1.0, fade)
        x[-fade:] = x[-fade:] * (1.0 - ramp) + head * ramp
        return x[:-fade]

    def set(self, on: bool, kind: Optional[str] = None, gain_db: Optional[float] = None,
            output: Optional[int] = None, stereo: Optional[bool] = None) -> None:
        if kind in self.KINDS:
            self.kind = kind
        if gain_db is not None:
            self.gain_db = max(-80.0, min(-3.0, float(gain_db)))
        if output is not None:
            self.output = max(1, min(32, int(output)))
        if stereo is not None:
            self.stereo = bool(stereo)
        if on is not None:
            self.active = bool(on)

    def render(self, frames: int) -> np.ndarray:
        """(frames,) float32 — очередной блок сигнала с учётом уровня."""
        gain = np.float32(10.0 ** (self.gain_db / 20.0))
        if self.kind in self._buffers:
            buf = self._buffers[self.kind]
            out = np.empty(frames, dtype=np.float32)
            n = buf.size
            p = self._pos % n
            written = 0
            while written < frames:
                part = min(frames - written, n - p)
                out[written:written + part] = buf[p:p + part]
                written += part
                p = (p + part) % n
            self._pos = p
            return out * gain
        t = (self._pos + np.arange(frames, dtype=np.float64)) / self.sr
        self._pos += frames
        if self.kind == "sine":
            w = 2.0 * math.pi * self.tone_freq
            return (0.5 * gain * np.sin(w * t)).astype(np.float32)
        # Логарифмический свип 20 Гц → 20 кГц за 8 секунд (мгновенная частота)
        f0, f1, dur = 20.0, 20000.0, 8.0
        k = math.log(f1 / f0) / dur
        phase = 2.0 * math.pi * f0 / k * (np.exp(k * t) - 1.0)
        return (0.35 * gain * np.sin(phase)).astype(np.float32)

    def reference_spectrum(self, nfft: int) -> Optional[np.ndarray]:
        """Спектр опорного сигнала для синхронного усреднения (используется реальный блок)."""
        return None


# ══════════════════════════════════════════════════════════════════════════════
# Двойной FFT-анализатор передачи (H1) + RTA
# ══════════════════════════════════════════════════════════════════════════════
class TransferAnalyzer:
    """Накапливает кросс-спектры Sxx, Sxy, Syy по блокам с перекрытием 50%.

    Даёт комплексную передаточную функцию H = Sxy/Sxx: модуль (АЧХ), фазу
    (с компенсацией задержки) и когерентность γ² = |Sxy|²/(Sxx·Syy).
    """

    def __init__(self, sr: float = 48000.0, nfft: int = 16384, averaging: float = 0.15):
        self.sr = float(sr)
        self.nfft = int(nfft)
        self.hop = self.nfft // 2
        self.window = np.hanning(self.nfft).astype(np.float64)
        self.averaging = float(averaging)
        self.reset()

    def reset(self) -> None:
        z = self.nfft // 2 + 1
        self.sxx = np.zeros(z, dtype=np.float64)
        self.sxy = np.zeros(z, dtype=np.complex128)
        self.syy = np.zeros(z, dtype=np.float64)
        self._ref = np.zeros(0, dtype=np.float64)
        self._mic = np.zeros(0, dtype=np.float64)
        self.frames_seen = 0

    def set_size(self, nfft: int) -> None:
        if int(nfft) != self.nfft:
            self.__init__(self.sr, int(nfft), self.averaging)

    def feed(self, ref: np.ndarray, mic: np.ndarray) -> int:
        """Добавить блоки одинаковой длины. Возвращает число обработанных окон FFT."""
        ref = np.asarray(ref, dtype=np.float64).ravel()
        mic = np.asarray(mic, dtype=np.float64).ravel()
        if mic.size == 0:
            return 0
        if ref.size == 0:
            # Режим RTA без генератора (встроенный микрофон ноутбука / музыка извне)
            ref = np.zeros_like(mic)
        n = min(ref.size, mic.size)
        self._ref = np.concatenate((self._ref, ref[:n]))
        self._mic = np.concatenate((self._mic, mic[:n]))
        # Держим только нужный хвост + одно окно
        limit = self.nfft * 4
        if self._ref.size > limit:
            self._ref = self._ref[-limit:]
            self._mic = self._mic[-limit:]
        count = 0
        while self._ref.size >= self.nfft:
            x = self._ref[:self.nfft] * self.window
            y = self._mic[:self.nfft] * self.window
            X = np.fft.rfft(x)
            Y = np.fft.rfft(y)
            a = self.averaging
            self.sxx = (1.0 - a) * self.sxx + a * (X.real * X.real + X.imag * X.imag)
            self.sxy = (1.0 - a) * self.sxy + a * (Y * np.conj(X))
            self.syy = (1.0 - a) * self.syy + a * (Y.real * Y.real + Y.imag * Y.imag)
            self._ref = self._ref[self.hop:]
            self._mic = self._mic[self.hop:]
            self.frames_seen += self.hop
            count += 1
        return count

    def result(self) -> dict:
        sxx, sxy, syy = self.sxx, self.sxy, self.syy
        H = sxy / np.maximum(sxx, EPS)
        coh = np.clip((sxy.real * sxy.real + sxy.imag * sxy.imag) / np.maximum(sxx * syy, EPS), 0.0, 1.0)
        mag = 20.0 * np.log10(np.maximum(np.abs(H), EPS))

        # Регуляризованная H для импульсного отклика и фазы: шумные ВЧ-бины
        # с малым Sxx не должны давать ложные пики задержки
        reg = 0.02 * float(np.max(sxx))
        H_reg = sxy / np.maximum(sxx + reg, EPS)

        # Импульсный отклик → задержка (пик в пределах первой половины окна)
        ir = np.fft.irfft(H_reg)
        half = self.nfft // 2
        peak = int(np.argmax(np.abs(ir[:half]))) if half > 0 else 0
        delay_ms = peak / self.sr * 1000.0
        # Субсэмпловое уточнение пика (параболическая интерполяция по |ir|)
        arrival_ms = delay_ms
        if 1 <= peak < len(ir) - 1:
            y0, y1, y2 = abs(ir[peak - 1]), abs(ir[peak]), abs(ir[peak + 1])
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > EPS:
                frac = float(np.clip(0.5 * (y0 - y2) / denom, -0.5, 0.5))
                arrival_ms = (peak + frac) / self.sr * 1000.0

        # Первый приход (onset): начало главного лепестка ИХ (порог 20 % от пика).
        # Для ФНЧ сабов пик огибающей запаздывает от группового времени фильтра,
        # а для выравнивания сабов/топов важен именно момент начала звука.
        mag_ir = np.abs(ir[:half])
        onset = peak
        if mag_ir.size and mag_ir[peak] > EPS:
            thr = 0.2 * float(mag_ir[peak])
            onset = peak
            while onset > 0 and mag_ir[onset] > thr:
                onset -= 1
            if onset < peak and mag_ir[onset + 1] > mag_ir[onset]:
                frac = float((thr - mag_ir[onset]) / max(mag_ir[onset + 1] - mag_ir[onset], EPS))
                onset_f = onset + np.clip(frac, 0.0, 1.0)
            else:
                onset_f = float(peak)
        else:
            onset_f = float(peak)
        onset_ms = float(onset_f) / self.sr * 1000.0

        freqs = np.fft.rfftfreq(self.nfft, 1.0 / self.sr)
        # Фаза с поправкой на первый приход: убираем линейный набег -2π f τ
        phase_shifted = H_reg * np.exp(1j * 2.0 * math.pi * freqs * (onset_f / self.sr))
        phase_deg = np.degrees(np.angle(phase_shifted))

        # Спектр микрофона (RTA): 0 dB ≈ полная шкала синуса
        norm = math.sqrt(float(np.mean(self.window * self.window)) * self.nfft / 2.0)
        rta = 20.0 * np.log10(np.maximum(np.sqrt(syy), EPS) / norm)
        # Срез импульсного отклика: от -2 мс до +40 мс вокруг первого прихода (для вкладки сабов/топов)
        ir_pk = float(np.max(mag_ir)) if mag_ir.size else 1.0
        ir_start = max(0, onset - int(self.sr * 0.002))
        ir_end = min(len(ir), ir_start + int(self.sr * 0.042))
        ir_seg = ir[ir_start:ir_end] / max(ir_pk, EPS)
        ir_t = np.arange(ir_start, ir_end) / self.sr * 1000.0 - float(onset_f) / self.sr * 1000.0
        return {
            "freq": freqs, "mag": mag, "phase": phase_deg, "coh": coh, "rta": rta, "H": H_reg,
            "ir": ir_seg, "ir_t": ir_t,
            "delay_ms": delay_ms, "arrival_ms": arrival_ms, "onset_ms": onset_ms,
            "ref_level_db": 10.0 * np.log10(float(np.mean(sxx)) + EPS),
            "mic_level_db": 10.0 * np.log10(float(np.mean(syy)) + EPS),
            "ready": bool(self.frames_seen >= self.nfft),
        }


def wrap_deg(deg: float) -> float:
    return (float(deg) + 180.0) % 360.0 - 180.0


def phase_at(res: dict, fc: float) -> float:
    """Фаза передаточной функции (с компенсацией задержки) на частоте fc, в градусах."""
    freqs, H = res["freq"], res["H"]
    i = int(np.clip(np.searchsorted(freqs, fc), 1, len(freqs) - 1))
    f0, f1 = freqs[i - 1], freqs[i]
    t = 0.0 if f1 == f0 else (fc - f0) / (f1 - f0)
    h = H[i - 1] * (1.0 - t) + H[i] * t
    tau = float(res.get("onset_ms", res["arrival_ms"])) / 1000.0
    return wrap_deg(math.degrees(math.atan2(h.imag, h.real)) + 360.0 * fc * tau)


def align_sub_top(sub: dict, top: dict, fc: float, sr: float = 48000.0) -> dict:
    """Расчёт задержки для совмещения сабов и топов по первому приходу на частоте кроссовера.

    Возвращает, кого задерживать (sub/top), на сколько мс и сэмплов, расстояние в метрах
    и остаточную разницу фаз на fc после временного совмещения.
    """
    sub_ms = float(sub.get("onset_ms", sub["arrival_ms"]))
    top_ms = float(top.get("onset_ms", top["arrival_ms"]))
    dt_ms = sub_ms - top_ms
    target = "top" if dt_ms >= 0 else "sub"
    delay_ms = abs(dt_ms)
    ph_sub = phase_at(sub, fc)
    ph_top = phase_at(top, fc)
    # После временного совмещения остаточная разница фаз на кроссовере:
    # если топы задерживаем на dt, их время прихода вырастает на dt (+360*fc*dt к фазе)
    if target == "top":
        residual = wrap_deg(ph_sub - (ph_top + 360.0 * fc * delay_ms / 1000.0))
    else:
        residual = wrap_deg((ph_sub + 360.0 * fc * delay_ms / 1000.0) - ph_top)
    return {
        "target": target, "delay_ms": delay_ms, "samples": int(round(delay_ms * sr / 1000.0)),
        "distance_m": delay_ms * 0.343, "sub_ms": sub_ms, "top_ms": top_ms,
        "sub_phase": ph_sub, "top_phase": ph_top, "residual_phase_deg": residual,
        "fc": float(fc),
    }


# ══════════════════════════════════════════════════════════════════════════════
# Сглаживание по дробным октавам и целевая кривая
# ══════════════════════════════════════════════════════════════════════════════
def log_grid(fmin: float = 20.0, fmax: float = 20000.0, points_per_oct: int = 24) -> np.ndarray:
    n = max(8, int(round(math.log2(fmax / fmin) * points_per_oct)))
    return np.geomspace(fmin, fmax, n)


def smooth_log(freq: np.ndarray, values: np.ndarray, frac: int = 3,
               grid: Optional[np.ndarray] = None, weights: Optional[np.ndarray] = None) -> tuple[np.ndarray, np.ndarray]:
    """Скользящее среднее в логарифмической частоте (окно 1/frac октавы).

    Возвращает (grid, smoothed). weights (например, когерентность) учитываются в среднем.
    """
    if grid is None:
        grid = log_grid(float(freq[1]), 20000.0, 24)
    lf = np.log2(np.maximum(freq, 1e-6))
    lg = np.log2(grid)
    out = np.full(grid.shape, np.nan, dtype=np.float64)
    w = np.ones_like(values, dtype=np.float64) if weights is None else np.maximum(weights, 0.0)
    half = 0.5 / max(1, frac)
    for i, g in enumerate(lg):
        mask = np.abs(lf - g) <= half
        if np.any(mask):
            ww = w[mask]
            if ww.sum() > 1e-9:
                out[i] = float(np.sum(values[mask] * ww) / ww.sum())
    return grid, out


def house_curve(freq: np.ndarray, tilt_db_per_oct: float = 0.0, ref_freq: float = 1000.0) -> np.ndarray:
    """Целевая кривая относительно 1 кГц: наклон в dB/октаву (обычно 0 или -1.5)."""
    return tilt_db_per_oct * np.log2(np.maximum(freq, 1.0) / ref_freq)


# ══════════════════════════════════════════════════════════════════════════════
# Автоподбор параметрического эквалайзера
# ══════════════════════════════════════════════════════════════════════════════
def _band_response_db(freq: float, gain: float, q: float, grid: np.ndarray, sr: float) -> np.ndarray:
    sos = dsp.biquad("peak", freq, sr, gain, q)[None, :]
    return dsp.sos_response(sos, grid, sr)


def suggest_peq(freq: np.ndarray, mag_db: np.ndarray, coh: np.ndarray, *,
                target: Optional[np.ndarray] = None, tilt: float = 0.0,
                bands: int = 5, fmin: float = 40.0, fmax: float = 16000.0,
                max_boost: float = 4.0, max_cut: float = 12.0,
                min_coh: float = 0.45, sr: float = 48000.0) -> dict:
    """Подобрать до `bands` полос PEQ (peak), чтобы приблизить АЧХ к целевой.

    Принцип звукорежиссёра: в первую очередь срезаем пики, глубокие провалы
    (комнатные нули) не вытягиваем большим усилением. Когерентность < min_coh
    исключается из оценки.
    """
    grid, sm_mag = smooth_log(freq, mag_db, frac=3, weights=np.maximum(coh - min_coh, 0.0))
    _, sm_coh = smooth_log(freq, coh, frac=3)
    if target is None:
        target = house_curve(grid, tilt)

    active = (grid >= fmin) & (grid <= fmax) & np.isfinite(sm_mag) & (sm_coh >= min_coh)
    res = np.where(active, target - sm_mag, 0.0)
    # Выравниваем по медиане в рабочем диапазоне — общий уровень не трогаем
    if np.any(active):
        res = res - float(np.median(res[active]))
    # Провалы ограничиваем осторожным подъёмом, пики — полным срезом
    clipped = np.clip(res, -max_cut, max_boost)
    weights = np.where(res < 0.0, 1.0, 0.45) * active

    chosen: list[dict] = []
    eq_curve = np.zeros_like(grid)

    def score(r: np.ndarray) -> float:
        return float(np.sum(weights * r * r) / max(np.sum(weights), EPS))

    start_err = math.sqrt(score(clipped))
    cur = clipped.copy()
    for _ in range(max(0, bands)):
        if not np.any(active):
            break
        idx = int(np.argmax(np.abs(cur) * active))
        if abs(cur[idx]) < 0.8:
            break
        best = None
        best_err = score(cur)
        f0 = float(grid[idx])
        for f_cand in f0 * np.array([0.92, 0.96, 1.0, 1.04, 1.08]):
            if f_cand < fmin or f_cand > fmax:
                continue
            for q_cand in (0.7, 1.1, 1.6, 2.4, 3.6, 5.0):
                g_cand = float(np.clip(cur[idx], -max_cut, max_boost))
                resp = _band_response_db(f_cand, g_cand, q_cand, grid, sr)
                err = score(cur - resp)
                if err < best_err - 1e-4:
                    best_err = err
                    best = (f_cand, g_cand, q_cand, resp)
        if best is None:
            break
        chosen.append({"type": "peak", "freq": best[0], "gain": best[1], "q": best[2]})
        eq_curve += best[3]
        cur = cur - best[3]

    # Совместная шлифовка параметров (scipy есть в зависимостях программы)
    if chosen:
        try:
            from scipy.optimize import least_squares

            def unpack(p):
                out = []
                for i in range(len(chosen)):
                    out.append((2.0 ** p[3 * i], p[3 * i + 1], 2.0 ** p[3 * i + 2]))
                return out

            def residual_fn(p):
                pred = np.zeros_like(grid)
                for f_b, g_b, q_b in unpack(p):
                    pred += _band_response_db(f_b, g_b, q_b, grid, sr)
                return (pred - clipped) * np.sqrt(weights)

            p0 = []
            for b in chosen:
                p0 += [math.log2(b["freq"]), b["gain"], math.log2(b["q"])]
            lo, hi = [], []
            for _b in chosen:
                lo += [math.log2(fmin), -max_cut, math.log2(0.4)]
                hi += [math.log2(fmax), max_boost, math.log2(8.0)]
            opt = least_squares(residual_fn, p0, bounds=(lo, hi), max_nfev=60)
            refined = unpack(opt.x)
            eq_curve = np.zeros_like(grid)
            for b, (f_b, g_b, q_b) in zip(chosen, refined):
                b["freq"], b["gain"], b["q"] = round(f_b, 1), round(float(np.clip(g_b, -max_cut, max_boost)), 1), round(q_b, 2)
                eq_curve += _band_response_db(b["freq"], b["gain"], b["q"], grid, sr)
        except Exception:
            for b in chosen:
                b["freq"], b["gain"], b["q"] = round(b["freq"], 1), round(b["gain"], 1), round(b["q"], 2)

    before = math.sqrt(score(clipped))
    after = math.sqrt(score(clipped - eq_curve))
    # Оценка остатка: активные точки без NaN
    valid = active
    predicted = np.where(np.isfinite(sm_mag), sm_mag + eq_curve, np.nan)
    return {
        "bands": chosen, "grid": grid, "measured": sm_mag, "target": target,
        "eq_db": eq_curve, "predicted": predicted, "coherence": sm_coh,
        "rms_before": before, "rms_after": after,
        "improvement_db": (before - after) if valid.any() else 0.0,
    }


# ══════════════════════════════════════════════════════════════════════════════
# Экспорт рекомендаций на пульт X32 по OSC
# ══════════════════════════════════════════════════════════════════════════════
def x32_eq_messages(target: str, bands: list[dict], hpf: Optional[float] = None) -> list[tuple[str, tuple]]:
    """OSC-сообщения для 6-полосного EQ пульта X32 (канал ch/01, шина bus/01, main/st).

    Если задан hpf — полоса 1 становится фильтром нижних частот (24 dB/oct), остальные 5 — PEQ.
    """
    prefix = f"/{target.strip('/')}/eq"
    msgs: list[tuple[str, tuple]] = [(f"{prefix}/on", (1,))]
    slot = 1
    if hpf and hpf > 0:
        msgs += [(f"{prefix}/1/type", ("LCut",)), (f"{prefix}/1/f", (float(hpf),)),
                 (f"{prefix}/1/q", (2.0,))]
        slot = 2
    for b in bands[: 6 - slot + 1]:
        f = max(20.0, min(20000.0, float(b["freq"])))
        g = max(-15.0, min(15.0, float(b["gain"])))
        q = max(0.3, min(10.0, float(b["q"])))
        msgs += [(f"{prefix}/{slot}/type", ("PEQ",)), (f"{prefix}/{slot}/f", (f,)),
                 (f"{prefix}/{slot}/g", (g,)), (f"{prefix}/{slot}/q", (q,))]
        slot += 1
    return msgs
