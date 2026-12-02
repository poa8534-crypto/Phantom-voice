"""How each mood is said with Kokoro: a voice blend for the melody, and pitch moved inside the model.

Kokoro's 256-number style vector has two halves (checked in this export: the decoder takes style[:128], the
prosody predictor takes style[128:]). The first half is her timbre, the second how she phrases: its pitch, pace
and energy. A mood keeps the first half of her own voice untouched and mixes the second half a little toward a
stock voice with livelier intonation.

The model predicts its own pitch curve (in Hz, one value per frame) before the decoder turns it into sound.
`patch_model` adds two inputs there, so pitch is changed inside the model instead of by resampling the audio
afterwards (which also moved the formants and the pace):
    pitch_range [1]      spread of the voiced pitch around its mean (1.0: as predicted; 1.3: livelier)
    pitch_curve [1, K]   a pitch factor along the sentence (the mood's shift times the sentence's contour),
                         stretched over the frames
The patch is made in memory each start (no extra file, no extra package): only the model's own bytes change.
No `onnx` package is needed. If anything does not match, the caller keeps the stock model.

Only numpy here: the worker imports this as a plain module.
"""
from __future__ import annotations

import numpy as np

MOODS = ("calm", "upbeat", "careful", "sorry", "curious")

# Per mood: the donor voice for the melody half, how much of it, and the pitch spread inside the model.
# The donor was chosen by measuring pitch spread (it widens it and keeps her pitch level); the weights and
# spreads are starting values to tune by ear (bench/expressive_bench.py). Every donor ships in voices-v1.0.bin.
MOOD_STYLE: dict[str, tuple[str, float]] = {
    "calm": ("af_heart", 0.4),
    "upbeat": ("af_heart", 0.85),
    "curious": ("af_heart", 0.7),
    "careful": ("af_heart", 0.3),
    "sorry": ("af_heart", 0.35),
}
# Pitch spread inside the model: how far the voiced pitch swings around its mean. Wide on the lively moods,
# narrow and flat on sorry, so an apology really does sound subdued next to good news.
MOOD_RANGE = {"calm": 1.2, "upbeat": 1.8, "curious": 1.6, "careful": 0.85, "sorry": 0.65}

F0_TENSOR = "/encoder/Reshape_output_0"  # the predicted pitch curve, the only way pitch reaches the decoder
CURVE_POINTS = 64


def mood_name(mood: str | None) -> str:
    """Anything that is not a known mood is calm: a mood only ever changes how a sentence sounds."""
    return mood if mood in MOODS else "calm"


def blend(base: np.ndarray, donor: np.ndarray, weight: float) -> np.ndarray:
    """Her timbre (first half) exactly as it is; the melody half mixed `weight` of the way toward the donor."""
    out = np.array(base, dtype=np.float32, copy=True)
    w = float(min(1.0, max(0.0, weight)))
    out[..., 128:] = (1.0 - w) * base[..., 128:] + w * donor[..., 128:]
    return out


def mood_voices(voices, base_name: str, styles: dict[str, tuple[str, float]] | None = None) -> dict[str, np.ndarray]:
    """One style array per mood, made once. A missing donor just means her own voice for that mood."""
    base = np.asarray(voices[base_name], dtype=np.float32)
    out = {}
    for mood in MOODS:
        donor, weight = (styles or MOOD_STYLE).get(mood, (base_name, 0.0))
        out[mood] = blend(base, np.asarray(voices[donor], dtype=np.float32), weight) if donor in voices else base.copy()
    return out


# ------------------------------------------------------------------ the model patch (raw protobuf, no onnx package)

def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(buf, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return n, i


def _ld(field: int, payload: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(payload)) + payload


def _s(field: int, text: str) -> bytes:
    return _ld(field, text.encode())


def _attr_int(name: str, v: int) -> bytes:
    return _s(1, name) + _varint(3 << 3) + _varint(v) + _varint(20 << 3) + _varint(2)


def _attr_str(name: str, v: str) -> bytes:
    return _s(1, name) + _s(4, v) + _varint(20 << 3) + _varint(3)


def _attr_float(name: str, v: float) -> bytes:
    return _s(1, name) + _varint(2 << 3 | 5) + np.float32(v).tobytes() + _varint(20 << 3) + _varint(1)


def _node(op: str, inputs: list[str], outputs: list[str], name: str, attrs: list[bytes] = ()) -> bytes:
    body = b"".join(_s(1, i) for i in inputs) + b"".join(_s(2, o) for o in outputs) + _s(3, name) + _s(4, op)
    body += b"".join(_ld(5, a) for a in attrs)
    return _ld(1, body)


def _float_input(name: str, dims: list[int | str]) -> bytes:
    shape = b"".join(_ld(1, (_varint(1 << 3) + _varint(d)) if isinstance(d, int) else _s(2, d)) for d in dims)
    tensor = _varint(1 << 3) + _varint(1) + _ld(2, shape)  # elem_type FLOAT
    return _ld(11, _s(1, name) + _ld(2, _ld(1, tensor)))


def _const(name: str, v: float) -> bytes:
    return _node("Constant", [], [name], name, [_attr_float("value_float", v)])


def patch_model(model: bytes, expose_f0: bool = False) -> bytes:
    """Kokoro's model with `pitch_range` and `pitch_curve` inputs acting on its predicted pitch.
    Raises ValueError if the model is not the expected export."""
    raw = F0_TENSOR[:-1] + "R"  # the same length, so no enclosing length field changes
    old = _ld(2, F0_TENSOR.encode())  # the producer's output field (a consumer has it as an input, field 1)
    if model.count(old) != 1 or raw.encode() in model:
        raise ValueError("pitch tensor not found once")
    # Find the graph (ModelProto field 7).
    i, graph = 0, None
    while i < len(model):
        key, j = _read_varint(model, i)
        field, wire = key >> 3, key & 7
        if wire == 2:
            size, j = _read_varint(model, j)
            if field == 7:
                graph = (i, j, j + size)
            j += size
        elif wire == 0:
            _, j = _read_varint(model, j)
        elif wire == 5:
            j += 4
        elif wire == 1:
            j += 8
        else:
            raise ValueError("unexpected model encoding")
        i = j
    if graph is None:
        raise ValueError("no graph")
    start, body, end = graph
    g = bytes(model[body:end])
    if g.count(old) != 1:
        raise ValueError("pitch tensor not in the graph")
    # Rename the producer's output (Reshape now writes ..._R), then compute the original name from it.
    g = g.replace(old, _varint(2 << 3 | 2) + _varint(len(raw)) + raw.encode())
    p = "/prosody/"
    nodes = [
        _const(p + "c_voiced", 50.0), _const(p + "c_one", 1.0), _const(p + "c_floor", 55.0),
        _node("Greater", [raw, p + "c_voiced"], [p + "voiced"], p + "Greater"),
        _node("Cast", [p + "voiced"], [p + "vf"], p + "Cast", [_attr_int("to", 1)]),
        _node("Mul", [raw, p + "vf"], [p + "f0v"], p + "Mul_v"),
        _node("ReduceSum", [p + "f0v"], [p + "sum"], p + "Sum", [_attr_int("keepdims", 1)]),
        _node("ReduceSum", [p + "vf"], [p + "count"], p + "Count", [_attr_int("keepdims", 1)]),
        _node("Max", [p + "count", p + "c_one"], [p + "count1"], p + "Max_count"),
        _node("Div", [p + "sum", p + "count1"], [p + "mean"], p + "Mean"),
        _node("Sub", [raw, p + "mean"], [p + "dev"], p + "Dev"),
        _node("Mul", [p + "dev", "pitch_range"], [p + "dev_r"], p + "Range"),
        _node("Add", [p + "mean", p + "dev_r"], [p + "spread"], p + "Spread"),
        _node("Shape", [raw], [p + "frames"], p + "Shape"),
        _node("Resize", ["pitch_curve", "", "", p + "frames"], [p + "curve"], p + "Resize",
              [_attr_str("mode", "linear"), _attr_str("coordinate_transformation_mode", "align_corners")]),
        _node("Mul", [p + "spread", p + "curve"], [p + "shaped"], p + "Curve"),
        _node("Max", [p + "shaped", p + "c_floor"], [p + "kept"], p + "Floor"),  # a voiced frame stays voiced
        _node("Where", [p + "voiced", p + "kept", raw], [F0_TENSOR], p + "Where"),
    ]
    extra = b"".join(nodes) + _float_input("pitch_range", [1]) + _float_input("pitch_curve", [1, "curve_points"])
    if expose_f0:
        extra += _ld(12, _s(1, F0_TENSOR) + _ld(2, _ld(1, _varint(1 << 3) + _varint(1))))
    g += extra
    return bytes(model[:start]) + _varint(7 << 3 | 2) + _varint(len(g)) + g + bytes(model[end:])
