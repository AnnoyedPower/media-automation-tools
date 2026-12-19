"""IntroCut — high-precision diagonal-matrix audio Intro/Outro remover for Windows."""
from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import re
import shutil
from string import Template
import subprocess
import sys
import tempfile
import threading
import uuid

import numpy as np
from PySide6.QtCore import QObject, QPointF, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

APP = "IntroCut"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".wmv"}
HOP_RATE = 10  # 10 frames per second (0.1s precision)
DEFAULT_THRESHOLD = 80  # percent; >= this cuts, below copies original as-is
INTRO_START_BUFFER_SECONDS = 0  # keep this many seconds beyond the detected intro start
CANCEL_MSG = "__cancelled__"
KIND_NAME = {"I": "Intro", "O": "Outro"}

# Re-encode settings used by "Precise cuts" (frame-accurate, slower).
PRECISE_CODEC = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
    "-c:a", "copy", "-c:s", "copy",
]

# ---- colour palette ---------------------------------------------------------
PALETTE = {
    "bg": "#2E0D14",          # Coffee Bean
    "surface": "#3A121A",
    "surface_alt": "#33101A",
    "surface2": "#47181F",
    "surface3": "#5A2029",
    "border": "#5B2A33",
    "text": "#EFE1D5",        # Almond
    "muted": "#BFA98F",
    "dim": "#7A5F5C",
    "accent": "#FFD482",      # Golden Apricot
    "cherry": "#9A0002",      # Cherry Cola
    "cherry_hi": "#B8161B",
    "feld": "#3A4B41",        # Feldgrau
    "wheat": "#E6CFA7",       # Wheat
}

STYLE = Template("""
QWidget { background:${bg}; color:${text}; font-family:'Segoe UI'; font-size:14px; }
QLabel { background:transparent; }
QLabel#title { font-size:36px; font-weight:700; color:${accent}; }
QLabel#muted { color:${muted}; }
QToolTip { background:${surface2}; color:${text}; border:1px solid ${accent}; padding:6px; }

QLineEdit, QComboBox, QSpinBox {
    background:${surface}; border:1px solid ${border}; border-radius:9px; padding:10px;
    selection-background-color:${cherry};
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border:1px solid ${accent}; }

QComboBox { padding-right:34px; min-width:150px; }
QComboBox::drop-down { subcontrol-origin:padding; subcontrol-position:center right; width:30px; border:0; background:transparent; }
QComboBox::down-arrow { image:url("${down}"); width:12px; height:12px; }
QComboBox QAbstractItemView {
    background:${surface}; color:${text}; border:1px solid ${border};
    selection-background-color:${cherry}; selection-color:${text}; outline:0; padding:4px;
}

QSpinBox { padding:8px 32px 8px 12px; min-width:84px; }
QSpinBox::up-button {
    subcontrol-origin:border; subcontrol-position:top right; width:26px;
    border:0; border-left:1px solid ${border}; border-top-right-radius:8px; background:${surface2};
}
QSpinBox::down-button {
    subcontrol-origin:border; subcontrol-position:bottom right; width:26px;
    border:0; border-left:1px solid ${border}; border-top:1px solid ${border};
    border-bottom-right-radius:8px; background:${surface2};
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background:${cherry}; }
QSpinBox::up-button:pressed, QSpinBox::down-button:pressed { background:${cherry_hi}; }
QSpinBox::up-arrow { image:url("${up}"); width:12px; height:12px; }
QSpinBox::down-arrow { image:url("${down}"); width:12px; height:12px; }

QPushButton {
    background:${surface2}; border:1px solid ${border}; border-radius:10px;
    padding:12px 18px; font-weight:600; color:${text};
}
QPushButton:hover { background:${surface3}; border-color:${accent}; }
QPushButton:disabled { color:${dim}; background:${surface}; border-color:${border}; }
QPushButton#primary { background:${cherry}; border:1px solid ${cherry_hi}; color:${text}; }
QPushButton#primary:hover { background:${cherry_hi}; border-color:${accent}; }
QPushButton#primary:disabled { background:${surface2}; border:1px solid ${border}; color:${dim}; }

QCheckBox { spacing:8px; background:transparent; }
QCheckBox::indicator {
    width:18px; height:18px; border:2px solid ${muted}; border-radius:5px; background:${surface};
}
QCheckBox::indicator:hover { border-color:${accent}; }
QCheckBox::indicator:checked { background:${accent}; border-color:${accent}; image:url("${check}"); }

QTableWidget {
    background:${surface}; alternate-background-color:${surface_alt}; border:1px solid ${border};
    border-radius:12px; gridline-color:transparent;
    selection-background-color:${feld}; selection-color:${wheat};
}
QTableWidget::item { padding:6px 8px; border:0; }
QHeaderView::section {
    background:${surface}; color:${wheat}; padding:12px 10px; border:0;
    border-bottom:1px solid ${border}; font-weight:600;
}
QTableCornerButton::section { background:${surface}; border:0; }

QProgressBar {
    border:0; background:${surface}; border-radius:7px; height:14px;
    text-align:center; color:${text}; font-size:11px;
}
QProgressBar::chunk {
    border-radius:7px;
    background:qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 ${cherry}, stop:1 #C8352B);
}

QScrollBar:vertical { background:transparent; width:10px; margin:2px; }
QScrollBar::handle:vertical { background:${border}; border-radius:4px; min-height:30px; }
QScrollBar::handle:vertical:hover { background:${muted}; }
QScrollBar:horizontal { background:transparent; height:10px; margin:2px; }
QScrollBar::handle:horizontal { background:${border}; border-radius:4px; min-width:30px; }
QScrollBar::handle:horizontal:hover { background:${muted}; }
QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
""")


def make_icons() -> dict[str, str]:
    """Paint the small arrow / check-mark icons the stylesheet needs (Qt draws none by default)."""
    folder = Path(tempfile.gettempdir()) / "IntroCutIcons"
    folder.mkdir(exist_ok=True)

    def paint(name: str, draw) -> str:
        pm = QPixmap(24, 24)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw(p)
        p.end()
        path = folder / f"{name}.png"
        pm.save(str(path))
        return path.as_posix()

    def triangle(up: bool):
        def draw(p: QPainter):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(PALETTE["accent"]))
            pts = (
                [QPointF(4, 16), QPointF(20, 16), QPointF(12, 7)]
                if up
                else [QPointF(4, 8), QPointF(20, 8), QPointF(12, 17)]
            )
            p.drawPolygon(QPolygonF(pts))
        return draw

    def tick(p: QPainter):
        p.setPen(QPen(QColor(PALETTE["bg"]), 3.4, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline(QPolygonF([QPointF(5, 12.5), QPointF(10, 17), QPointF(19, 7)]))

    return {
        "up": paint("up", triangle(True)),
        "down": paint("down", triangle(False)),
        "check": paint("check", tick),
    }


def build_stylesheet(icons: dict[str, str]) -> str:
    return STYLE.substitute(**PALETTE, **icons)


def _setup_logging() -> None:
    """Write the log to %APPDATA%\\IntroCut (falls back to the home folder)."""
    try:
        base = Path(os.environ.get("APPDATA") or Path.home()) / APP
        base.mkdir(parents=True, exist_ok=True)
        target = base / "introcut.log"
    except OSError:
        target = Path("introcut.log")
    logging.basicConfig(
        filename=str(target),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


_setup_logging()


class IntroCutError(RuntimeError):
    pass


class Cancelled(IntroCutError):
    pass


def executable(name: str) -> str:
    """Locate ffmpeg/ffprobe via PATH, local script directory, common folders, or WinGet."""
    found = shutil.which(name)
    if found:
        return found

    exe_name = f"{name}.exe" if os.name == "nt" and not name.endswith(".exe") else name
    script_dir = Path(__file__).resolve().parent

    candidates = [
        script_dir / exe_name,
        script_dir / "bin" / exe_name,
        Path(r"C:\ffmpeg\bin") / exe_name,
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ffmpeg" / "bin" / exe_name,
    ]
    for c in candidates:
        if c.is_file():
            return str(c)

    local = os.environ.get("LOCALAPPDATA", "")
    winget_dir = Path(local) / "Microsoft" / "WinGet" / "Packages" if local else None
    if winget_dir and winget_dir.exists():
        for match in winget_dir.rglob(exe_name):
            return str(match)

    raise IntroCutError(
        f"{name} was not found. Install FFmpeg (run 'winget install Gyan.FFmpeg' in terminal) "
        f"or place {exe_name} next to this script."
    )


def run(args: list[str], *, capture=True) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            args,
            check=True,
            text=True,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or "").strip()[-1600:]
        raise IntroCutError(detail or f"Command failed: {args[0]}") from e


def duration(path: Path) -> float:
    p = run([
        executable("ffprobe"),
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ])
    try:
        return float(p.stdout.strip())
    except ValueError as e:
        raise IntroCutError(f"Could not read duration for {path.name}") from e


def audio_features(
    path: Path, segment_mode: str = "I"
) -> tuple[np.ndarray, float, float]:
    """
    Extract robust 0.1s spectral-flux + log-mel fingerprints for the target half:
    - 'I' (Intro): scans [0, dur / 2]
    - 'O' (Outro): scans [dur / 2, dur]
    """
    dur = duration(path)
    half = dur / 2.0
    if segment_mode == "O":
        scan_start = half
        scan_len = half
    else:
        scan_start = 0.0
        scan_len = half

    sr = 8000
    hop = sr // HOP_RATE  # 800 samples = 0.10s
    win_size = 2048       # ~0.25s overlapping window

    cmd = [executable("ffmpeg"), "-v", "error"]
    if scan_start > 0:
        cmd.extend(["-ss", f"{scan_start:.3f}"])
    cmd.extend([
        "-t",
        f"{scan_len:.3f}",
        "-i",
        str(path),
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "s16le",
        "pipe:1",
    ])

    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode or len(proc.stdout) < win_size * 2:
        return np.empty((0, 32), dtype=np.float32), dur, scan_start

    samples = np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32)
    num_frames = (len(samples) - win_size) // hop + 1
    if num_frames <= 0:
        return np.empty((0, 32), dtype=np.float32), dur, scan_start

    shape = (num_frames, win_size)
    strides = (samples.strides[0] * hop, samples.strides[0])
    frames = np.lib.stride_tricks.as_strided(samples, shape=shape, strides=strides)
    windowed = frames * np.hanning(win_size).astype(np.float32)
    spectra = np.abs(np.fft.rfft(windowed, axis=1))

    # Focus on 120 Hz – 3800 Hz musical band
    lo_bin = max(1, int(120 * win_size / sr))
    hi_bin = min(spectra.shape[1] - 1, int(3800 * win_size / sr))
    bins = np.geomspace(lo_bin, hi_bin, 33).astype(int)
    bands = np.column_stack([
        np.log1p(spectra[:, bins[i] : max(bins[i] + 1, bins[i + 1])].mean(axis=1))
        for i in range(32)
    ])

    bands = (bands - bands.mean(axis=0, keepdims=True)) / (bands.std(axis=0, keepdims=True) + 1e-6)
    bands -= bands.mean(axis=1, keepdims=True)
    bands /= np.linalg.norm(bands, axis=1, keepdims=True) + 1e-6

    return bands.astype(np.float32), dur, scan_start


def locate_audio(
    ref: np.ndarray, target: np.ndarray
) -> tuple[float, float]:
    """Fast 0.1s-resolution sliding dot-product search returning (rel_sec, raw_sim)."""
    m = len(ref)
    n = len(target)
    if m < HOP_RATE * 3 or n < m:
        return 0.0, 0.0

    num_windows = n - m + 1
    strides = (target.strides[0], target.strides[0], target.strides[1])
    windows = np.lib.stride_tricks.as_strided(
        target, shape=(num_windows, m, target.shape[1]), strides=strides
    )

    scores = np.einsum("wfd,fd->w", windows, ref) / m
    best_idx = int(np.argmax(scores))
    best_sim = float(np.clip(scores[best_idx], 0.0, 1.0))

    rel_sec = best_idx / HOP_RATE
    return rel_sec, best_sim


def find_common_diagonal(
    ref: np.ndarray, target: np.ndarray, min_len_sec: float = 10.0
) -> tuple[int, int, float]:
    """
    Computes 2D cross-similarity matrix M = ref @ target.T and extracts the
    longest continuous diagonal run where audio matches.
    """
    if len(ref) == 0 or len(target) == 0:
        return 0, 0, 0.0

    sim_matrix = ref @ target.T
    rows, cols = sim_matrix.shape
    min_frames = int(min_len_sec * HOP_RATE)
    if rows < min_frames or cols < min_frames:
        return 0, 0, 0.0

    kernel = np.ones(15, dtype=np.float32) / 15.0
    best_score = 0.0
    best_span = (0, 0, 0.0)

    for d in range(-(rows - min_frames), cols - min_frames + 1):
        diag = np.diagonal(sim_matrix, offset=d)
        if len(diag) < min_frames:
            continue

        # Cheap pre-filter: a real shared segment needs many clearly-positive
        # frames on its diagonal, so skip the (costlier) smoothing otherwise.
        if np.count_nonzero(diag > 0.25) < min_frames:
            continue

        smooth = np.convolve(diag, kernel, mode="same")
        active = smooth > 0.42
        if active.sum() < min_frames:
            continue

        padded = np.concatenate(([False], active, [False]))
        diffs = np.diff(padded.astype(int))
        starts = np.where(diffs == 1)[0]
        ends = np.where(diffs == -1)[0]

        for s, e in zip(starts, ends):
            run_len = e - s
            if run_len >= min_frames:
                mean_sim = float(diag[s:e].mean())
                rank = run_len * (mean_sim ** 2)
                if rank > best_score and mean_sim >= 0.52:
                    best_score = rank
                    r_start = s if d >= 0 else s - d
                    r_end = r_start + run_len
                    best_span = (r_start, r_end, mean_sim)

    return best_span


@dataclass
class Span:
    """One removable range (an Intro or an Outro) inside a video."""
    kind: str                  # "I" or "O"
    start: float
    end: float
    similarity: float          # normalized 0.0 to 1.0 score
    valid: bool = True         # False if the span is empty or covers the whole video
    should_cut: bool = False   # set by apply_threshold()
    edited: bool = False       # True if the user typed the range by hand


@dataclass
class Match:
    path: Path
    duration: float            # full video duration in seconds
    spans: list[Span] = field(default_factory=list)
    action: str = ""           # set by apply_threshold()
    included: bool = True

    @property
    def should_cut(self) -> bool:
        return any(s.should_cut for s in self.spans)


def apply_threshold(matches: list[Match], threshold_pct: int) -> None:
    """Decide cut vs. copy for every span using the current confidence threshold."""
    thr = threshold_pct / 100.0
    for m in matches:
        for s in m.spans:
            s.should_cut = s.edited or (s.valid and s.similarity >= thr)
        cuts = [s for s in m.spans if s.should_cut]
        if not cuts:
            m.action = f"Copy as-is (<{threshold_pct}%)"
            continue
        text = "Cut " + " + ".join(KIND_NAME[s.kind] for s in cuts)
        if any(s.edited for s in cuts):
            text += " (edited)"
        kept = [KIND_NAME[s.kind] for s in m.spans if not s.should_cut]
        if kept:
            text += f" · keep {', '.join(kept)} (<{threshold_pct}%)"
        m.action = text


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled(CANCEL_MSG)


class _Scaled:
    """Maps a 0-100 progress range onto a slice of the real progress bar."""

    def __init__(self, progress, lo: int, hi: int, prefix: str = ""):
        self.progress, self.lo, self.hi, self.prefix = progress, lo, hi, prefix

    def emit(self, value: int, message: str) -> None:
        self.progress.emit(
            int(self.lo + (self.hi - self.lo) * value / 100), f"{self.prefix}{message}"
        )


def _extract_parallel(
    paths: list[Path], segment_mode: str, progress, max_pct: int,
    cancel: threading.Event | None = None,
) -> list[tuple[np.ndarray, float, float]]:
    results = [None] * len(paths)
    completed = 0
    half_label = "first half (Intro)" if segment_mode == "I" else "second half (Outro)"
    with ThreadPoolExecutor(max_workers=min(8, len(paths))) as pool:
        futures = {
            pool.submit(audio_features, p, segment_mode): i
            for i, p in enumerate(paths)
        }
        for fut in as_completed(futures):
            if cancel is not None and cancel.is_set():
                for f in futures:
                    f.cancel()
                raise Cancelled(CANCEL_MSG)
            idx = futures[fut]
            results[idx] = fut.result()
            completed += 1
            progress.emit(
                int((completed / len(paths)) * max_pct),
                f"Scanning {half_label}: {paths[idx].name} ({completed}/{len(paths)})",
            )
    return results


def _score_to_span(
    kind: str, abs_start: float, abs_end: float, raw_sim: float, dur: float,
    start_buffer: float = 0.0,
) -> Span:
    disp_sim = float(np.clip((raw_sim - 0.15) / 0.70, 0.0, 1.0))
    cut_start = min(abs_start + start_buffer, abs_end)
    invalid_span = abs_end - cut_start <= 0 or (cut_start <= 0.1 and abs_end >= dur - 0.1)
    return Span(
        kind=kind,
        start=cut_start,
        end=abs_end,
        similarity=disp_sim,
        valid=not invalid_span,
    )


def _pair_spans(ref: np.ndarray, targets: list[np.ndarray]) -> list[tuple[int, int, float]]:
    spans = []
    for target in targets:
        r_s, r_e, sim = find_common_diagonal(ref, target, min_len_sec=8.0)
        if r_e > r_s:
            spans.append((r_s, r_e, sim))
    return spans


def _build_matches(
    paths: list[Path], kinds: list[str], per_kind: dict[str, tuple[list[Span], list[float]]]
) -> list[Match]:
    kinds = [k for k in kinds if k in per_kind]
    matches = []
    for i, p in enumerate(paths):
        spans = [per_kind[k][0][i] for k in kinds]
        matches.append(Match(path=p, duration=per_kind[kinds[0]][1][i], spans=spans))
    return matches


def _detect_one(
    paths: list[Path], segment_mode: str, progress,
    cancel: threading.Event | None = None,
) -> tuple[list[Span], list[float]]:
    """Find the shared Intro ('I') or Outro ('O') across all videos."""
    allf = _extract_parallel(paths, segment_mode, progress, max_pct=70, cancel=cancel)
    n = len(paths)

    # Try up to three videos as the reference and keep the one that agrees best
    # with the others. This survives an episode with a cold open or a recap.
    best = None
    for ci in range(min(3, n)):
        _check_cancel(cancel)
        ref_c = allf[ci][0]
        if len(ref_c) < HOP_RATE * 10:
            continue
        progress.emit(
            70 + ci * 5, f"Comparing reference candidate {ci + 1}: {paths[ci].name}…"
        )
        others = [i for i in range(n) if i != ci][:3]
        spans = _pair_spans(ref_c, [allf[i][0] for i in others])
        if not spans:
            continue
        score = sum((e - s) * sim for s, e, sim in spans)
        if best is None or score > best[0]:
            best = (score, ci, others, spans)

    if best is None:
        raise IntroCutError(
            f"No shared {KIND_NAME[segment_mode]} music track was found across episodes. "
            f"Try 'Use reference timestamps'."
        )

    _, ci, others, spans = best
    ref, ref_dur, ref_offset = allf[ci]
    progress.emit(88, "Extracting exact shared audio boundaries…")

    ref_start_idx = int(np.median([s[0] for s in spans]))
    ref_end_idx = int(np.median([s[1] for s in spans]))

    pair_diags = []
    for i in others:
        target = allf[i][0]
        rel_sec, _ = locate_audio(ref[ref_start_idx:ref_end_idx], target)
        t_start_idx = int(round(rel_sec * HOP_RATE))
        length = min(ref_end_idx - ref_start_idx, len(target) - t_start_idx)
        if length > 0:
            d_vals = np.sum(
                ref[ref_start_idx : ref_start_idx + length]
                * target[t_start_idx : t_start_idx + length],
                axis=1,
            )
            pair_diags.append(d_vals)

    if pair_diags:
        min_l = min(len(x) for x in pair_diags)
        mean_profile = np.mean([x[:min_l] for x in pair_diags], axis=0)
        valid = np.where(mean_profile >= 0.35)[0]
        if len(valid) >= HOP_RATE * 6:
            ref_end_idx = ref_start_idx + int(valid[-1]) + 1
            ref_start_idx = ref_start_idx + int(valid[0])

    full_seg = ref[ref_start_idx:ref_end_idx]
    seg_dur = len(full_seg) / HOP_RATE
    ref_abs_start = ref_offset + (ref_start_idx / HOP_RATE)
    buffer = INTRO_START_BUFFER_SECONDS if segment_mode == "I" else 0.0

    progress.emit(93, f"Matching {seg_dur:.1f}s theme track across all {n} videos…")

    result: list[Span] = []
    for i, p in enumerate(paths):
        _check_cancel(cancel)
        if i == ci:
            result.append(Span(segment_mode, ref_abs_start + buffer, ref_abs_start + seg_dur, 1.0))
            continue
        target, dur, t_offset = allf[i]
        rel_start, raw_sim = locate_audio(full_seg, target)
        abs_start = t_offset + rel_start
        abs_end = min(dur, abs_start + seg_dur)
        result.append(_score_to_span(
            segment_mode, abs_start, abs_end, raw_sim, dur, start_buffer=buffer
        ))
    return result, [f[1] for f in allf]


def detect_auto(
    paths: list[Path], segment_mode: str, progress,
    cancel: threading.Event | None = None,
) -> tuple[list[Match], str]:
    """segment_mode: 'I' (Intro), 'O' (Outro) or 'B' (both)."""
    if len(paths) < 2:
        raise IntroCutError(
            "Select at least two videos for automatic common-segment detection."
        )

    kinds = ["I", "O"] if segment_mode == "B" else [segment_mode]
    per_kind: dict[str, tuple[list[Span], list[float]]] = {}
    notes: list[str] = []
    for idx, k in enumerate(kinds):
        _check_cancel(cancel)
        sub = _Scaled(
            progress,
            idx * 100 // len(kinds),
            (idx + 1) * 100 // len(kinds),
            f"{KIND_NAME[k]}: " if len(kinds) > 1 else "",
        )
        try:
            per_kind[k] = _detect_one(paths, k, sub, cancel)
        except Cancelled:
            raise
        except IntroCutError as e:
            if len(kinds) == 1:
                raise
            logging.warning("%s detection failed: %s", KIND_NAME[k], e)
            notes.append(f"no shared {KIND_NAME[k]} found")

    if not per_kind:
        raise IntroCutError(
            "No shared Intro or Outro music track was found across episodes. "
            "Try 'Use reference timestamps'."
        )

    label = {
        "I": "Automatic Intro match",
        "O": "Automatic Outro match",
        "B": "Automatic Intro & Outro match",
    }[segment_mode]
    if notes:
        label += f" ({'; '.join(notes)})"
    return _build_matches(paths, kinds, per_kind), label


def _manual_one(
    paths: list[Path],
    reference_path: Path,
    start: float,
    end: float,
    kind: str,
    progress,
    cancel: threading.Event | None = None,
) -> tuple[list[Span], list[float]]:
    ref_audio, ref_dur, ref_offset = audio_features(reference_path, kind)
    name = KIND_NAME[kind]
    if start < 0 or end <= start or end > ref_dur:
        raise IntroCutError(
            f"The selected {name} timestamp range is outside the reference video's duration."
        )

    half = ref_dur / 2.0
    if kind == "I" and end > half + 5:
        raise IntroCutError(
            f"Intro only searches the first half (00:00 to {MainWindow.stamp(half)}). "
            f"The Intro range you entered goes past that."
        )
    if kind == "O" and start < half - 5:
        raise IntroCutError(
            f"Outro only searches the second half ({MainWindow.stamp(half)} to {MainWindow.stamp(ref_dur)}). "
            f"The Outro range you entered starts before that."
        )

    a = max(0, int(round((start - ref_offset) * HOP_RATE)))
    b = min(len(ref_audio), int(round((end - ref_offset) * HOP_RATE)))
    segment = ref_audio[a:b]
    seg_dur = end - start
    if seg_dur < 4.0 or len(segment) < HOP_RATE * 4:
        raise IntroCutError(f"The {name} reference segment must be at least four seconds.")

    allf = _extract_parallel(paths, kind, progress, max_pct=95, cancel=cancel)
    buffer = INTRO_START_BUFFER_SECONDS if kind == "I" else 0.0
    spans = []
    for p, (target_audio, dur, t_offset) in zip(paths, allf):
        _check_cancel(cancel)
        rel_pos, raw_sim = locate_audio(segment, target_audio)
        abs_pos = t_offset + rel_pos
        finish = min(dur, abs_pos + seg_dur)
        spans.append(_score_to_span(kind, abs_pos, finish, raw_sim, dur, start_buffer=buffer))
    return spans, [f[1] for f in allf]


def manual_matches(
    paths: list[Path],
    reference_path: Path,
    ranges: dict[str, tuple[float, float]],
    progress,
    cancel: threading.Event | None = None,
) -> list[Match]:
    kinds = [k for k in ("I", "O") if k in ranges]
    per_kind = {}
    for idx, k in enumerate(kinds):
        sub = _Scaled(
            progress,
            idx * 100 // len(kinds),
            (idx + 1) * 100 // len(kinds),
            f"{KIND_NAME[k]}: " if len(kinds) > 1 else "",
        )
        start, end = ranges[k]
        per_kind[k] = _manual_one(paths, reference_path, start, end, k, sub, cancel)
    return _build_matches(paths, kinds, per_kind)


def copy_untouched(src: Path, output: Path):
    """Copy original video file as-is without any editing when confidence is low."""
    uid = uuid.uuid4().hex[:8]
    tmp = output.parent / f"_introcut_copy_{uid}{output.suffix}"
    try:
        shutil.copy2(src, tmp)
        tmp.replace(output)
    finally:
        tmp.unlink(missing_ok=True)


def _ffmpeg_cut(
    src: Path,
    dst: Path,
    *,
    ss: float | None = None,
    t: float | None = None,
    precise: bool = False,
) -> None:
    """
    Cut one piece of `src` into `dst`, keeping every video/audio stream
    (and subtitles when the output container accepts them).
    """
    for with_subs in (True, False):
        cmd = [executable("ffmpeg"), "-hide_banner", "-y"]
        if ss is not None:
            cmd += ["-ss", f"{ss:.3f}"]
        cmd += ["-i", str(src)]
        if t is not None:
            cmd += ["-t", f"{t:.3f}"]
        cmd += ["-map", "0:v?", "-map", "0:a?"]
        if with_subs:
            cmd += ["-map", "0:s?"]
        cmd += PRECISE_CODEC if precise else ["-c", "copy"]
        cmd += ["-avoid_negative_ts", "make_zero", str(dst)]
        try:
            run(cmd)
            return
        except IntroCutError:
            dst.unlink(missing_ok=True)
            if not with_subs:
                raise


def render(match: Match, output: Path, precise: bool = False):
    """
    If nothing in the match is confident enough to cut, copies the original as-is.
    Otherwise removes every selected span (Intro, Outro or both) and joins what is left.

    precise=False: lossless stream copy (fast, but cuts snap to keyframes).
    precise=True:  re-encodes video with x264 CRF 18 for frame-accurate cuts.
    """
    if not match.should_cut:
        copy_untouched(match.path, output)
        return

    d = duration(match.path)

    # Collect the valid ranges to remove, sorted and merged.
    cuts = sorted(
        (max(0.0, s.start), min(d, s.end))
        for s in match.spans
        if s.should_cut and s.start >= 0 and s.end > s.start and s.end <= d + 0.5
    )
    merged: list[tuple[float, float]] = []
    for a, b in cuts:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))

    # Everything between the cuts is what we keep.
    keeps: list[tuple[float, float]] = []
    pos = 0.0
    for a, b in merged:
        if a - pos > 0.25:
            keeps.append((pos, a))
        pos = max(pos, b)
    if d - pos > 0.25:
        keeps.append((pos, d))

    if not merged or not keeps:
        copy_untouched(match.path, output)
        return

    uid = uuid.uuid4().hex[:8]
    out_dir = output.parent
    ext = output.suffix
    tmp = out_dir / f"_introcut_tmp_{uid}{ext}"
    parts = [out_dir / f"_introcut_p{n}_{uid}{ext}" for n in range(len(keeps))]
    concat_list = out_dir / f"_introcut_list_{uid}.txt"

    def cut_piece(span: tuple[float, float], dst: Path) -> None:
        a, b = span
        _ffmpeg_cut(
            match.path,
            dst,
            ss=a if a > 0 else None,
            t=None if abs(b - d) < 1e-6 else b - a,
            precise=precise,
        )

    try:
        if len(keeps) == 1:
            cut_piece(keeps[0], tmp)
            tmp.replace(output)
            return

        for span, part in zip(keeps, parts):
            cut_piece(span, part)

        def quoted(p: Path) -> str:
            return p.resolve().as_posix().replace("'", "'\\''")

        concat_list.write_text(
            "".join(f"file '{quoted(p)}'\n" for p in parts),
            encoding="utf-8",
        )
        run([
            executable("ffmpeg"),
            "-hide_banner",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-map",
            "0",
            "-c",
            "copy",
            str(tmp),
        ])
        tmp.replace(output)
    finally:
        for f in (tmp, *parts, concat_list):
            f.unlink(missing_ok=True)


def write_report(path: Path, matches: list[Match], failures: dict[str, str]) -> None:
    """Save a CSV record of what was done to each file."""
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow([
            "video",
            "intro_start_sec", "intro_end_sec", "intro_similarity_pct",
            "outro_start_sec", "outro_end_sec", "outro_similarity_pct",
            "action", "result",
        ])
        for m in matches:
            err = failures.get(m.path.name)
            row = [m.path.name]
            for kind in ("I", "O"):
                s = next((x for x in m.spans if x.kind == kind), None)
                if s is None:
                    row += ["", "", ""]
                else:
                    row += [f"{s.start:.1f}", f"{s.end:.1f}", f"{s.similarity * 100:.0f}"]
            row += [m.action, f"FAILED: {err}" if err else "ok"]
            w.writerow(row)


class Worker(QObject):
    progress = Signal(int, str)
    done = Signal(object, str)
    failed = Signal(str)

    def __init__(self, fn, cancel: threading.Event):
        super().__init__()
        self.fn = fn
        self.cancel = cancel

    def run(self):
        try:
            self.done.emit(*self.fn(self.progress, self.cancel))
        except Cancelled:
            self.failed.emit(CANCEL_MSG)
        except Exception as e:
            logging.exception("Analysis/processing failed")
            self.failed.emit(str(e))


class TimestampDialog(QDialog):
    def __init__(self, segment_mode: str, parent=None):
        super().__init__(parent)
        titles = {"I": "Intro (First Half)", "O": "Outro (Second Half)", "B": "Intro & Outro"}
        self.setWindowTitle(f"Manual reference segment — {titles[segment_mode]}")
        self.setMinimumWidth(480)
        kinds = ["I", "O"] if segment_mode == "B" else [segment_mode]

        self.ref = QComboBox()
        form = QFormLayout(self)
        form.addRow("Reference video", self.ref)

        self.fields: dict[str, tuple[QLineEdit, QLineEdit]] = {}
        for k in kinds:
            start = QLineEdit("00:00:24" if k == "I" else "00:00:00")
            end = QLineEdit("00:01:07" if k == "I" else "00:00:00")
            self.fields[k] = (start, end)
            form.addRow(f"{KIND_NAME[k]} starts (HH:MM:SS)", start)
            form.addRow(f"{KIND_NAME[k]} ends (HH:MM:SS)", end)

        hint = {
            "I": "IntroCut searches the first half of every video for this audio.",
            "O": "IntroCut searches the second half of every video for this audio.",
            "B": "IntroCut searches the first half for the Intro and the second half for the Outro.",
        }[segment_mode]
        note = QLabel(hint)
        note.setObjectName("muted")
        note.setWordWrap(True)
        form.addRow(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def set_outro_default(self, video_duration: float) -> None:
        if "O" in self.fields:
            start, end = self.fields["O"]
            start.setText(MainWindow.stamp(max(0, video_duration - 20)))
            end.setText(MainWindow.stamp(video_duration))

    def ranges(self) -> dict[str, tuple[float, float]]:
        return {
            k: (self.seconds(s.text()), self.seconds(e.text()))
            for k, (s, e) in self.fields.items()
        }

    @staticmethod
    def seconds(text: str) -> float:
        bits = text.strip().split(":")
        if len(bits) not in (2, 3):
            raise ValueError("Use MM:SS or HH:MM:SS")
        return sum(float(x) * (60**i) for i, x in enumerate(reversed(bits)))


TIMESTAMP_RE = re.compile(r"\d+(?::\d+){1,2}(?:\.\d+)?")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("IntroCut | Fast Lossless Intro & Outro Remover")
        self.resize(1180, 780)
        self.setAcceptDrops(True)
        self.paths: list[Path] = []
        self.matches: list[Match] = []
        self.mode = ""
        self.thread: QThread | None = None
        self.worker: Worker | None = None
        self.cancel_event = threading.Event()
        self._filling = False

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(32, 26, 32, 26)
        layout.setSpacing(16)
        title = QLabel("IntroCut")
        title.setObjectName("title")
        layout.addWidget(title)
        subtitle = QLabel(
            "Matches at or above the confidence threshold are cut; the rest are copied untouched "
            "so your full batch stays together. Drag a folder onto this window to load it."
        )
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        top = QHBoxLayout()
        self.folder = QLineEdit()
        self.folder.setPlaceholderText("Choose a folder containing videos…")
        self.folder.setReadOnly(True)
        choose = QPushButton("Choose folder")
        choose.clicked.connect(self.choose_folder)
        top.addWidget(self.folder, 1)
        top.addWidget(choose)
        layout.addLayout(top)
        self.status = QLabel(
            "Original files are never changed. Stream-copied outputs keep original quality and small size."
        )
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        actions = QHBoxLayout()
        self.target_combo = QComboBox()
        self.target_combo.addItems(["Intro", "Outro", "Intro & Outro"])
        self.target_combo.setToolTip(
            "Intro: scans the first half of each video.\n"
            "Outro: scans the second half of each video.\n"
            "Intro & Outro: removes both in a single pass."
        )
        self.auto_btn = QPushButton("✦  Detect automatically")
        self.auto_btn.setObjectName("primary")
        self.auto_btn.clicked.connect(self.auto)
        self.manual_btn = QPushButton("Use reference timestamps")
        self.manual_btn.clicked.connect(self.manual)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_work)
        actions.addWidget(self.target_combo)
        actions.addWidget(self.auto_btn)
        actions.addWidget(self.manual_btn)
        actions.addWidget(self.cancel_btn)
        actions.addStretch()
        layout.addLayout(actions)

        options = QHBoxLayout()
        options.setSpacing(12)
        options.addWidget(QLabel("Cut when similarity ≥"))
        self.threshold_spin = QSpinBox()
        self.threshold_spin.setRange(50, 99)
        self.threshold_spin.setValue(DEFAULT_THRESHOLD)
        self.threshold_spin.setSuffix(" %")
        self.threshold_spin.valueChanged.connect(self.on_threshold_changed)
        options.addWidget(self.threshold_spin)
        self.precise_check = QCheckBox("Precise cuts (re-encodes video, slower)")
        self.precise_check.setToolTip(
            "Off: lossless stream copy. Fast, but cut points snap to keyframes.\n"
            "On: re-encodes video with x264 (CRF 18) for frame-accurate cuts."
        )
        options.addWidget(self.precise_check)
        options.addStretch()
        layout.addLayout(options)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Include", "Video", "Matched range (editable)", "Export action", "Similarity"]
        )
        hdr = self.table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setMinimumSectionSize(70)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 80)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col in (2, 3, 4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.itemChanged.connect(self.on_item_changed)
        layout.addWidget(self.table, 1)
        self.progress = QProgressBar()
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        bottom = QHBoxLayout()
        self.summary = QLabel("Select a folder to begin.")
        self.summary.setObjectName("muted")
        self.preview_btn = QPushButton("Preview selected match")
        self.preview_btn.clicked.connect(self.preview_selected)
        self.process_btn = QPushButton("Export all to output folder")
        self.process_btn.setObjectName("primary")
        self.process_btn.setEnabled(False)
        self.process_btn.clicked.connect(self.process)
        bottom.addWidget(self.summary, 1)
        bottom.addWidget(self.preview_btn)
        bottom.addWidget(self.process_btn)
        layout.addLayout(bottom)

    # ---- drag & drop -------------------------------------------------------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.is_busy():
            return
        for url in event.mimeData().urls():
            local = Path(url.toLocalFile())
            if local.is_dir():
                self.load_folder(str(local))
                return
            if local.is_file():
                self.load_folder(str(local.parent))
                return

    # ---- state helpers -----------------------------------------------------
    def is_busy(self) -> bool:
        return self.thread is not None and self.thread.isRunning()

    def set_busy(self, busy: bool):
        self.auto_btn.setEnabled(not busy)
        self.manual_btn.setEnabled(not busy)
        self.target_combo.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)
        self.threshold_spin.setEnabled(not busy)
        self.precise_check.setEnabled(not busy)
        self.process_btn.setEnabled(
            not busy and any(m.included for m in self.matches)
        )

    def resolve_segment_mode(self) -> str:
        return ("I", "O", "B")[self.target_combo.currentIndex()]

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose video folder")
        if folder:
            self.load_folder(folder)

    def load_folder(self, folder: str):
        self.paths = sorted(
            [
                p
                for p in Path(folder).iterdir()
                if p.is_file() and p.suffix.lower() in VIDEO_EXTS
            ],
            key=lambda p: p.name.lower(),
        )
        self.folder.setText(folder)
        self.matches = []
        self._filling = True
        self.table.setRowCount(0)
        self._filling = False
        self.process_btn.setEnabled(False)
        self.status.setText(f"Found {len(self.paths)} supported videos.")
        self.summary.setText("Choose automatic detection or reference timestamps.")

    # ---- background work ---------------------------------------------------
    def launch(self, fn):
        if self.is_busy():
            return
        self.progress.setValue(0)
        self.cancel_event = threading.Event()
        self.set_busy(True)
        self.thread = QThread(self)
        self.worker = Worker(fn, self.cancel_event)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self.on_progress)
        self.worker.failed.connect(self.failed)
        self.worker.done.connect(self.thread.quit)
        self.worker.failed.connect(self.thread.quit)
        self.thread.finished.connect(self.worker.deleteLater)
        return self.worker

    def start_analysis(self, fn):
        worker = self.launch(fn)
        if worker is None:
            return
        worker.done.connect(self.analysis_done)
        self.thread.start()

    def cancel_work(self):
        self.cancel_event.set()
        self.cancel_btn.setEnabled(False)
        self.status.setText("Cancelling after the current step finishes…")

    def auto(self):
        if len(self.paths) < 2:
            return QMessageBox.warning(
                self, "More videos needed", "Select a folder with at least two videos."
            )
        seg_mode = self.resolve_segment_mode()
        self.mode = "Automatic"
        paths = list(self.paths)
        self.start_analysis(
            lambda progress, cancel: detect_auto(paths, seg_mode, progress, cancel)
        )

    def manual(self):
        if len(self.paths) < 1:
            return QMessageBox.warning(
                self, "Choose a folder", "Select the video folder first."
            )
        seg_mode = self.resolve_segment_mode()
        dlg = TimestampDialog(seg_mode, self)
        dlg.ref.addItems([p.name for p in self.paths])
        try:
            dlg.set_outro_default(duration(self.paths[0]))
        except Exception:
            pass
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            ranges = dlg.ranges()
        except ValueError as e:
            return QMessageBox.warning(self, "Invalid timestamps", str(e))
        ref = self.paths[dlg.ref.currentIndex()]
        paths = list(self.paths)
        self.mode = "Manual"
        label = {
            "I": "Reference Intro search",
            "O": "Reference Outro search",
            "B": "Reference Intro & Outro search",
        }[seg_mode]
        self.start_analysis(
            lambda progress, cancel: (
                manual_matches(paths, ref, ranges, progress, cancel),
                label,
            )
        )

    def on_progress(self, value, message):
        self.progress.setValue(value)
        self.status.setText(message)

    def analysis_done(self, matches, label):
        self.matches = matches
        apply_threshold(self.matches, self.threshold_spin.value())
        self.set_busy(False)
        self.fill_table()
        self.progress.setValue(100)
        self.status.setText(
            label
            + " complete. Review matches (double-click a range to edit it), then export."
        )

    def failed(self, message):
        self.set_busy(False)
        if message == CANCEL_MSG:
            self.progress.setValue(0)
            self.status.setText("Cancelled.")
            return
        self.status.setText("Detection needs your review.")
        QMessageBox.warning(
            self,
            "Could not complete the task",
            message
            + "\n\nFor detection problems, try 'Use reference timestamps' or check that Intro / Outro / Intro & Outro is set correctly.",
        )

    # ---- table -------------------------------------------------------------
    def on_threshold_changed(self, _value):
        if self.matches:
            apply_threshold(self.matches, self.threshold_spin.value())
            self.fill_table()

    def on_item_changed(self, item):
        if self._filling or item.column() != 2 or item.row() >= len(self.matches):
            return
        m = self.matches[item.row()]
        try:
            nums = TIMESTAMP_RE.findall(item.text())
            if len(nums) != 2 * len(m.spans):
                raise ValueError
            new = []
            for i in range(len(m.spans)):
                start = TimestampDialog.seconds(nums[2 * i])
                end = TimestampDialog.seconds(nums[2 * i + 1])
                if start < 0 or end <= start or end > m.duration + 0.5:
                    raise ValueError
                new.append((start, end))
        except ValueError:
            QMessageBox.warning(
                self,
                "Invalid range",
                "Keep one start – end pair per segment, for example\n"
                "Intro 00:00:24.0 – 00:01:07.5\n"
                "and make sure every time is inside the video's length.",
            )
            QTimer.singleShot(0, self.fill_table)
            return
        for span, (a, b) in zip(m.spans, new):
            if abs(a - span.start) > 1e-3 or abs(b - span.end) > 1e-3:
                span.start, span.end, span.edited = a, b, True
        apply_threshold(self.matches, self.threshold_spin.value())
        QTimer.singleShot(0, self.fill_table)

    def on_include_changed(self, row: int, state: int):
        self.matches[row].included = bool(state)
        self.update_summary()

    def update_summary(self):
        thr = self.threshold_spin.value()
        to_cut = sum(1 for m in self.matches if m.included and m.should_cut)
        to_copy = sum(1 for m in self.matches if m.included and not m.should_cut)
        self.summary.setText(
            f"{to_cut} to cut (≥{thr}%) · {to_copy} to copy untouched (<{thr}%) · {len(self.matches)} total"
        )
        self.process_btn.setEnabled(
            not self.is_busy() and any(m.included for m in self.matches)
        )

    def fill_table(self):
        self._filling = True
        try:
            self.table.setRowCount(len(self.matches))
            for i, m in enumerate(self.matches):
                check = QCheckBox()
                check.setChecked(m.included)
                check.stateChanged.connect(
                    lambda state, row=i: self.on_include_changed(row, state)
                )
                holder = QWidget()
                holder.setStyleSheet("background:transparent;")
                hl = QHBoxLayout(holder)
                hl.setContentsMargins(0, 0, 0, 0)
                hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                hl.addWidget(check)
                self.table.setCellWidget(i, 0, holder)

                range_text = "  ·  ".join(
                    f"{KIND_NAME[s.kind]} {self.stamp(s.start)} – {self.stamp(s.end)}"
                    for s in m.spans
                )
                if len(m.spans) == 1:
                    sim_text = f"{m.spans[0].similarity:.0%}"
                else:
                    sim_text = "  ·  ".join(
                        f"{KIND_NAME[s.kind][0]} {s.similarity:.0%}" for s in m.spans
                    )
                self.table.setItem(i, 1, QTableWidgetItem(m.path.name))
                self.table.setItem(i, 2, QTableWidgetItem(range_text))
                self.table.setItem(i, 3, QTableWidgetItem(m.action))
                self.table.setItem(i, 4, QTableWidgetItem(sim_text))
                for col in (1, 3, 4):
                    it = self.table.item(i, col)
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
        finally:
            self._filling = False
        self.update_summary()

    @staticmethod
    def stamp(s):
        s = max(0.0, float(s))
        n = int(s)
        tenth = int(round((s - n) * 10))
        if tenth == 10:
            n += 1
            tenth = 0
        return f"{n//3600:02d}:{n%3600//60:02d}:{n%60:02d}.{tenth}"

    # ---- preview / export --------------------------------------------------
    def preview_selected(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.matches):
            return QMessageBox.information(
                self, "Select a video", "Select a match row first."
            )
        match = self.matches[row]
        if not match.spans:
            return
        span = match.spans[0]
        if len(match.spans) > 1:
            box = QMessageBox(self)
            box.setWindowTitle("Preview which part?")
            box.setText("Which segment do you want to preview?")
            b_intro = box.addButton("Intro", QMessageBox.ButtonRole.AcceptRole)
            b_outro = box.addButton("Outro", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            clicked = box.clickedButton()
            if clicked is b_intro:
                span = next(s for s in match.spans if s.kind == "I")
            elif clicked is b_outro:
                span = next(s for s in match.spans if s.kind == "O")
            else:
                return
        try:
            preview_dir = Path(tempfile.gettempdir()) / "IntroCutPreview"
            preview_dir.mkdir(exist_ok=True)
            for old in preview_dir.glob("preview_*.mp4"):
                try:
                    old.unlink()
                except OSError:
                    pass  # still open in a player; leave it
            preview = preview_dir / f"preview_{uuid.uuid4().hex[:6]}.mp4"
            lead = min(3.0, span.start)
            ss = span.start - lead
            length = lead + min(8.0, max(1.0, span.end - span.start))
            # Short re-encoded clip: starts 3s before the match so you can hear the lead-in.
            run([
                executable("ffmpeg"),
                "-hide_banner",
                "-y",
                "-ss",
                f"{ss:.3f}",
                "-i",
                str(match.path),
                "-t",
                f"{length:.3f}",
                "-map",
                "0:v:0?",
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "28",
                "-c:a",
                "aac",
                "-sn",
                str(preview),
            ])
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(preview)))
        except Exception as e:
            QMessageBox.warning(self, "Preview failed", str(e))

    def process(self):
        chosen = [m for m in self.matches if m.included]
        if not chosen:
            return
        out = Path(self.folder.text()) / "IntroCut_Output"
        if any((out / m.path.name).exists() for m in chosen):
            ans = QMessageBox.question(
                self,
                "Replace existing outputs?",
                f"Some output files already exist in {out}. Replace them?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        precise = self.precise_check.isChecked()
        thr = self.threshold_spin.value()
        to_cut = sum(1 for m in chosen if m.should_cut)
        to_copy = len(chosen) - to_cut
        method = "re-encoded (frame-accurate)" if precise else "lossless stream copy"
        ans = QMessageBox.question(
            self,
            "Confirm batch export",
            f"Export {len(chosen)} video(s) to:\n{out}\n\n"
            f"• {to_cut} video(s) ≥{thr}% confidence or edited: cut ({method})\n"
            f"• {to_copy} video(s) <{thr}% confidence: copy original as-is\n\n"
            f"Original files will remain untouched.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        def work(progress, cancel):
            out.mkdir(exist_ok=True)
            failures: dict[str, str] = {}
            for i, m in enumerate(chosen):
                _check_cancel(cancel)
                verb = "Cutting" if m.should_cut else "Copying original"
                progress.emit(
                    int(i / len(chosen) * 100), f"{verb}: {m.path.name}…"
                )
                try:
                    render(m, out / m.path.name, precise)
                except IntroCutError as e:
                    logging.error("Export failed for %s: %s", m.path.name, e)
                    failures[m.path.name] = str(e)[-300:]
            try:
                write_report(out / "IntroCut_report.csv", chosen, failures)
            except OSError:
                logging.exception("Could not write report")
            ok = len(chosen) - len(failures)
            summary = f"{ok} of {len(chosen)} exported"
            if failures:
                names = "\n".join(f"• {n}" for n in list(failures)[:10])
                summary += f"\n\n{len(failures)} failed (see IntroCut_report.csv):\n{names}"
            return (out, summary)

        worker = self.launch(work)
        if worker is None:
            return
        worker.done.connect(self.export_done)
        self.thread.start()

    def export_done(self, out, summary):
        self.set_busy(False)
        self.progress.setValue(100)
        self.status.setText(f"Export finished · {out}")
        QMessageBox.information(
            self,
            "Export finished",
            f"{summary}\n\nOutput folder:\n{out}\n\nOriginals were not modified.",
        )


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet(make_icons()))
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()