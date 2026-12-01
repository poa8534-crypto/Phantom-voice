"""The sound that says "I am listening". Five low, soft options.

Every sound is made from scratch here (nothing to download) and kept low: the base notes sit
between about 100 and 300 Hz, and a gentle low-pass removes anything bright, so none of them is sharp.
`render(style)` gives mono float32 samples at 24 kHz; the worker plays the chosen one.
"""

from __future__ import annotations

import numpy as np

RATE = 24_000
GAIN = 0.34  # a comfortable level: audible, never startling


def _t(seconds: float) -> np.ndarray:
    return np.arange(int(RATE * seconds)) / RATE


def _lowpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    """A soft low-pass (two one-pole stages): takes the edge off."""
    a = 1.0 - np.exp(-2.0 * np.pi * cutoff / RATE)
    for _ in range(2):
        y = np.empty_like(x)
        acc = 0.0
        for i, v in enumerate(x):
            acc += a * (v - acc)
            y[i] = acc
        x = y
    return x


def _env(t: np.ndarray, attack: float, decay: float) -> np.ndarray:
    """Soft attack, then a smooth exponential fade: no click at either end."""
    e = np.minimum(1.0, t / attack) * np.exp(-t / decay)
    tail = np.minimum(1.0, (t[-1] - t) / 0.02)  # fade the last 20 ms to exactly zero
    return e * tail


def _finish(x: np.ndarray, cutoff: float = 1400.0) -> np.ndarray:
    x = _lowpass(x, cutoff)
    peak = float(np.max(np.abs(x))) or 1.0
    return (x / peak * GAIN).astype(np.float32)


def _place(parts: list[tuple[float, np.ndarray]], length: float) -> np.ndarray:
    out = np.zeros(int(RATE * length))
    for start, sound in parts:
        i = int(RATE * start)
        out[i : i + len(sound)] += sound[: len(out) - i]
    return out


def marimba() -> np.ndarray:
    """Two soft wooden notes, G3 then D4, like a gentle knock."""
    def note(freq: float) -> np.ndarray:
        t = _t(0.55)
        s = np.sin(2 * np.pi * freq * t) + 0.22 * np.sin(2 * np.pi * freq * 4 * t) * np.exp(-t / 0.05)
        return s * _env(t, 0.006, 0.13)

    return _finish(_place([(0.0, note(196.0)), (0.15, note(293.7))], 0.7), 1200)


def warm_bell() -> np.ndarray:
    """One low, round bell (C3) that rings out slowly."""
    t = _t(1.1)
    s = np.zeros_like(t)
    for ratio, weight, tau in ((1.0, 1.0, 0.55), (2.0, 0.45, 0.35), (2.76, 0.18, 0.22), (4.1, 0.06, 0.12)):
        s += weight * np.sin(2 * np.pi * 130.8 * ratio * t) * np.exp(-t / tau)
    return _finish(s * np.minimum(1.0, t / 0.008) * np.minimum(1.0, (t[-1] - t) / 0.05), 1000)


def soft_drop() -> np.ndarray:
    """A smooth falling 'bloop', like a drop of water in a deep bowl."""
    t = _t(0.45)
    freq = 170.0 + 130.0 * np.exp(-t / 0.07)  # glides from about 300 Hz down to 170 Hz
    phase = 2 * np.pi * np.cumsum(freq) / RATE
    s = np.sin(phase) + 0.15 * np.sin(2 * phase)
    return _finish(s * _env(t, 0.012, 0.12), 900)


def low_pluck() -> np.ndarray:
    """Two soft plucked strings, A2 then E3 (a warm, low 'ding-dong')."""
    def pluck(freq: float) -> np.ndarray:
        t = _t(0.7)
        s = np.zeros_like(t)
        for k, weight in enumerate((1.0, 0.5, 0.22, 0.09), start=1):
            s += weight * np.sin(2 * np.pi * freq * k * t) * np.exp(-t / (0.32 / k**0.7))  # upper partials die first
        return s * np.minimum(1.0, t / 0.004) * np.minimum(1.0, (t[-1] - t) / 0.03)

    return _finish(_place([(0.0, pluck(110.0)), (0.14, pluck(164.8))], 0.85), 450)


def breath_hum() -> np.ndarray:
    """A soft breath rising into a low hum (C3): a gentle 'waking up'."""
    t = _t(0.8)
    rng = np.random.default_rng(3)
    noise = _lowpass(rng.standard_normal(len(t)), 500)
    swell = np.sin(np.pi * np.clip(t / 0.5, 0, 1)) ** 2  # rises and falls over half a second
    hum = np.sin(2 * np.pi * 130.8 * t) + 0.3 * np.sin(2 * np.pi * 261.6 * t)
    s = 0.5 * noise / (np.max(np.abs(noise)) or 1.0) * swell + 0.9 * hum * _env(t, 0.12, 0.28)
    return _finish(s, 900)


STYLES = {
    "marimba": ("Soft marimba", marimba),
    "bell": ("Warm bell", warm_bell),
    "drop": ("Soft drop", soft_drop),
    "pluck": ("Low pluck", low_pluck),
    "breath": ("Breath and hum", breath_hum),
}


def render(style: str = "marimba") -> np.ndarray:
    """The samples for a style name; an unknown name gives the default."""
    return (STYLES.get(style) or STYLES["marimba"])[1]()
