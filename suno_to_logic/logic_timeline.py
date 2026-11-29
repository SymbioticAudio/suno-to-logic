"""Pure timeline/placement helpers for Logic Pro export."""

import math
import re
from dataclasses import dataclass
from pathlib import Path

from .models import ProcessedFile, Section, StemType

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


def section_markers(
    sections: list[Section], offset_seconds: float, placement: Placement, bpm: float
) -> list[tuple[int, str]]:
    """Bar-snapped (round-half-up) markers; first wins on duplicate ticks."""
    seen: dict[int, str] = {}
    for s in sections:
        t = s.start_time - offset_seconds
        tick = placement.region_tick + seconds_to_ticks(t, bpm)
        tick = max(0, math.floor(tick / BAR_TICKS + 0.5) * BAR_TICKS)
        seen.setdefault(tick, s.label.title())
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


def audio_track_name(stem_type: StemType) -> str:
    if stem_type == StemType.FULL_MIX:
        return "Reference Mix"
    if stem_type == StemType.FX:
        return "FX"
    return stem_type.value.replace("_", " ").title()


def midi_track_name(stem_type: StemType) -> str:
    if stem_type == StemType.OTHER:
        return "MIDI (Song)"
    return "MIDI " + audio_track_name(stem_type)


def output_bundle_name(song_title: str, suffix: str) -> str:
    name = re.sub(r"[/:\\\x00-\x1f\x7f]", "-", song_title)
    name = name.lstrip(". ")
    return f"{name or 'Suno Import'}{suffix}"
