# Media Automation Tools

Two Python utilities for batch-processing video files (such as TV series and anime) without modifying the original source files.

## 1. IntroCut (`intro_Outro.py`)
A Windows desktop GUI (PySide6) that detects repeated intros and/or outros using audio fingerprinting, removes the matched segments, and exports the cleaned episodes.

* **Features**
  * Automatic common-segment detection (Intro, Outro, or Both) or manual reference timestamps
  * Fast lossless stream-copy export by default, plus an optional frame-accurate re-encode mode (`libx264` CRF 18)
  * Confidence threshold slider (copies low-confidence files untouched) and CSV batch report
* **Requirements**
  * Python 3.10+
  * `ffmpeg` and `ffprobe` (in `PATH`, next to the script, or installed via `winget install Gyan.FFmpeg`)
  * Dependencies: `pip install -r requirements.txt`
* **Run**
  ```powershell
  python intro_Outro.py
  ```

---

## 2. MKV Default Track Maker (`Audio_Subtitle.py`)
A fast, parallel CLI tool that sets one default audio track and (optionally) one default subtitle track across all `.mkv` files in a folder using MKVToolNix remuxing.

* **Features**
  * No video/audio re-encoding; original files are never modified
  * Duplicate-safe track selection (numbers identical tracks by position)
  * Preserves forced subtitle flags and re-scans every output file to verify flags before finalizing
* **Requirements**
  * Python 3.10+ (no third-party Python packages required)
  * [MKVToolNix](https://mkvtoolnix.download/) (`mkvmerge.exe`)
* **Run**
  ```powershell
  python Audio_Subtitle.py
  ```
  *(Optional CLI flags: `--folder`, `--mkvmerge`, `--no-gui`, `--scan-workers`, `--remux-workers`, `--copy-workers`, `--retries`)*