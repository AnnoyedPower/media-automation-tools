#!/usr/bin/env python3
"""MKV Default Track Maker - verified, parallel remux edition (duplicate-safe).

Selects one default audio track and (optionally) one default subtitle track
for every MKV in a folder. Original files are never modified. All outputs are
remuxed with MKVToolNix; audio/video are not decoded or re-encoded.

What changed in this version:
- FIX: files with several identical tracks (e.g. two "English" PGS subtitle
  tracks with the same title, language and flags) are no longer skipped.
  Identical tracks are numbered by their position inside each file
  ("duplicate 1 of 2", "duplicate 2 of 2") and appear as separate menu
  entries, so YOU choose which one you want and it is applied to every file
  that has the same layout.
- Files that still cannot be matched safely are copied unchanged and reported.
- If nothing can be remuxed, the script warns you and stops before copying.
- Forced-subtitle flags are preserved from the source files.
- Every remuxed output is re-scanned and verified before it replaces the
  temporary file; transient failures are retried.

Requires: Python 3.10+ and MKVToolNix (mkvmerge.exe).
No third-party Python packages are required.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, Sequence


APP_NAME = "MKV Default Track Maker - Verified Fast Edition"
SUPPORTED_SUFFIXES = {".mkv"}
MAX_SCAN_WORKERS = 16
MAX_REMUX_WORKERS = 6
MAX_COPY_WORKERS = 6

LANGUAGE_ALIASES: dict[str, set[str]] = {
    "arabic": {"ar", "ara", "arabic"},
    "bengali": {"bn", "ben", "bengali"},
    "bulgarian": {"bg", "bul", "bulgarian"},
    "chinese": {"zh", "zho", "chi", "chinese", "中文"},
    "czech": {"cs", "ces", "cze", "czech"},
    "danish": {"da", "dan", "danish"},
    "dutch": {"nl", "nld", "dut", "dutch"},
    "english": {"en", "eng", "english"},
    "finnish": {"fi", "fin", "finnish"},
    "french": {"fr", "fra", "fre", "french"},
    "german": {"de", "deu", "ger", "german"},
    "greek": {"el", "ell", "gre", "greek"},
    "hebrew": {"he", "heb", "hebrew"},
    "hindi": {"hi", "hin", "hindi"},
    "hungarian": {"hu", "hun", "hungarian"},
    "indonesian": {"id", "ind", "indonesian"},
    "italian": {"it", "ita", "italian"},
    "japanese": {"ja", "jpn", "japanese", "日本語"},
    "korean": {"ko", "kor", "korean", "한국어"},
    "malay": {"ms", "msa", "may", "malay"},
    "norwegian": {"no", "nor", "nob", "norwegian"},
    "polish": {"pl", "pol", "polish"},
    "portuguese": {"pt", "por", "portuguese"},
    "romanian": {"ro", "ron", "rum", "romanian"},
    "russian": {"ru", "rus", "russian"},
    "spanish": {"es", "spa", "spanish"},
    "swedish": {"sv", "swe", "swedish"},
    "tagalog": {"tl", "tgl", "fil", "tagalog", "filipino"},
    "tamil": {"ta", "tam", "tamil", "தமிழ்"},
    "telugu": {"te", "tel", "telugu", "తెలుగు"},
    "thai": {"th", "tha", "thai", "ไทย"},
    "turkish": {"tr", "tur", "turkish"},
    "ukrainian": {"uk", "ukr", "ukrainian"},
    "vietnamese": {"vi", "vie", "vietnamese"},
}

CODE_TO_LANGUAGE = {
    alias: canonical
    for canonical, aliases in LANGUAGE_ALIASES.items()
    for alias in aliases
}


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "").casefold()
    return " ".join(re.findall(r"[^\W_]+", value, flags=re.UNICODE))


def language_from_value(value: str) -> str:
    cleaned = normalize_text(value).replace(" ", "-")
    if not cleaned or cleaned in {"und", "zxx", "mul"}:
        return ""
    primary = cleaned.split("-", 1)[0]
    if primary in CODE_TO_LANGUAGE:
        return CODE_TO_LANGUAGE[primary]
    if len(primary) in {2, 3} and primary.isalpha():
        return f"code:{primary}"
    return ""


def language_from_title(title: str) -> str:
    normalized = normalize_text(title)
    tokens = set(normalized.split())
    for canonical, aliases in LANGUAGE_ALIASES.items():
        for alias in aliases:
            alias_norm = normalize_text(alias)
            if not alias_norm:
                continue
            if " " in alias_norm and alias_norm in normalized:
                return canonical
            if " " not in alias_norm and alias_norm in tokens:
                return canonical
    return ""


def language_display(track_language: str, language_ietf: str, title: str) -> str:
    key = (
        language_from_value(language_ietf)
        or language_from_value(track_language)
        or language_from_title(title)
    )
    if key.startswith("code:"):
        return key[5:]
    if key:
        return key.title()
    return language_ietf or track_language or "Undetermined"


def title_role(title: str, forced_flag: bool, hearing_impaired: bool) -> tuple[str, ...]:
    tokens = set(normalize_text(title).split())
    role: list[str] = []
    if {"commentary", "comment"} & tokens:
        role.append("commentary")
    if {"sign", "signs", "song", "songs"} & tokens:
        role.append("signs-songs")
    if "forced" in tokens or forced_flag:
        role.append("forced")
    if "sdh" in tokens or "cc" in tokens or hearing_impaired or (
        "hearing" in tokens and "impaired" in tokens
    ):
        role.append("sdh")
    if "descriptive" in tokens or "description" in tokens:
        role.append("descriptive")
    return tuple(sorted(set(role)))


def title_identity(title: str) -> str:
    aliases = {
        normalize_text(alias)
        for values in LANGUAGE_ALIASES.values()
        for alias in values
        if normalize_text(alias) and " " not in normalize_text(alias)
    }
    return " ".join(
        token for token in normalize_text(title).split() if token not in aliases
    )


@dataclass(frozen=True)
class Track:
    id: int
    kind: str
    title: str
    language: str
    language_ietf: str
    codec: str
    channels: str
    default: bool
    forced_flag: bool
    enabled: bool
    hearing_impaired: bool
    # Position among tracks of the same kind that are otherwise identical
    # inside ONE file (0-based) and how many such identical tracks exist.
    dup_index: int = 0
    dup_count: int = 1

    @property
    def language_key(self) -> str:
        return (
            language_from_value(self.language_ietf)
            or language_from_value(self.language)
            or language_from_title(self.title)
        )

    @property
    def role(self) -> tuple[str, ...]:
        return title_role(self.title, self.forced_flag, self.hearing_impaired)

    @property
    def title_key(self) -> str:
        return normalize_text(self.title)

    @property
    def display_name(self) -> str:
        return self.title.strip() or language_display(
            self.language, self.language_ietf, self.title
        )

    @property
    def language_label(self) -> str:
        value = language_display(self.language, self.language_ietf, self.title)
        tag = self.language_ietf or self.language
        if tag and tag.casefold() != value.casefold():
            return f"{value} ({tag})"
        return value

    def selection_key(self) -> tuple[str, tuple[str, ...], str]:
        return (
            self.language_key,
            self.role,
            title_identity(self.title) or self.title_key,
        )


@dataclass
class ScanResult:
    path: Path
    audio_tracks: list[Track]
    subtitle_tracks: list[Track]
    error: str | None = None


@dataclass
class MatchResult:
    track: Track | None
    reason: str | None = None
    candidates: tuple[Track, ...] = ()


@dataclass
class FilePlan:
    scan: ScanResult
    audio: Track
    subtitle: Track | None


@dataclass
class ReportItem:
    file_name: str
    reason: str


def parse_track(raw: dict) -> Track:
    props = raw.get("properties") or {}
    channels = props.get("audio_channels", "")
    return Track(
        id=int(raw["id"]),
        kind=str(raw.get("type", "")),
        title=str(props.get("track_name") or ""),
        language=str(props.get("language") or ""),
        language_ietf=str(props.get("language_ietf") or ""),
        codec=str(raw.get("codec") or props.get("codec_id") or ""),
        channels=str(channels) if channels != "" else "",
        default=bool(props.get("default_track", False)),
        forced_flag=bool(props.get("forced_track", False)),
        enabled=bool(props.get("enabled_track", True)),
        hearing_impaired=bool(props.get("hearing_impaired_track", False)),
    )


def annotate_duplicates(tracks: Sequence[Track]) -> list[Track]:
    """Number tracks that are identical in kind/language/role/title.

    Tracks are ordered by ID, so "duplicate 1" is always the lower ID. This
    lets a user pick one of several identical tracks once and have the same
    position chosen in every file with the same layout.
    """
    groups: dict[tuple, list[Track]] = defaultdict(list)
    for track in tracks:
        groups[(track.kind, track.selection_key())].append(track)
    annotated: list[Track] = []
    for group in groups.values():
        group.sort(key=lambda t: t.id)
        for index, track in enumerate(group):
            annotated.append(replace(track, dup_index=index, dup_count=len(group)))
    return sorted(annotated, key=lambda t: t.id)


def run_mkvmerge_json(mkvmerge: Path, media_file: Path) -> dict:
    completed = subprocess.run(
        [str(mkvmerge), "-J", str(media_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode not in {0, 1}:
        message = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(message or f"mkvmerge exited with code {completed.returncode}")
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"mkvmerge returned invalid JSON: {exc}") from exc


def identify_file(mkvmerge: Path, media_file: Path) -> ScanResult:
    try:
        metadata = run_mkvmerge_json(mkvmerge, media_file)
        tracks = annotate_duplicates(
            [parse_track(item) for item in metadata.get("tracks", [])]
        )
        return ScanResult(
            media_file,
            [track for track in tracks if track.kind == "audio"],
            [track for track in tracks if track.kind == "subtitles"],
        )
    except (OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
        return ScanResult(media_file, [], [], str(exc))


def scan_folder(mkvmerge: Path, source: Path, workers_override: int | None = None) -> list[ScanResult]:
    files = sorted(
        (p for p in source.iterdir() if p.is_file() and p.suffix.casefold() in SUPPORTED_SUFFIXES),
        key=lambda p: p.name.casefold(),
    )
    if not files:
        raise ValueError("No MKV files were found directly inside the selected folder.")

    print(f"\nScanning {len(files)} MKV file(s)...\n")
    results: list[ScanResult | None] = [None] * len(files)
    cpu_count = max(1, os.cpu_count() or 4)
    automatic_workers = min(MAX_SCAN_WORKERS, max(2, cpu_count * 2))
    workers = min(workers_override or automatic_workers, len(files), MAX_SCAN_WORKERS)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(identify_file, mkvmerge, p): i for i, p in enumerate(files)}
        done = 0
        for future in as_completed(futures):
            index = futures[future]
            results[index] = future.result()
            done += 1
            print(f"  Scanned {done}/{len(files)}: {files[index].name}")
    return [item for item in results if item is not None]


def track_details(track: Track) -> str:
    parts = [f"language: {track.language_label}"]
    if track.codec:
        parts.append(f"codec: {track.codec}")
    if track.channels:
        parts.append(f"channels: {track.channels}")
    if track.default:
        parts.append("currently default")
    if track.forced_flag:
        parts.append("forced flag ON")
    if track.hearing_impaired:
        parts.append("hearing-impaired flag ON")
    if not track.enabled:
        parts.append("disabled")
    if track.dup_count > 1:
        parts.append(f"identical duplicate {track.dup_index + 1} of {track.dup_count}")
    return f"ID {track.id} -> {track.display_name} [{'; '.join(parts)}]"


def print_tracks(results: Sequence[ScanResult], kind: str) -> None:
    attr = "audio_tracks" if kind == "audio" else "subtitle_tracks"
    print("\n" + ("AUDIO TRACKS" if kind == "audio" else "SUBTITLE TRACKS"))
    print("-" * 78)
    found = False
    for result in results:
        tracks: list[Track] = getattr(result, attr)
        if result.error:
            print(f"\n{result.path.name}\n  Scan error: {result.error}")
        elif tracks:
            found = True
            print(f"\n{result.path.name}")
            for track in tracks:
                print("  " + track_details(track))
    if not found:
        print("\n  No tracks of this type found.")


def selection_label(track: Track) -> str:
    name = track.display_name
    lang = track.language_label
    base = name if name.casefold() == lang.casefold() else f"{name} ({lang})"
    if track.dup_count > 1:
        base += f" - identical duplicate {track.dup_index + 1} of {track.dup_count}"
    return base


def unique_track_options(results: Sequence[ScanResult], kind: str) -> list[Track]:
    attr = "audio_tracks" if kind == "audio" else "subtitle_tracks"
    groups: dict[tuple, Track] = {}
    for result in results:
        if result.error:
            continue
        for track in getattr(result, attr):
            groups.setdefault((track.selection_key(), track.dup_index), track)
    return list(groups.values())


def print_selection_menu(results: Sequence[ScanResult], kind: str) -> list[Track]:
    options = unique_track_options(results, kind)
    label = "AUDIO" if kind == "audio" else "SUBTITLE"
    print("\n" + "=" * 78)
    print(f"SELECT DEFAULT {label} TRACK")
    print("=" * 78)
    if not options:
        print(f"No {kind} tracks are available.")
        return []
    print("\nEnter the menu number (not the MKV track ID):\n")
    for number, track in enumerate(options, 1):
        extras = []
        if track.codec:
            extras.append(track.codec)
        if track.forced_flag:
            extras.append("forced flag ON")
        if track.dup_count > 1:
            extras.append(f"ID {track.id} in the first file where it appears")
        suffix = f"  [{'; '.join(extras)}]" if extras else ""
        print(f"  {number:>2}. {selection_label(track)}{suffix}")
    if any(track.dup_count > 1 for track in options):
        print(
            "\n  Note: 'identical duplicate' tracks have the same name, language and\n"
            "  flags. Duplicate 1 = lower track ID, duplicate 2 = higher track ID.\n"
            "  Check them in MKVToolNix GUI or a player if you are unsure which is which."
        )
    if kind == "subtitle":
        print("\n   0. No subtitles (disable all subtitle default flags)")
    return options


def prompt_track_selection(results: Sequence[ScanResult], kind: str) -> Track | None:
    options = print_selection_menu(results, kind)
    if not options:
        if kind == "audio":
            raise ValueError("No audio tracks were found in the scanned MKV files.")
        print("No subtitle tracks found; subtitle selection will be skipped.")
        return None

    label = kind.upper()
    while True:
        entered = input(f"\nEnter the {label} selection number: ").strip()
        try:
            number = int(entered)
        except ValueError:
            print("Enter a valid number from the menu.")
            continue
        if kind == "subtitle" and number == 0:
            print("Selected subtitle: none")
            return None
        if 1 <= number <= len(options):
            selected = options[number - 1]
            print(f"\nSelected {kind}: {selection_label(selected)}")
            return selected
        print(f"Enter a number between {1 if kind == 'audio' else 0} and {len(options)}.")


def choose_unambiguous_candidate(
    candidates: Sequence[Track], selected: Track
) -> MatchResult:
    """Resolve duplicates safely; prefer the unique existing default track."""
    remaining = list(candidates)
    if not remaining:
        return MatchResult(None, "No candidates")
    if len(remaining) == 1:
        return MatchResult(remaining[0])

    if selected.role:
        same_role = [track for track in remaining if track.role == selected.role]
        if same_role:
            remaining = same_role
    else:
        ordinary = [track for track in remaining if not track.role]
        if ordinary:
            remaining = ordinary

    if len(remaining) == 1:
        return MatchResult(remaining[0])

    current_defaults = [track for track in remaining if track.default and track.enabled]
    if len(current_defaults) == 1:
        return MatchResult(
            current_defaults[0],
            f"Resolved {len(candidates)} matching tracks by using the unique existing default track (ID {current_defaults[0].id})",
        )
    if len(current_defaults) > 1:
        remaining = current_defaults

    enabled = [track for track in remaining if track.enabled]
    if len(enabled) == 1:
        return MatchResult(enabled[0], "Resolved duplicate tracks by enabled state")

    return MatchResult(
        None,
        "Multiple indistinguishable tracks and the layout differs from the selected one",
        tuple(remaining),
    )


def match_by_duplicate_position(selected: Track, tracks: Sequence[Track]) -> MatchResult | None:
    """If the user picked 'duplicate N of M', pick the same position here.

    Only used when this file has exactly M identical tracks as well, so the
    position means the same thing. Otherwise returns None (fall back).
    """
    if selected.dup_count <= 1:
        return None
    group = sorted(
        (t for t in tracks if t.selection_key() == selected.selection_key()),
        key=lambda t: t.id,
    )
    if len(group) != selected.dup_count:
        return None
    chosen = group[selected.dup_index]
    return MatchResult(
        chosen,
        f"Used identical duplicate {selected.dup_index + 1} of {selected.dup_count} (ID {chosen.id})",
    )


def match_track(selected: Track, available: Iterable[Track]) -> MatchResult:
    tracks = list(available)
    if not tracks:
        return MatchResult(None, f"Selected track '{selected.display_name}' is missing")

    # Highest priority: explicit duplicate position chosen by the user.
    positional = match_by_duplicate_position(selected, tracks)
    if positional is not None:
        return positional

    if selected.title_key:
        exact = [track for track in tracks if track.title_key == selected.title_key]
        if exact:
            resolved = choose_unambiguous_candidate(exact, selected)
            if resolved.track is not None:
                return resolved

    same_identity = [track for track in tracks if track.selection_key() == selected.selection_key()]
    if same_identity:
        resolved = choose_unambiguous_candidate(same_identity, selected)
        if resolved.track is not None:
            return resolved

    candidates = [
        track for track in tracks
        if not selected.language_key or track.language_key == selected.language_key
    ]
    if selected.role:
        role_matches = [track for track in candidates if track.role == selected.role]
        if role_matches:
            candidates = role_matches
    else:
        ordinary = [track for track in candidates if not track.role]
        if ordinary:
            candidates = ordinary

    selected_identity = title_identity(selected.title)
    selected_tokens = set(selected.title_key.split())
    if candidates and selected_identity:
        def score_title(track: Track) -> int:
            identity = title_identity(track.title)
            tokens = set(track.title_key.split())
            score = 0
            if identity == selected_identity:
                score += 90
            elif identity.startswith(selected_identity + " "):
                score += 80
            elif selected_identity in identity:
                score += 60
            if selected.role and track.role == selected.role:
                score += 100
            elif not selected.role and "commentary" in track.role:
                score -= 100
            meaningful = selected_tokens - {"2", "0", "1", "5", "opus", "aac", "flac", "subrip", "srt", "english", "korean", "japanese"}
            if meaningful & tokens:
                score += 20
            return score

        ranked = [(score_title(track), track) for track in candidates]
        best_score = max(score for score, _ in ranked)
        best = [track for score, track in ranked if score == best_score]
        if best_score > 0:
            resolved = choose_unambiguous_candidate(best, selected)
            if resolved.track is not None:
                return resolved
            if len(best) > 1:
                return resolved

    language_candidates = (
        [track for track in tracks if track.language_key == selected.language_key]
        if selected.language_key
        else []
    )
    if selected.role and language_candidates:
        same_role = [track for track in language_candidates if track.role == selected.role]
        if same_role:
            language_candidates = same_role
    elif language_candidates:
        ordinary = [track for track in language_candidates if not track.role]
        if ordinary:
            language_candidates = ordinary

    if language_candidates:
        if len(language_candidates) > 1:
            return choose_unambiguous_candidate(language_candidates, selected)
        return MatchResult(language_candidates[0])

    return MatchResult(
        None,
        f"Selected language/title '{selected.display_name}' was not found",
    )


def build_plan(
    results: Sequence[ScanResult],
    selected_audio: Track,
    selected_subtitle: Track | None,
) -> tuple[list[FilePlan], list[ReportItem]]:
    plan: list[FilePlan] = []
    skipped: list[ReportItem] = []
    for result in results:
        if result.error:
            skipped.append(ReportItem(result.path.name, f"Metadata scan failed: {result.error}"))
            continue

        audio_match = match_track(selected_audio, result.audio_tracks)
        subtitle_match = MatchResult(None)
        if selected_subtitle is not None:
            subtitle_match = match_track(selected_subtitle, result.subtitle_tracks)

        problems: list[str] = []
        for kind, match in (("audio", audio_match), ("subtitle", subtitle_match)):
            if kind == "subtitle" and selected_subtitle is None:
                continue
            if match.track is None:
                detail = match.reason or "No safe match"
                if match.candidates:
                    candidates = ", ".join(
                        f"ID {t.id}: {t.display_name}"
                        + (" [default]" if t.default else "")
                        for t in match.candidates
                    )
                    detail += f"; candidates: {candidates}"
                problems.append(f"{kind}: {detail}")
            elif match.reason:
                print(f"  {result.path.name}: {kind} -> {match.reason}")

        if problems:
            skipped.append(ReportItem(result.path.name, "; ".join(problems)))
        else:
            plan.append(FilePlan(result, audio_match.track, subtitle_match.track))
    return plan, skipped


def verify_output(
    mkvmerge: Path,
    output_path: Path,
    expected_audio: Track,
    expected_subtitle: Track | None,
) -> tuple[bool, str]:
    """Re-scan output and verify the exact selected tracks and default flags."""
    try:
        metadata = run_mkvmerge_json(mkvmerge, output_path)
        all_tracks = [parse_track(item) for item in metadata.get("tracks", [])]
    except (OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
        return False, f"Could not verify output metadata: {exc}"

    audio = [track for track in all_tracks if track.kind == "audio"]
    subs = [track for track in all_tracks if track.kind == "subtitles"]
    default_audio = [track for track in audio if track.default]
    default_subs = [track for track in subs if track.default]

    def identity_matches(actual: Track, expected: Track) -> bool:
        if expected.language_key and actual.language_key != expected.language_key:
            return False
        # A simple remux preserves track IDs, so the ID is the strongest
        # identity check (it also distinguishes identical duplicates).
        if actual.id != expected.id:
            return False
        if expected.title_key and actual.title_key != expected.title_key:
            return False
        if expected.role != actual.role:
            return False
        return True

    if len(default_audio) != 1:
        return False, f"Verification failed: expected exactly 1 default audio track, found {len(default_audio)}"
    actual_audio = default_audio[0]
    if not actual_audio.enabled:
        return False, "Verification failed: default audio track is disabled"
    if not identity_matches(actual_audio, expected_audio):
        return False, (
            "Verification failed: default audio does not match the selected track "
            f"(expected ID {expected_audio.id}, '{expected_audio.display_name}', "
            f"language {expected_audio.language_key}; got ID {actual_audio.id}, "
            f"'{actual_audio.display_name}', language {actual_audio.language_key})"
        )

    if expected_subtitle is None:
        if default_subs:
            return False, f"Verification failed: expected no default subtitle, found {len(default_subs)}"
    else:
        if len(default_subs) != 1:
            return False, f"Verification failed: expected exactly 1 default subtitle, found {len(default_subs)}"
        actual_sub = default_subs[0]
        if not actual_sub.enabled:
            return False, "Verification failed: default subtitle track is disabled"
        if not identity_matches(actual_sub, expected_subtitle):
            return False, (
                "Verification failed: default subtitle does not match the selected track "
                f"(expected ID {expected_subtitle.id}, '{expected_subtitle.display_name}', "
                f"language {expected_subtitle.language_key}; got ID {actual_sub.id}, "
                f"'{actual_sub.display_name}', language {actual_sub.language_key})"
            )

    return True, ""


def remux_file(
    mkvmerge: Path,
    item: FilePlan,
    output_folder: Path,
    retries: int = 2,
) -> tuple[bool, str]:
    """Remux safely, preserve source forced flags, verify, and retry failures."""
    output_path = output_folder / item.scan.path.name
    partial_path = output_path.with_name(f"{output_path.stem}.partial{output_path.suffix}")

    command = [str(mkvmerge), "--output", str(partial_path)]

    # Exactly one default audio track.
    for track in item.scan.audio_tracks:
        command.extend([
            "--default-track-flag",
            f"{track.id}:{1 if track.id == item.audio.id else 0}",
        ])
    command.extend(["--track-enabled-flag", f"{item.audio.id}:1"])

    # Exactly one default subtitle track, or none if the user selected 0.
    # Forced-display flags are deliberately NOT modified.
    for track in item.scan.subtitle_tracks:
        command.extend([
            "--default-track-flag",
            f"{track.id}:{1 if item.subtitle and track.id == item.subtitle.id else 0}",
        ])
        if item.subtitle is not None and track.id == item.subtitle.id:
            command.extend(["--track-enabled-flag", f"{track.id}:1"])

    command.append(str(item.scan.path))
    last_error = ""

    for attempt in range(retries + 1):
        partial_path.unlink(missing_ok=True)
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode not in {0, 1}:
                detail = " ".join((completed.stdout or "").split())
                last_error = detail[:1200] or f"mkvmerge exited with code {completed.returncode}"
            elif not partial_path.is_file():
                last_error = "mkvmerge returned success but did not create the temporary output"
            else:
                verified, reason = verify_output(
                    mkvmerge, partial_path, item.audio, item.subtitle
                )
                if verified:
                    try:
                        partial_path.replace(output_path)
                    except OSError as exc:
                        last_error = f"Verified remux could not be finalized: {exc}"
                    else:
                        if completed.returncode == 1:
                            detail = " ".join((completed.stdout or "").split())
                            return True, detail[:1200] or "mkvmerge completed with a warning"
                        if attempt:
                            return True, f"Succeeded on retry {attempt}/{retries}"
                        return True, ""
                else:
                    # A metadata/identity mismatch is deterministic; don't retry.
                    partial_path.unlink(missing_ok=True)
                    return False, reason
        except OSError as exc:
            last_error = f"Could not run mkvmerge: {exc}"

        partial_path.unlink(missing_ok=True)
        if attempt < retries:
            time.sleep(min(2 ** attempt, 4))

    return False, f"Failed after {retries + 1} attempt(s): {last_error}"


def process_files_parallel(
    mkvmerge: Path,
    plan: Sequence[FilePlan],
    output: Path,
    workers_override: int | None = None,
    retries: int = 2,
) -> tuple[int, list[ReportItem], list[ReportItem]]:
    if not plan:
        return 0, [], []
    cpu_count = max(1, os.cpu_count() or 4)
    default_workers = min(MAX_REMUX_WORKERS, max(2, cpu_count // 2))
    workers = min(workers_override or default_workers, len(plan), MAX_REMUX_WORKERS)
    print(f"\nRemuxing and verifying {len(plan)} file(s) with {workers} worker(s)...")
    success = 0
    failures: list[ReportItem] = []
    warnings: list[ReportItem] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(remux_file, mkvmerge, item, output, retries): item
            for item in plan
        }
        for index, future in enumerate(as_completed(future_map), 1):
            item = future_map[future]
            try:
                ok, detail = future.result()
            except Exception as exc:  # keep a single bad file from stopping the batch
                ok, detail = False, f"Unexpected error: {exc}"
            if ok:
                success += 1
                if detail:
                    warnings.append(ReportItem(item.scan.path.name, detail))
                print(f"  [{index}/{len(plan)}] VERIFIED  {item.scan.path.name}")
            else:
                failures.append(ReportItem(item.scan.path.name, detail))
                print(f"  [{index}/{len(plan)}] FAILED    {item.scan.path.name}")
    return success, failures, warnings


def copy_skipped_files(
    skipped: Sequence[ReportItem],
    results: Sequence[ScanResult],
    output: Path,
    workers_override: int | None = None,
) -> tuple[int, list[ReportItem]]:
    if not skipped:
        return 0, []
    by_name = {result.path.name: result.path for result in results}
    copied = 0
    failures: list[ReportItem] = []
    cpu_count = max(1, os.cpu_count() or 4)
    automatic_workers = min(MAX_COPY_WORKERS, max(2, cpu_count // 2))
    workers = min(workers_override or automatic_workers, len(skipped), MAX_COPY_WORKERS)
    print(f"\nCopying {len(skipped)} unmatched file(s) unchanged with {workers} worker(s)...")

    def copy_one(item: ReportItem) -> tuple[bool, str]:
        source = by_name.get(item.file_name)
        if source is None:
            return False, "Source file not found for copying"
        try:
            shutil.copy2(source, output / source.name)
            return True, ""
        except OSError as exc:
            return False, str(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(copy_one, item): item for item in skipped}
        for index, future in enumerate(as_completed(futures), 1):
            item = futures[future]
            try:
                ok, detail = future.result()
            except Exception as exc:
                ok, detail = False, f"Unexpected copy error: {exc}"
            if ok:
                copied += 1
                print(f"  [{index}/{len(skipped)}] COPIED UNCHANGED  {item.file_name}")
            else:
                failures.append(ReportItem(item.file_name, detail))
                print(f"  [{index}/{len(skipped)}] COPY FAILED      {item.file_name}")
    return copied, failures


def next_output_folder(source: Path) -> Path:
    base_name = source.name or source.drive.rstrip("\\/") or "MKV_Output"
    candidate = source.parent / f"{base_name}_Modified"
    if not candidate.exists():
        return candidate
    number = 2
    while True:
        candidate = source.parent / f"{base_name}_Modified_{number}"
        if not candidate.exists():
            return candidate
        number += 1


def choose_output_folder(source: Path) -> Path:
    candidate = source.parent / f"{source.name or 'MKV_Output'}_Modified"
    if not candidate.exists():
        return candidate
    print(f"\nOutput folder already exists: {candidate}")
    while True:
        answer = input("Create a new numbered output folder? [Y/N]: ").strip().casefold()
        if answer in {"y", "yes"}:
            return next_output_folder(source)
        if answer in {"n", "no"}:
            raise ValueError("Cancelled because the output folder already exists.")
        print("Please enter Y or N.")


def choose_source_folder(provided: str | None, no_gui: bool) -> Path:
    if provided:
        source = Path(provided).expanduser()
        if not source.is_dir():
            raise ValueError(f"Source folder does not exist: {source}")
        return source.resolve()

    if not no_gui:
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askdirectory(title="Select the folder containing MKV files")
            root.destroy()
            if selected:
                return Path(selected).resolve()
        except Exception as exc:
            print(f"Folder picker unavailable ({exc}); use the typed path instead.")

    while True:
        entered = input("Enter the folder containing the MKV files: ").strip().strip('"')
        source = Path(entered).expanduser()
        if source.is_dir():
            return source.resolve()
        print("That folder does not exist. Try again.")


def validate_mkvmerge(candidate: Path) -> bool:
    if not candidate.is_file():
        return False
    try:
        result = subprocess.run(
            [str(candidate), "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode == 0 and "mkvmerge" in result.stdout.casefold()
    except OSError:
        return False


def locate_mkvmerge(provided: str | None) -> Path:
    if provided:
        candidate = Path(provided).expanduser()
        if validate_mkvmerge(candidate):
            return candidate
        raise ValueError(f"The supplied mkvmerge executable is not usable: {candidate}")

    candidates: list[Path] = []
    on_path = shutil.which("mkvmerge.exe") or shutil.which("mkvmerge")
    if on_path:
        candidates.append(Path(on_path))
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(variable)
        if root:
            candidates.append(Path(root) / "MKVToolNix" / "mkvmerge.exe")
    for candidate in candidates:
        if validate_mkvmerge(candidate):
            return candidate

    print("MKVToolNix was not found automatically.")
    while True:
        entered = input("Paste the full path to mkvmerge.exe (or press Enter to quit): ").strip().strip('"')
        if not entered:
            raise ValueError("mkvmerge.exe is required.")
        candidate = Path(entered).expanduser()
        if validate_mkvmerge(candidate):
            return candidate
        print("That path is not a valid mkvmerge.exe. Try again.")


def ask_confirmation(
    plan: Sequence[FilePlan],
    skipped: Sequence[ReportItem],
    source: Path,
    output: Path,
    selected_audio: Track,
    selected_subtitle: Track | None,
) -> bool:
    print("\n" + "=" * 78)
    print("READY TO PROCESS")
    print("=" * 78)
    print(f"Audio default:       {selection_label(selected_audio)}")
    print(f"Subtitle default:    {selection_label(selected_subtitle) if selected_subtitle else '(none)'}")
    print("Forced subtitle flags: PRESERVED from source files")
    print(f"Source:              {source}")
    print(f"Output:              {output}")
    print(f"Files to remux:      {len(plan)}")
    print(f"Files to copy as-is: {len(skipped)}")
    if skipped:
        print("\nFiles that will be copied unchanged:")
        for item in skipped:
            print(f"  - {item.file_name}: {item.reason}")

    if not plan:
        print(
            "\nWARNING: not a single file could be matched safely, so NOTHING would be\n"
            "changed (every file would just be copied as-is). Re-run and pick different\n"
            "tracks, or check the skip reasons above."
        )
        return False

    while True:
        answer = input("\nContinue? [Y/N]: ").strip().casefold()
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        print("Please enter Y or N.")


def print_final_report(
    total: int,
    modified: int,
    copied: int,
    skipped: Sequence[ReportItem],
    failures: Sequence[ReportItem],
    warnings: Sequence[ReportItem],
    output: Path,
    selected_audio: Track,
    selected_subtitle: Track | None,
) -> None:
    print("\n" + "=" * 78)
    print("PROCESS COMPLETE")
    print("=" * 78)
    print(f"Total source files:       {total}")
    print(f"Remuxed and verified:     {modified}")
    print(f"Copied unchanged:         {copied}")
    print(f"Failed:                   {len(failures)}")
    print(f"\nRequested audio default:  {selection_label(selected_audio)}")
    print(f"Requested subtitle:       {selection_label(selected_subtitle) if selected_subtitle else '(none)'}")
    print(f"Output folder:            {output}")
    if skipped:
        print("\nUNMODIFIED FILES (copied unchanged):")
        for item in skipped:
            print(f"- {item.file_name}: {item.reason}")
    if failures:
        print("\nFAILURES:")
        for item in failures:
            print(f"- {item.file_name}: {item.reason}")
    if warnings:
        print("\nMKVTOOLNIX WARNINGS:")
        for item in warnings:
            print(f"- {item.file_name}: {item.reason}")
    print("\nImportant: 'default' is a Matroska flag. A media player can still select a different active track according to its own language preferences.")


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--folder", help="Source folder containing MKV files")
    parser.add_argument("--mkvmerge", help="Full path to mkvmerge.exe")
    parser.add_argument("--no-gui", action="store_true", help="Do not open the folder picker")
    parser.add_argument("--scan-workers", type=int, default=0, help="Metadata scan workers (0 = automatic; max 16).")
    parser.add_argument("--remux-workers", type=int, default=0, help="Parallel remux workers (0 = automatic; max 6). For HDDs, start with 2-3.")
    parser.add_argument("--copy-workers", type=int, default=0, help="Parallel copy workers (0 = automatic; max 6).")
    parser.add_argument("--retries", type=int, default=2, help="Retry failed remuxes (default 2; max 5).")
    return parser.parse_args()


def main() -> int:
    args = parse_arguments()
    print(f"{APP_NAME}\n{'=' * len(APP_NAME)}")
    print("Original files are never modified. Output files are remuxed into a new sibling folder.")
    print("No audio/video re-encoding is performed. Every remuxed output is re-scanned for exact-track verification.")
    print("Forced subtitle flags are preserved. Failed remuxes are retried up to the configured limit.")

    try:
        mkvmerge = locate_mkvmerge(args.mkvmerge)
        source = choose_source_folder(args.folder, args.no_gui)
        print(f"\nSelected source folder:\n{source}")

        for option_name in ("scan_workers", "remux_workers", "copy_workers"):
            value = getattr(args, option_name)
            if value < 0:
                raise ValueError(f"--{option_name.replace('_', '-')} cannot be negative")
        if not 0 <= args.retries <= 5:
            raise ValueError("--retries must be between 0 and 5")
        scan_workers = min(args.scan_workers, MAX_SCAN_WORKERS) if args.scan_workers else None
        remux_workers = min(args.remux_workers, MAX_REMUX_WORKERS) if args.remux_workers else None
        copy_workers = min(args.copy_workers, MAX_COPY_WORKERS) if args.copy_workers else None
        results = scan_folder(mkvmerge, source, scan_workers)
        print("\n" + "=" * 78 + "\nSCAN COMPLETE\n" + "=" * 78)
        print(f"MKV files found: {len(results)}")
        print_tracks(results, "audio")
        print_tracks(results, "subtitle")

        selected_audio = prompt_track_selection(results, "audio")
        selected_subtitle = prompt_track_selection(results, "subtitle")

        print("\nMatching selected tracks against each file...")
        plan, skipped = build_plan(results, selected_audio, selected_subtitle)
        output = choose_output_folder(source)
        if not ask_confirmation(
            plan, skipped, source, output, selected_audio,
            selected_subtitle,
        ):
            print("Cancelled. No source files were changed and no output was written.")
            return 0

        output.mkdir(parents=False, exist_ok=False)
        modified, remux_failures, warnings = process_files_parallel(
            mkvmerge, plan, output, remux_workers, args.retries
        )
        copied, copy_failures = copy_skipped_files(skipped, results, output, copy_workers)
        failures = remux_failures + copy_failures

        print_final_report(
            len(results), modified, copied, skipped, failures, warnings,
            output, selected_audio, selected_subtitle,
        )
        print(f"\nOutput file count: {modified} verified + {copied} unchanged = {modified + copied}")
        return 0 if not failures else 2

    except (ValueError, OSError) as exc:
        print(f"\nStopped safely: {exc}")
        return 1
    except KeyboardInterrupt:
        print("\nCancelled. Original MKV files were not modified.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())