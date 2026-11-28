"""Content-aware text placement.

For each shot we sample frames from the part of the take that actually appears in
the edit, then score candidate text zones inside the TikTok/Reels safe area:

  cost = clutter (edge density) + saliency (spectral residual) + face overlap penalty

Lower is better. We also measure each zone's brightness so text colour can adapt,
and render an annotated frame (zones labelled) for the copy/layout LLM pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

AW, AH = 360, 640                      # analysis resolution (9:16)
X0, X1 = 0.07, 0.86                    # safe-area left / right edge
ZONES = {                              # (top, bottom) as fractions of height
    "top": (0.12, 0.30),
    "upper": (0.24, 0.42),
    "middle": (0.41, 0.59),
    "lower": (0.56, 0.75),
}
_FACE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
_PROFILE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")


@dataclass
class ZoneScore:
    cost: float
    clutter: float
    saliency: float
    face: float
    luminance: float                   # 0 dark .. 1 bright


@dataclass
class ShotLayout:
    shot_id: str
    zones: dict[str, ZoneScore]
    best: str
    faces: int
    annotated: str | None = None
    extra: dict = field(default_factory=dict)

    def summary(self) -> dict:
        return {z: round(s.cost, 2) for z, s in self.zones.items()}


def sample_frames(clip: str, start_s: float, dur_s: float, n: int = 5) -> list[np.ndarray]:
    cap = cv2.VideoCapture(clip)
    frames = []
    for i in range(n):
        t = start_s + dur_s * (i + 0.5) / n
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, f = cap.read()
        if ok:
            frames.append(_cover(f))
    cap.release()
    return frames


def _cover(frame: np.ndarray) -> np.ndarray:
    """Same cover-crop the editor applies, at analysis size."""
    h, w = frame.shape[:2]
    scale = max(AW / w, AH / h)
    r = cv2.resize(frame, (int(w * scale + 0.5), int(h * scale + 0.5)))
    y0, x0 = (r.shape[0] - AH) // 2, (r.shape[1] - AW) // 2
    return r[y0:y0 + AH, x0:x0 + AW]


def _saliency(gray: np.ndarray) -> np.ndarray:
    small = cv2.resize(gray, (64, 112)).astype(np.float32)
    f = np.fft.fft2(small)
    log_amp = np.log(np.abs(f) + 1e-6)
    residual = log_amp - cv2.blur(log_amp, (3, 3))
    sal = np.abs(np.fft.ifft2(np.exp(residual + 1j * np.angle(f)))) ** 2
    sal = cv2.GaussianBlur(sal.astype(np.float32), (9, 9), 2.5)
    sal = cv2.resize(sal, (AW, AH))
    return sal / (sal.max() + 1e-6)


def _clutter(gray: np.ndarray) -> np.ndarray:
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.GaussianBlur(np.sqrt(gx * gx + gy * gy), (7, 7), 0)
    return np.clip(mag / 120.0, 0, 1)


def _faces(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    found = list(_FACE.detectMultiScale(gray, 1.1, 5, minSize=(28, 28)))
    found += list(_PROFILE.detectMultiScale(gray, 1.1, 5, minSize=(28, 28)))
    # grow each face box: text should not sit on hair/chin either
    return [(int(x - w * .25), int(y - h * .35), int(w * 1.5), int(h * 1.7)) for x, y, w, h in found]


def analyse(shot_id: str, clip: str, start_s: float, dur_s: float,
            annotate_to: Path | None = None) -> ShotLayout:
    frames = sample_frames(clip, start_s, dur_s)
    if not frames:
        return ShotLayout(shot_id, {z: ZoneScore(1, 1, 1, 0, .5) for z in ZONES}, "lower", 0)
    acc = {z: np.zeros(4) for z in ZONES}
    face_count = 0
    for f in frames:
        gray = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
        clutter, sal = _clutter(gray), _saliency(gray)
        face_mask = np.zeros_like(gray, dtype=np.float32)
        faces = _faces(gray)
        face_count = max(face_count, len(faces))
        for x, y, w, h in faces:
            face_mask[max(y, 0):y + h, max(x, 0):x + w] = 1
        lum = gray.astype(np.float32) / 255
        for z, (t, b) in ZONES.items():
            ys, ye, xs, xe = int(t * AH), int(b * AH), int(X0 * AW), int(X1 * AW)
            acc[z] += [clutter[ys:ye, xs:xe].mean(), sal[ys:ye, xs:xe].mean(),
                       face_mask[ys:ye, xs:xe].mean(), lum[ys:ye, xs:xe].mean()]
    zones = {}
    for z, v in acc.items():
        c, s, fa, lu = v / len(frames)
        zones[z] = ZoneScore(cost=float(0.55 * c + 0.45 * s + 3.0 * fa), clutter=float(c),
                             saliency=float(s), face=float(fa), luminance=float(lu))
    best = min(zones, key=lambda z: zones[z].cost)
    layout = ShotLayout(shot_id, zones, best, face_count)
    if annotate_to:
        layout.annotated = str(_annotate(frames[len(frames) // 2], zones, annotate_to))
    return layout


def _annotate(frame: np.ndarray, zones: dict[str, ZoneScore], path: Path) -> Path:
    img = frame.copy()
    colors = {"top": (255, 200, 0), "upper": (0, 220, 255), "middle": (255, 0, 200),
              "lower": (0, 255, 120)}
    for z, (t, b) in ZONES.items():
        p1, p2 = (int(X0 * AW), int(t * AH)), (int(X1 * AW), int(b * AH))
        cv2.rectangle(img, p1, p2, colors[z], 1)
        cv2.putText(img, f"{z.upper()} {zones[z].cost:.2f}", (p1[0] + 4, p1[1] + 14),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, colors[z], 1, cv2.LINE_AA)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img)
    return path
