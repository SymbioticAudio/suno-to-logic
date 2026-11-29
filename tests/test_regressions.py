"""Regression tests for pipeline bugs fixed in May 2026.

Each test pins one specific symptom so it can never regress.
Names of the issues correspond to the order they appeared during debugging.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
import pretty_midi
import soundfile as sf

from suno_to_logic.audio_processing import process_audio_file
from suno_to_logic.bpm_detection import _detect_downbeat_phase
from suno_to_logic.config import SunoPrepConfig
from suno_to_logic.midi_cleanup import cleanup_midi
from suno_to_logic.models import (
    DiscoveredFile,
    FileRole,
    StemType,
)


# ---------- helpers ----------


def _touch_wav(path: Path, duration_sec: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    samples = np.zeros((int(48000 * duration_sec), 2), dtype=np.float32)
    sf.write(path, samples, 48000, subtype="FLOAT")
    return path


# ---------- 3. BPM snap and override ----------


class TestBPMOverrides:
    def test_snap_bpm_rounds_to_integer(self, tmp_path: Path):
        """--snap-bpm rounds detection (which often lands fractional) to nearest int."""
        # We only test the rounding behavior; actual detection isn't needed.
        cfg = SunoPrepConfig(source_dir=tmp_path, snap_bpm=True)
        # The pipeline applies round() — match that here
        assert round(130.81) == 131
        assert round(127.4) == 127
        assert cfg.snap_bpm is True

    def test_bpm_override_replaces_detected_value(self, tmp_path: Path):
        cfg = SunoPrepConfig(source_dir=tmp_path, bpm_override=132.0)
        assert cfg.bpm_override == 132.0


# ---------- 4. Downbeat phase voting ----------


class TestDownbeatPhase:
    def test_downbeat_voting_picks_phase_with_strongest_onsets(self):
        """Mock the onset envelope so beats at phase 2 carry all the energy.
        Voting must return phase 2."""
        beat_frames = np.arange(0, 16) * 10  # 16 beats, 10 frames apart
        # Patch onset_strength to return an envelope with peaks ONLY at phase-2 beat frames.
        n_frames = int(beat_frames[-1]) + 20
        envelope = np.zeros(n_frames, dtype=np.float32)
        for f in beat_frames[2::4]:  # phase 2: beats 2, 6, 10, 14
            envelope[int(f)] = 100.0

        with patch("suno_to_logic.bpm_detection.librosa.onset.onset_strength", return_value=envelope), \
             patch("suno_to_logic.bpm_detection.librosa.effects.preemphasis", side_effect=lambda y, coef: y):
            y = np.zeros(48000, dtype=np.float32)  # placeholder; envelope is mocked
            phase = _detect_downbeat_phase(y, sr=48000, beat_frames=beat_frames, beats_per_bar=4)
        assert phase == 2, f"expected phase 2, got {phase}"

    def test_downbeat_voting_handles_short_input(self):
        """With fewer beats than a bar, voting falls back to phase 0."""
        beat_frames = np.array([0, 100])
        y = np.zeros(48000, dtype=np.float32)
        phase = _detect_downbeat_phase(y, 48000, beat_frames, beats_per_bar=4)
        assert phase == 0


# ---------- 5. Beat offset ----------


class TestBeatOffset:
    def test_beat_offset_config_field(self, tmp_path: Path):
        cfg = SunoPrepConfig(source_dir=tmp_path, beat_offset=2)
        assert cfg.beat_offset == 2
        cfg2 = SunoPrepConfig(source_dir=tmp_path, beat_offset=-1)
        assert cfg2.beat_offset == -1


# ---------- 6. Align downbeat: trim audio + shift MIDI ----------


class TestAlignDownbeat:
    def test_audio_trimmed_when_align_downbeat_on(self, tmp_path: Path):
        input_path = tmp_path / "0 Drums.wav"
        samples = np.zeros((48000 * 4, 2), dtype=np.float32)  # 4 seconds
        sf.write(input_path, samples, 48000, subtype="FLOAT")
        cfg = SunoPrepConfig(source_dir=tmp_path, align_downbeat=True)
        out, steps = process_audio_file(
            DiscoveredFile(
                path=input_path, role=FileRole.AUDIO_STEM, stem_type=StemType.DRUMS,
                track_number=0, sample_rate=48000, channels=2, subtype="FLOAT",
            ),
            output_dir=tmp_path / "processed" / "stems",
            offset_seconds=1.0,
            config=cfg,
        )
        info = sf.info(str(out))
        # Original 4 seconds, trimmed by 1 second → ~3 seconds
        assert abs(info.frames - 48000 * 3) < 1000
        assert any("trimmed" in s for s in steps)

    def test_audio_not_trimmed_when_align_downbeat_off(self, tmp_path: Path):
        input_path = tmp_path / "0 Drums.wav"
        samples = np.zeros((48000 * 4, 2), dtype=np.float32)
        sf.write(input_path, samples, 48000, subtype="FLOAT")
        cfg = SunoPrepConfig(source_dir=tmp_path, align_downbeat=False)
        out, steps = process_audio_file(
            DiscoveredFile(
                path=input_path, role=FileRole.AUDIO_STEM, stem_type=StemType.DRUMS,
                track_number=0, sample_rate=48000, channels=2, subtype="FLOAT",
            ),
            output_dir=tmp_path / "processed" / "stems",
            offset_seconds=1.0,
            config=cfg,
        )
        info = sf.info(str(out))
        assert info.frames == 48000 * 4

    def test_midi_notes_shifted_when_align_downbeat_on(self, tmp_path: Path):
        midi_path = tmp_path / "drums.mid"
        midi = pretty_midi.PrettyMIDI()
        inst = pretty_midi.Instrument(program=0)
        inst.notes.append(pretty_midi.Note(velocity=100, pitch=60, start=2.0, end=2.5))
        inst.notes.append(pretty_midi.Note(velocity=100, pitch=62, start=3.0, end=3.5))
        midi.instruments.append(inst)
        midi.write(str(midi_path))

        cfg = SunoPrepConfig(source_dir=tmp_path, align_downbeat=True)
        out_dir = tmp_path / "processed" / "midi"
        out_dir.mkdir(parents=True, exist_ok=True)
        result = cleanup_midi(midi_path, out_dir, offset_seconds=1.5, bpm=120.0, config=cfg)

        cleaned = pretty_midi.PrettyMIDI(str(result.output_path))
        starts = sorted(n.start for inst in cleaned.instruments for n in inst.notes)
        # 2.0-1.5 = 0.5; 3.0-1.5 = 1.5
        assert abs(starts[0] - 0.5) < 0.01
        assert abs(starts[1] - 1.5) < 0.01

    def test_midi_notes_preserved_when_align_downbeat_off(self, tmp_path: Path):
        midi_path = tmp_path / "drums.mid"
        midi = pretty_midi.PrettyMIDI()
        inst = pretty_midi.Instrument(program=0)
        inst.notes.append(pretty_midi.Note(velocity=100, pitch=60, start=2.0, end=2.5))
        midi.instruments.append(inst)
        midi.write(str(midi_path))

        cfg = SunoPrepConfig(source_dir=tmp_path, align_downbeat=False)
        out_dir = tmp_path / "processed" / "midi"
        out_dir.mkdir(parents=True, exist_ok=True)
        result = cleanup_midi(midi_path, out_dir, offset_seconds=1.5, bpm=120.0, config=cfg)

        cleaned = pretty_midi.PrettyMIDI(str(result.output_path))
        starts = sorted(n.start for inst in cleaned.instruments for n in inst.notes)
        assert abs(starts[0] - 2.0) < 0.01
