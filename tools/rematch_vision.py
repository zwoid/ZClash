import base64
import struct
import subprocess

import numpy as np

PW, PH = 40, 20
BOX_W, BOX_H = 0.16, 0.05
SHIFT, SHIFT_STEP = 2, 0.008
SEEN = 0.80
COLOUR_TOL = 40.0


def grab(adb, serial, timeout=10):
    try:
        raw = subprocess.run([adb, "-s", serial, "exec-out", "screencap"], capture_output=True, timeout=timeout,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return None
    if len(raw) < 16:
        return None
    w, h = struct.unpack_from("<II", raw, 0)
    body = w * h * 4
    if not (100 <= w <= 5000 and 100 <= h <= 5000) or len(raw) < body + 12:
        return None
    return np.frombuffer(raw[len(raw) - body:], np.uint8).reshape(h, w, 4)[:, :, :3]


def cut(img, fx, fy):
    h, w = img.shape[:2]
    bw, bh = max(PW, int(BOX_W * w)) // PW * PW, max(PH, int(BOX_H * h)) // PH * PH
    x0 = int(round(fx * w - bw / 2))
    y0 = int(round(fy * h - bh / 2))
    x0, y0 = max(0, min(w - bw, x0)), max(0, min(h - bh, y0))
    box = img[y0:y0 + bh, x0:x0 + bw].astype(np.float32)
    return box.reshape(PH, bh // PH, PW, bw // PW, 3).mean(axis=(1, 3))


def similarity(a, b):
    da, db = a - a.mean(), b - b.mean()
    den = float(np.sqrt((da * da).sum() * (db * db).sum()))
    s = float((da * db).sum()) / den if den > 1e-6 else (1.0 if abs(float(a.mean() - b.mean())) < 8 else 0.0)
    if abs(a.reshape(-1, 3).mean(0) - b.reshape(-1, 3).mean(0)).max() > COLOUR_TOL:
        s *= 0.5
    return s


def score(img, spot, stored):
    best = -1.0
    for dy in range(-SHIFT, SHIFT + 1):
        for dx in range(-SHIFT, SHIFT + 1):
            best = max(best, similarity(cut(img, spot[0] + dx * SHIFT_STEP, spot[1] + dy * SHIFT_STEP), stored))
    return best


def pack(cells):
    return base64.b64encode(np.clip(np.round(cells), 0, 255).astype(np.uint8).tobytes()).decode("ascii")


def unpack(text):
    if not text:
        return None
    try:
        return np.frombuffer(base64.b64decode(text), np.uint8).reshape(PH, PW, 3).astype(np.float32)
    except Exception:
        return None
