"""Pure timeline/placement helpers for Logic Pro export."""

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .models import ProcessedFile, Section, StemType

if TYPE_CHECKING:
    from .tempo_map import TempoMap

PPQ = 960
BAR_TICKS = 4 * PPQ


def seconds_to_ticks(seconds: float, bpm: float) -> int:
    return round(seconds * bpm / 60 * PPQ)


@dataclass(frozen=True)
class Placement:
    downbeat_offset_s: float
    intro_bars: int
    region_tick: int
    downbeat_bar: int


def compute_placement(downbeat_time: float, offset_seconds: float, bpm: float) -> Placement:
    d = max(0.0, downbeat_time - offset_seconds)
    d_ticks = seconds_to_ticks(d, bpm)
    intro_bars = math.ceil(d_ticks / BAR_TICKS)
    return Placement(
        downbeat_offset_s=d,
        intro_bars=intro_bars,
        region_tick=intro_bars * BAR_TICKS - d_ticks,
        downbeat_bar=intro_bars + 1,
    )


def _marker_name(label: str) -> str:
    return label if label.isupper() else label.title()


def section_markers(
    sections: list[Section], offset_seconds: float, placement: Placement, tempo: "TempoMap | float"
) -> list[tuple[int, str]]:
    """Bar-snapped (round-half-up) markers; first wins on duplicate ticks.

    Names are title-cased ("verse" -> "Verse"); similarity letters ("A", "AB") are kept.

    `tempo` is the session's TempoMap (a bare BPM means a constant tempo)."""
    from .tempo_map import as_tempo_map

    tempo_map = as_tempo_map(tempo)
    region_s = tempo_map.ticks_to_seconds(placement.region_tick)
    seen: dict[int, str] = {}
    for s in sections:
        tick = tempo_map.seconds_to_ticks(region_s + s.start_time - offset_seconds)
        # A section that starts at (or before) the start of the trimmed audio opens the
        # song: it takes the bar it starts in, never the next one.
        snap = 0.0 if s.start_time <= offset_seconds else 0.5
        tick = max(0, math.floor(tick / BAR_TICKS + snap) * BAR_TICKS)
        seen.setdefault(tick, _marker_name(s.label))
    return sorted(seen.items())


def select_midi_variant(cleaned: Path, produced: set[Path]) -> Path:
    """The most-processed variant of `cleaned` that this run produced.

    `produced` is this run's repair/requantize output files; variants that merely
    exist on disk (left by an earlier run) are ignored.
    Precedence: repaired > requantized > cleaned.
    """
    for suffix in (".repaired.mid", ".requantized.mid"):
        candidate = cleaned.with_name(cleaned.stem + suffix)
        if candidate in produced:
            return candidate
    return cleaned


AUDIO_ORDER: list[StemType] = [
    StemType.VOCALS, StemType.BACKING_VOCALS, StemType.DRUMS, StemType.PERCUSSION,
    StemType.BASS, StemType.GUITAR, StemType.PIANO, StemType.KEYBOARD, StemType.ORGAN,
    StemType.SYNTH, StemType.PAD, StemType.LEAD, StemType.STRINGS, StemType.BRASS,
    StemType.WOODWINDS, StemType.OTHER, StemType.FX, StemType.SAMPLE, StemType.FULL_MIX,
]


def order_stems(files: list[ProcessedFile]) -> list[ProcessedFile]:
    rank = {t: i for i, t in enumerate(AUDIO_ORDER)}
    return sorted(files, key=lambda f: rank[f.stem_type])


# Types whose MIDI part and audio stem needn't be the same part ("MIDI (Song)" vs a
# "Choir" stem), or that never carry MIDI; they are never put side by side as a pair.
_UNPAIRED_TYPES = {StemType.OTHER, StemType.FX, StemType.SAMPLE, StemType.FULL_MIX}


def logic_track_layout(
    audio_files: list[ProcessedFile], midi_files: list[ProcessedFile]
) -> tuple[list[ProcessedFile], list[ProcessedFile]]:
    """(MIDI order, audio order) for the .logicx writer.

    The writer can only produce rows as: one instrument track, one audio track, then
    the remaining instrument tracks, then the remaining audio tracks. So rows 1-2 hold
    the first canonical type that has both a MIDI part and an audio stem (falling back
    to the first of each), and the rest follow in canonical order (Reference Mix last).
    """
    midi, audio = order_stems(midi_files), order_stems(audio_files)
    audio_types = {f.stem_type for f in audio}
    pair = next(
        (f.stem_type for f in midi
         if f.stem_type in audio_types and f.stem_type not in _UNPAIRED_TYPES),
        None,
    )
    if pair is not None:
        midi = _move_first_of_type_to_front(midi, pair)
        audio = _move_first_of_type_to_front(audio, pair)
    return midi, audio


def _move_first_of_type_to_front(files: list[ProcessedFile], t: StemType) -> list[ProcessedFile]:
    i = next(i for i, f in enumerate(files) if f.stem_type == t)
    return [files[i], *files[:i], *files[i + 1:]]


_NUMBERED_RE = re.compile(r"^\d+\s+(.+)$")
_PAREN_RE = re.compile(r"\(([^()]+)\)")


def _source_label(source_name: str, *, bare_ok: bool) -> str:
    """The part name in an original file stem: "3 Choir" -> "Choir",
    "Song (Whistle)" -> "Whistle". A bare name is used only if `bare_ok`."""
    name = source_name.strip()
    numbered = _NUMBERED_RE.match(name)
    if numbered:
        name = numbered.group(1).strip()
    parens = _PAREN_RE.findall(name)
    if parens:
        return parens[-1].strip()
    return name if (numbered or bare_ok) else ""


def audio_track_name(stem_type: StemType, source_name: str = "") -> str:
    if stem_type == StemType.FULL_MIX:
        return "Reference Mix"
    if stem_type == StemType.FX:
        return "FX"
    if stem_type == StemType.OTHER:
        return _source_label(source_name, bare_ok=True) or "Other"
    return stem_type.value.replace("_", " ").title()


def midi_track_name(stem_type: StemType, source_name: str = "") -> str:
    if stem_type == StemType.OTHER:
        # A bare, song-titled MIDI file (no number, no "(Part)") is the whole song.
        label = _source_label(source_name, bare_ok=False)
        return f"MIDI {label}" if label else "MIDI (Song)"
    return "MIDI " + audio_track_name(stem_type)


def dedupe_track_names(names: list[str]) -> list[str]:
    """Make names unique by appending " 2", " 3", ... to repeats."""
    used: set[str] = set(names)
    seen: set[str] = set()
    out = []
    for name in names:
        if name in seen:
            n = 2
            while f"{name} {n}" in used:
                n += 1
            name = f"{name} {n}"
            used.add(name)
        seen.add(name)
        out.append(name)
    return out


def output_bundle_name(song_title: str, suffix: str) -> str:
    name = re.sub(r"[/:\\\x00-\x1f\x7f]", "-", song_title)
    name = name.lstrip(". ")
    return f"{name or 'Suno Import'}{suffix}"
