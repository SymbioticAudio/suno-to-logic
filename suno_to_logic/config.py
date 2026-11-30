"""Runtime configuration for suno-to-logic."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from .models import SectionLabels, SeparatorBackend


class SunoPrepConfig(BaseModel):
    source_dir: Path = Field(default_factory=lambda: Path.cwd())
    output_dir: Path = Field(default=Path("processed"))
    dry_run: bool = False
    verbose: bool = False
    skip_existing: bool = False
    force: bool = False
    separate_missing: bool = False

    # Audio
    target_sr: int = 48000
    target_channels: int = 2

    # MIDI
    quantize_grid: str = "1/16"
    min_note_ms: float = 40.0

    # Separation
    separator: SeparatorBackend = SeparatorBackend.DEMUCS
    demucs_model: str = "htdemucs"

    # Advanced optional features (none run by default)
    choose_stems: bool = False
    choose_grid_anchor: bool = False
    detect_sections: bool = False
    section_labels: SectionLabels = SectionLabels.LETTERS
    repair_midi: bool = False
    requantize_midi: bool = False
    requantize_mode: str = "light"  # strict|light|swing|triplet
    reseparate: bool = False
    apply_features: bool = False  # global --apply for advanced features
    bpm_override: Optional[float] = None  # manual BPM, bypasses detection
    snap_bpm: bool = False  # round detected BPM to nearest integer
    align_downbeat: bool = True  # backward-compat: when True, apply alignment per align_mode
    # "silence" (default): trim leading silence only — preserves intro audio. The
    #   Logic export places the region so the first downbeat lands on a bar line,
    #   with the intro in the bars before it.
    # "downbeat": trim to the first detected downbeat — the downbeat lands on bar 1.
    #   Discards intro audio that came before the drums (often 5-15s of pad/vocals).
    # "none": no trim, no shift.
    align_mode: str = "silence"
    beat_offset: int = 0  # nudge alignment by N beats (e.g. -1, +1) when downbeat detection lands on the wrong phase
    detect_downbeat: bool = True  # vote across bar phases using onset energy to find true beat 1

    # Logic Pro export (off by default)
    export_logic: bool = False
    export_format: str = "logicx"  # logicx|aaf
    lossless: bool = False  # pack .logicx audio as ALAC .caf
    # Follow the song's detected beats with a Logic tempo map (off: one constant BPM).
    # --bpm / --snap-bpm imply a constant tempo.
    tempo_map: bool = True

    @property
    def resolved_output_dir(self) -> Path:
        if self.output_dir.is_absolute():
            return self.output_dir
        return self.source_dir / self.output_dir

    @property
    def stems_dir(self) -> Path:
        return self.resolved_output_dir / "stems"

    @property
    def midi_dir(self) -> Path:
        return self.resolved_output_dir / "midi"

    @property
    def reports_dir(self) -> Path:
        return self.resolved_output_dir / "reports"

    @property
    def generated_stems_dir(self) -> Path:
        return self.resolved_output_dir / "stems_generated"

    @property
    def quantize_fraction(self) -> Fraction:
        return Fraction(self.quantize_grid)

    def ensure_output_dirs(self) -> None:
        if self.dry_run:
            return
        for d in [self.stems_dir, self.midi_dir, self.reports_dir]:
            d.mkdir(parents=True, exist_ok=True)
