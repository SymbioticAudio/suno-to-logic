"""Section detection on a synthetic multi-stem song (bar-synchronous, stem-entry cues)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from suno_to_logic.config import SunoPrepConfig
from suno_to_logic.features.detect_sections import (
    SectionAudio,
    SectionSpan,
    StemCue,
    bar_grid,
    choose_boundaries,
    detect_sections,
    find_stem_cues,
    label_sections,
    run_detect_sections,
)
from suno_to_logic.logic_timeline import compute_placement, section_markers
from suno_to_logic.models import (
    DiscoveredFile,
    FeatureInvocation,
    FileRole,
    ProcessingManifest,
    ProjectInventory,
    SectionLabels,
    StemType,
)
from suno_to_logic.tempo_map import TempoMap, build_tempo_map

SR = 22050
BPM = 120.0
BEAT = 60.0 / BPM
BAR = 4 * BEAT
N_BARS = 32


def _t(sr: int, seconds: float) -> np.ndarray:
    return np.arange(int(round(seconds * sr))) / sr


def _bars(y: np.ndarray, start_s: float, first: int, last: int) -> np.ndarray:
    """Zero `y` outside song bars first..last (1-indexed, bar 1 at start_s)."""
    out = np.zeros_like(y)
    a = int(round((start_s + (first - 1) * BAR) * SR))
    b = int(round((start_s + last * BAR) * SR))
    out[a:b] = y[a:b]
    return out


def _synthetic_stems(downbeat: float = 0.0) -> dict[str, np.ndarray]:
    """Pad from bar 1, drums from bar 5, vocals bars 13-28, a chorus (new chords and a
    bright synth) from bar 21. Bar 1 starts at `downbeat`; audio before it is a pickup."""
    dur = downbeat + N_BARS * BAR
    t = _t(SR, dur)
    rng = np.random.default_rng(0)

    # Pad: A minor triad, F major from bar 21 (the chorus); present from time 0.
    verse = sum(np.sin(2 * np.pi * f * t) for f in (220.0, 261.63, 329.63))
    chorus = sum(np.sin(2 * np.pi * f * t) for f in (174.61, 220.0, 349.23, 523.25))
    chorus_start = int(round((downbeat + 20 * BAR) * SR))
    pad = verse.copy()
    pad[chorus_start:] = chorus[chorus_start:]
    pad *= 0.08

    # Drums: kick on every beat, noise hat on every off-beat.
    drums = np.zeros_like(t)
    kick = np.sin(2 * np.pi * 60.0 * _t(SR, 0.15)) * np.exp(-_t(SR, 0.15) * 30)
    env = np.exp(-_t(SR, 0.05) * 80)
    hat = rng.standard_normal(len(env)) * env * 0.3
    beat_t = downbeat
    while beat_t < dur - 0.2:
        k = int(round(beat_t * SR))
        drums[k:k + len(kick)] += kick[: len(drums[k:k + len(kick)])]
        h = int(round((beat_t + BEAT / 2) * SR))
        drums[h:h + len(hat)] += hat[: len(drums[h:h + len(hat)])]
        beat_t += BEAT
    drums = _bars(drums * 0.5, downbeat, 5, N_BARS)

    # Vocals: a vibrato line that moves every beat.
    notes = np.array([440.0, 493.88, 523.25, 587.33])
    step = (np.floor((t - downbeat) / BEAT).astype(int)) % 4
    f = notes[step] * (1 + 0.01 * np.sin(2 * np.pi * 5 * t))
    vocals = _bars(0.3 * np.sin(2 * np.pi * np.cumsum(f) / SR), downbeat, 13, 28)

    # Synth: a bright saw from the chorus on.
    saw = 2 * ((t * 880.0) % 1.0) - 1
    synth = _bars(0.1 * saw, downbeat, 21, N_BARS)
    return {"pad": pad, "drums": drums, "vocals": vocals, "synth": synth}


def _beats(downbeat: float = 0.0) -> list[float]:
    return [downbeat + i * BEAT for i in range(N_BARS * 4)]


def _write(tmp: Path, stems: dict[str, np.ndarray]) -> SectionAudio:
    pairs = []
    for name, y in stems.items():
        p = tmp / f"{name}.wav"
        sf.write(p, y.astype(np.float32), SR)
        pairs.append((name, p))
    return SectionAudio(full_mix=None, stems=pairs)


def _timing(downbeat: float = 0.0, offset: float = 0.0):
    return build_tempo_map(_beats(downbeat), downbeat, offset, bpm=BPM)


def _config(tmp_path: Path) -> SunoPrepConfig:
    cfg = SunoPrepConfig(source_dir=tmp_path, output_dir=tmp_path / "out")
    cfg.ensure_output_dirs()
    return cfg


# --- bar grid ---

def test_bar_grid_is_the_logic_grid_in_source_time():
    downbeat, offset = 1.0, 0.0
    tempo_map, placement = _timing(downbeat, offset)
    grid = bar_grid(tempo_map, placement, offset, duration=downbeat + N_BARS * BAR)
    # Bar 1 of the song (the downbeat) is Logic bar intro_bars + 1.
    i = grid.index_of_bar(placement.downbeat_bar)
    assert grid.times[i] == pytest.approx(downbeat, abs=1e-3)
    assert grid.first_bar == 1 and grid.times[0] < 0.0 < grid.times[1]
    assert np.allclose(np.diff(grid.times), BAR, atol=1e-3)
    assert grid.times[-1] >= downbeat + N_BARS * BAR - 1e-6


# --- stem-entry cues ---

def test_stem_cue_finder_reports_entries_and_exits_on_bar_lines():
    tempo_map, placement = _timing()
    grid = bar_grid(tempo_map, placement, 0.0, duration=N_BARS * BAR)
    vocals = _synthetic_stems()["vocals"]
    cues = find_stem_cues(vocals, SR, grid, "vocals")
    assert [(grid.bar_number(c.bar), c.kind, c.strong) for c in cues] == [
        (13, "entry", True), (29, "exit", False),
    ]


def test_stem_cue_finder_snaps_a_pickup_to_the_nearest_bar_and_ignores_short_gaps():
    tempo_map, placement = _timing()
    grid = bar_grid(tempo_map, placement, 0.0, duration=N_BARS * BAR)
    t = _t(SR, N_BARS * BAR)
    y = 0.3 * np.sin(2 * np.pi * 300 * t)
    y[: int((12 * BAR - BEAT) * SR)] = 0.0  # enters one beat before bar 13
    y[int(20 * BAR * SR): int(21 * BAR * SR)] = 0.0  # a one-bar gap: not silent long enough
    cues = find_stem_cues(y, SR, grid, "synth")
    assert [(grid.bar_number(c.bar), c.kind, c.strong) for c in cues] == [(13, "entry", False)]


def test_stem_cue_finder_places_an_entry_at_the_part_not_a_breath_before_it():
    tempo_map, placement = _timing()
    grid = bar_grid(tempo_map, placement, 0.0, duration=N_BARS * BAR)
    t = _t(SR, N_BARS * BAR)
    y = 0.5 * np.sin(2 * np.pi * 300 * t)
    y[: int(12 * BAR * SR)] = 0.0  # the line starts at bar 13 (24 s) ...
    breath = slice(int((12 * BAR - 1.2) * SR), int((12 * BAR - 1.0) * SR))
    y[breath] = 0.01 * np.random.default_rng(2).standard_normal(breath.stop - breath.start)
    # ... after a -34 dB breath 1.2 s earlier (nearer bar 12's line than bar 13's).
    assert [(grid.bar_number(c.bar), c.kind) for c in find_stem_cues(y, SR, grid, "vocals")] == [
        (13, "entry")
    ]


def test_stem_cue_finder_ignores_bleed_below_the_threshold():
    tempo_map, placement = _timing()
    grid = bar_grid(tempo_map, placement, 0.0, duration=N_BARS * BAR)
    t = _t(SR, N_BARS * BAR)
    y = 1e-3 * np.sin(2 * np.pi * 300 * t)  # -50 dB bleed ...
    y[int(8 * BAR * SR):] *= 1000  # ... then the drums come in at bar 9
    assert [(grid.bar_number(c.bar), c.kind) for c in find_stem_cues(y, SR, grid, "drums")] == [
        (9, "entry")
    ]


# --- combining novelty and cues ---

def test_cues_move_novelty_peaks_and_strong_entries_add_boundaries():
    nov = np.zeros(40)
    nov[[11, 22]] = 1.0  # peaks at 11 (a cue 1 bar later) and 22 (no cue)
    cues = [
        StemCue(12, "entry", "vocals", True),
        StemCue(30, "entry", "drums", True),  # strong, far from other boundaries: added
        StemCue(25, "entry", "drums", True),  # strong but 3 bars from 22: dropped
        StemCue(5, "entry", "bass", False), StemCue(5, "entry", "guitar", False),
        StemCue(5, "entry", "strings", False),  # three stems at once: strong
        StemCue(17, "entry", "synth", False),  # weak, no peak near: ignored
    ]
    bounds = choose_boundaries(nov, cues, first=0, n_bars=40)
    assert [(b.bar, b.source) for b in bounds] == [
        (5, "stem_entry:bass+stem_entry:guitar+stem_entry:strings"),
        (12, "novelty+stem_entry:vocals"),
        (22, "novelty"),
        (30, "stem_entry:drums"),
    ]


def test_no_section_shorter_than_four_bars_at_either_end():
    nov = np.zeros(20)
    nov[[2, 18]] = 1.0
    cues = [StemCue(1, "entry", "vocals", True), StemCue(17, "entry", "drums", True)]
    assert choose_boundaries(nov, cues, first=0, n_bars=20) == []


# --- whole-song detection ---

def _starts(result) -> list[int]:
    return [s.start_bar for s in result.sections]


@pytest.mark.parametrize("downbeat", [0.0, 1.0])
def test_mixdown_boundaries_land_on_the_section_bar_lines(tmp_path, downbeat):
    audio = _write(tmp_path, _synthetic_stems(downbeat))
    tempo_map, placement = _timing(downbeat)
    result = detect_sections(audio, tempo_map, placement, 0.0)
    first = placement.downbeat_bar - 1  # Logic bar of song bar 1 is first + 1
    starts = _starts(result)
    assert starts[0] == 1
    # Nothing between the start and song bar 5: the pickup bars are intro.
    assert [b - first for b in starts[1:]][:3] == [5, 13, 21]
    assert set(b - first for b in starts[1:]) <= {5, 13, 21, 29}
    # Every boundary is exactly a bar line in source time.
    for s in result.sections[1:]:
        song_bar = s.start_bar - first
        assert s.start_time == pytest.approx(downbeat + (song_bar - 1) * BAR, abs=1e-3)
    assert result.sections[0].start_time == 0.0
    by_bar = {s.start_bar - first: s for s in result.sections}
    assert "stem_entry:drums" in by_bar[5].source
    assert "stem_entry:vocals" in by_bar[13].source
    assert "novelty" in by_bar[21].source
    # Sections are contiguous and the bars are inclusive.
    for a, b in zip(result.sections, result.sections[1:]):
        assert a.end_time == b.start_time and a.end_bar == b.start_bar - 1


def test_markers_land_on_the_detected_bars(tmp_path):
    downbeat, offset = 1.0, 0.5
    audio = _write(tmp_path, _synthetic_stems(downbeat))
    tempo_map, placement = _timing(downbeat, offset)
    result = detect_sections(audio, tempo_map, placement, offset)
    markers = section_markers(result.sections, offset, placement, tempo_map)
    bars = [tick // 3840 + 1 for tick, _ in markers]
    assert bars == [s.start_bar for s in result.sections]


def test_full_mix_path_still_works(tmp_path):
    stems = _synthetic_stems()
    mix = sum(stems.values())
    p = tmp_path / "mix.wav"
    sf.write(p, (mix / np.max(np.abs(mix))).astype(np.float32), SR)
    tempo_map, placement = _timing()
    result = detect_sections(SectionAudio(full_mix=p, stems=[]), tempo_map, placement, 0.0)
    starts = _starts(result)
    assert starts[0] == 1 and 21 in starts
    assert all(s.source == "novelty" for s in result.sections[1:])
    for s in result.sections:
        assert s.start_time == pytest.approx(max(0.0, (s.start_bar - 1) * BAR), abs=1e-3)


def test_constant_tempo_grid_works(tmp_path):
    audio = _write(tmp_path, _synthetic_stems())
    tempo_map, placement = TempoMap.constant(BPM), compute_placement(0.0, 0.0, BPM)
    result = detect_sections(audio, tempo_map, placement, 0.0)
    assert _starts(result)[:4] == [1, 5, 13, 21]


def test_run_writes_source_time_sections_with_evidence(tmp_path):
    cfg = _config(tmp_path)
    audio = _write(tmp_path, _synthetic_stems())
    tempo_map, placement = _timing()
    result, inv = run_detect_sections(audio, tempo_map, placement, 0.0, cfg)
    assert not inv.warnings
    data = json.loads((cfg.reports_dir / "sections.json").read_text())
    assert [s["start_time"] for s in data["sections"]] == [s.start_time for s in result.sections]
    assert "stem_entry:vocals" in data["sections"][2]["source"]
    assert data["method"] == "bar_novelty+stem_cues"


# --- pipeline call site ---

def _file(tmp: Path, name: str, role: FileRole, stem_type: StemType) -> DiscoveredFile:
    p = tmp / name
    p.touch()
    return DiscoveredFile(path=p, role=role, stem_type=stem_type)


def _manifest() -> ProcessingManifest:
    m = ProcessingManifest(target_sr=44100)
    m.bpm = BPM
    m.beat_times = _beats()
    m.downbeat_time = 0.0
    m.offset_seconds = 0.0
    return m


@pytest.mark.parametrize("with_mix", [False, True])
def test_pipeline_analyzes_the_whole_song(tmp_path, with_mix):
    from suno_to_logic.pipeline import _run_advanced_features

    stems = [
        _file(tmp_path, "0 Backing Vocals.wav", FileRole.AUDIO_STEM, StemType.BACKING_VOCALS),
        _file(tmp_path, "1 Drums.wav", FileRole.AUDIO_STEM, StemType.DRUMS),
        _file(tmp_path, "2 Vocals.wav", FileRole.AUDIO_STEM, StemType.VOCALS),
    ]
    mix = _file(tmp_path, "mix.wav", FileRole.AUDIO_FULL_MIX, StemType.FULL_MIX) if with_mix else None
    inventory = ProjectInventory(source_dir=tmp_path, full_mix=mix, stems=stems)
    cfg = _config(tmp_path)
    cfg.detect_sections = True
    with patch("suno_to_logic.features.detect_sections.run_detect_sections") as run:
        run.return_value = (None, FeatureInvocation(feature="detect_sections"))
        _run_advanced_features(cfg, _manifest(), inventory, None, None)
    audio, tempo_map, placement, offset = run.call_args.args[:4]
    assert audio.full_mix == (mix.path if with_mix else None)
    assert audio.stems == [("backing_vocals", stems[0].path), ("drums", stems[1].path),
                           ("vocals", stems[2].path)]
    assert offset == 0.0 and placement.downbeat_bar >= 1


# --- labels ---

def _abab_c_stems() -> dict[str, np.ndarray]:
    """Five 8-bar sections with textures A B A B C (bar 1 at time 0)."""
    t = _t(SR, 40 * BAR)
    a = 0.2 * sum(np.sin(2 * np.pi * f * t) for f in (220.0, 261.63, 329.63))
    saw = 2 * ((t * 440.0) % 1.0) - 1
    b = 0.1 * saw + 0.1 * np.sin(2 * np.pi * 349.23 * t)
    noise = np.random.default_rng(1).standard_normal(len(t))
    c = 0.05 * noise + 0.2 * np.sin(2 * np.pi * 98.0 * t)
    y = np.zeros_like(t)
    for k, part in enumerate((a, b, a, b, c)):
        lo, hi = int(k * 8 * BAR * SR), int((k + 1) * 8 * BAR * SR)
        y[lo:hi] = part[lo:hi]
    return {"keys": y}


def _abab_c_timing():
    return build_tempo_map([i * BEAT for i in range(40 * 4)], 0.0, 0.0, bpm=BPM)


def test_similarity_letters_follow_the_texture_pattern(tmp_path):
    audio = _write(tmp_path, _abab_c_stems())
    result = detect_sections(audio, *_abab_c_timing(), 0.0)
    assert _starts(result) == [1, 9, 17, 25, 33]
    assert [s.label for s in result.sections] == ["A", "B", "A", "B", "C"]


def test_names_mode_keeps_the_old_heuristic(tmp_path):
    audio = _write(tmp_path, _abab_c_stems())
    result = detect_sections(audio, *_abab_c_timing(), 0.0, labels=SectionLabels.NAMES)
    assert [s.label for s in result.sections] == ["intro", "verse", "chorus", "verse", "outro"]


def test_letters_start_at_a_and_continue_past_z():
    feats = np.eye(30)  # 30 mutually dissimilar sections
    spans = [SectionSpan(bars=4, energy=1.0, features=f) for f in feats]
    labels = label_sections(spans, SectionLabels.LETTERS)
    assert labels[:3] == ["A", "B", "C"] and labels[25:28] == ["Z", "AA", "AB"]
    same = [SectionSpan(bars=4, energy=1.0, features=np.ones(3)) for _ in range(3)]
    assert label_sections(same, SectionLabels.LETTERS) == ["A", "A", "A"]
    assert label_sections([], SectionLabels.LETTERS) == []
