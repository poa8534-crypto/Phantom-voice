"""Your own "hey jarvis": a small model, trained on YOUR recordings, that sits on top of openWakeWord's stock model.

The stock model was trained mostly on one kind of accent and can score a softer-R "hey jarvis" (Indian, British,
Australian ...) too low. This learns what YOUR "hey jarvis" looks like to the same feature extractor and what your
other speech looks like, and the worker then accepts either the stock score or the verifier's. Everything stays on this
computer: clips are in a folder only you can open and are never uploaded.

    python -m phantom_voice.wake_verifier train      # after recording with tools/record_voice.py wake
    python -m phantom_voice.wake_verifier status

openWakeWord's own `train_custom_verifier` is not used: it learns only from frames the stock model already scores at
0.5 or more, so it learns nothing for exactly the accents the stock model misses. This one learns from the end of the
phrase, found by loudness.
"""
import json
import os
import pickle
import sys
import warnings
from pathlib import Path

import numpy as np

DATA = Path(os.environ.get("PHANTOM_VOICE_DATA", Path.home() / ".local" / "share" / "phantom-voice" / "voice"))
POSITIVE, NEGATIVE = DATA / "wake" / "positive", DATA / "wake" / "negative"
STATE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "phantom-voice"
VERIFIER = STATE / "wake-verifier.pkl"
META = STATE / "wake-verifier.json"
CHUNK = 1280  # 80 ms at 16 kHz, what the wake model takes at a time
RATE = 16000
MODEL_NAME = "hey_jarvis_v0.1"
WARMUP = 10  # chunks the model needs before its features mean anything
HITS = 2


def read_wav(path: Path) -> np.ndarray:
    import scipy.io.wavfile as wf
    sr, data = wf.read(str(path))
    if data.ndim > 1:
        data = data[:, 0]
    if data.dtype != np.int16:
        data = (np.clip(data.astype(np.float32) / (np.abs(data).max() or 1), -1, 1) * 32767).astype(np.int16)
    if sr != RATE:
        import scipy.signal as sg
        data = sg.resample_poly(data, RATE, sr).astype(np.int16)
    return data


def base_model():
    warnings.filterwarnings("ignore")
    import openwakeword
    from openwakeword.model import Model
    path = Path(openwakeword.__file__).parent / "resources" / "models" / f"{MODEL_NAME}.onnx"
    return Model(wakeword_model_paths=[str(path)])


def speech_end_chunk(pcm: np.ndarray) -> int | None:
    """The chunk where the last loud part of the clip ends (the end of "...jarvis")."""
    n = len(pcm) // CHUNK
    if n < 3:
        return None
    rms = np.array([np.sqrt(np.mean(pcm[i * CHUNK:(i + 1) * CHUNK].astype(np.float64) ** 2)) for i in range(n)])
    floor = np.percentile(rms, 20)
    gate = max(rms.max() * 0.2, floor * 3, 80.0)
    loud = np.where(rms >= gate)[0]
    return int(loud[-1]) if len(loud) else None


def clip_windows(pcm: np.ndarray, model=None) -> tuple[np.ndarray, np.ndarray, int | None]:
    """Feed a clip through a FRESH model, chunk by chunk. Returns (features per chunk [n, 16*96], stock score per chunk,
    the chunk where speech ends)."""
    model = model or base_model()
    pad = np.concatenate([np.zeros(CHUNK * 3, np.int16), pcm, np.zeros(CHUNK * 4, np.int16)])  # lead-in and tail
    feats, scores = [], []
    k = model.model_inputs[MODEL_NAME]
    for i in range(0, len(pad) - CHUNK + 1, CHUNK):
        score = float(model.predict(pad[i:i + CHUNK])[MODEL_NAME])
        scores.append(score)
        feats.append(np.asarray(model.preprocessor.get_features(k)).reshape(-1))
    end = speech_end_chunk(pcm)
    return np.array(feats), np.array(scores), (None if end is None else end + 3)  # +3: the lead-in


def positive_rows(feats: np.ndarray, scores: np.ndarray, end: int | None) -> list[int]:
    """Windows that END at the finish of the phrase (a few chunks around it), plus the stock model's own peak."""
    rows = set()
    if end is not None:
        rows.update(range(max(WARMUP, end - 1), min(len(feats), end + 5)))
    if scores.max() >= 0.3:
        p = int(scores.argmax())
        rows.update(range(max(WARMUP, p - 1), min(len(feats), p + 2)))
    return sorted(rows)


def collect(folder: Path, positive: bool, model_factory=base_model) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Per clip: (features of the rows to learn from, all chunk features for scoring that clip)."""
    learn, full = [], []
    for f in sorted(folder.glob("*.wav")):
        pcm = read_wav(f)
        feats, scores, end = clip_windows(pcm, model_factory())
        full.append(feats[WARMUP:])
        if positive:
            rows = positive_rows(feats, scores, end)
            if rows:
                learn.append(feats[rows])
        else:
            learn.append(feats[WARMUP:])
    return learn, full


def fit(x: np.ndarray, y: np.ndarray):
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    # Few examples and 1500 features: strong regularisation, and positives weighted up so a missed call costs more.
    return make_pipeline(StandardScaler(), LogisticRegression(C=0.003, max_iter=3000, class_weight={0: 1.0, 1: 3.0}))\
        .fit(x, y)


def fires(probs: np.ndarray, thr: float) -> bool:
    """The worker's rule: HITS chunks in a row at or above the threshold."""
    run = 0
    for p in probs:
        run = run + 1 if p >= thr else 0
        if run >= HITS:
            return True
    return False


def evaluate(pipe, pos_full: list[np.ndarray], neg_full: list[np.ndarray], thr: float) -> tuple[float, float]:
    recall = np.mean([fires(pipe.predict_proba(f)[:, 1], thr) for f in pos_full]) if pos_full else 0.0
    false = np.mean([fires(pipe.predict_proba(f)[:, 1], thr) for f in neg_full]) if neg_full else 0.0
    return float(recall), float(false)


def choose_threshold(pipe, pos_full, neg_full) -> tuple[float, float, float]:
    """The lowest threshold (>= 0.6) at which none of the held-out negatives fire, so a call is easy and a false start is not."""
    best = (0.95, 0.0, 0.0)
    for thr in np.arange(0.6, 0.96, 0.05):
        recall, false = evaluate(pipe, pos_full, neg_full, float(thr))
        if false == 0.0:
            return float(thr), recall, false
        best = (float(thr), recall, false)
    return best


def train(pos_dir: Path = POSITIVE, neg_dir: Path = NEGATIVE, out: Path = VERIFIER, meta: Path = META,
          model_factory=base_model, log=print) -> dict:
    pos_n, neg_n = len(list(pos_dir.glob("*.wav"))), len(list(neg_dir.glob("*.wav")))
    if pos_n < 12 or neg_n < 12:
        raise SystemExit(f"Need at least 12 positive and 12 negative clips (have {pos_n} and {neg_n}). Record more with: tools/record_voice.py wake")
    log(f"reading {pos_n} 'hey jarvis' clips and {neg_n} other clips ...")
    pos_learn, pos_full = collect(pos_dir, True, model_factory)
    neg_learn, neg_full = collect(neg_dir, False, model_factory)
    if len(pos_learn) < 10:
        raise SystemExit("Too few of the 'hey jarvis' clips had a clear spoken phrase in them. Re-record them closer to the mic.")

    # Held out first: every 4th clip is kept aside to measure, then the model is refit on everything.
    hold = lambda xs: ([x for i, x in enumerate(xs) if i % 4 == 0], [x for i, x in enumerate(xs) if i % 4])
    p_test, p_train = hold(pos_learn)
    n_test, n_train = hold(neg_learn)
    pf_test, _ = hold(pos_full)
    nf_test, _ = hold(neg_full)
    x = np.vstack(p_train + n_train)
    y = np.array([1] * sum(len(a) for a in p_train) + [0] * sum(len(a) for a in n_train))
    probe = fit(x, y)
    thr, recall, false = choose_threshold(probe, pf_test, nf_test)
    log(f"held-out check: {recall:.0%} of unseen 'hey jarvis' clips heard, {false:.0%} of unseen other clips set it off (threshold {thr:.2f})")

    x = np.vstack(pos_learn + neg_learn)
    y = np.array([1] * sum(len(a) for a in pos_learn) + [0] * sum(len(a) for a in neg_learn))
    pipe = fit(x, y)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        pickle.dump(pipe, f)
    info = {"threshold": thr, "held_out_recall": recall, "held_out_false": false, "positive_clips": pos_n, "negative_clips": neg_n,
            "model": MODEL_NAME}
    meta.write_text(json.dumps(info, indent=1))
    log(f"saved {out}. Restart Phantom Voice to use it.")
    return info


class Verifier:
    """Loaded by the worker: the stock model's feature window -> the probability that it is YOUR "hey jarvis"."""

    def __init__(self, path: Path = VERIFIER, meta: Path = META) -> None:
        with open(path, "rb") as f:
            self.pipe = pickle.load(f)  # a file this program wrote, in your private folder
        self.threshold = float(json.loads(meta.read_text()).get("threshold", 0.8)) if meta.exists() else 0.8

    @classmethod
    def load(cls) -> "Verifier | None":
        try:
            return cls() if VERIFIER.exists() else None
        except Exception:  # noqa: BLE001 - a bad file must never stop her listening
            return None

    def prob(self, model) -> float:
        feats = np.asarray(model.preprocessor.get_features(model.model_inputs[MODEL_NAME])).reshape(1, -1)
        return float(self.pipe.predict_proba(feats)[0][1])


def status() -> None:
    for name, d in (("hey jarvis clips", POSITIVE), ("other clips", NEGATIVE)):
        print(f"{name}: {len(list(d.glob('*.wav')))} in {d}")
    print(json.dumps(json.loads(META.read_text()), indent=1) if META.exists() else "no verifier trained yet")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    train() if cmd == "train" else status()
