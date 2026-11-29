"""Pipeline-level tests: real `run_pipeline` on tiny synthetic exports.

BPM detection and stem separation are mocked so the tests are fast and
deterministic; audio processing (ffmpeg), MIDI cleanup and the Logic export run
for real.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pretty_midi
import pytest
import soundfile as sf
from typer.testing import CliRunner

from suno_to_logic.cli import app
from suno_to_logic.config import SunoPrepConfig
from suno_to_logic.models import BPMResult, SeparationResult, SeparatorBackend
from suno_to_logic.pipeline import run_pipeline

SONG = "My Song"
DOWNBEAT = 1.0  # seconds; with --align downbeat this is the trim offset
SECONDS = 4.0

runner = CliRunner()


def _wav(path: Path, sr: int, seconds: float = SECONDS, freq: float = 220.0) -> Path:
    t = np.arange(int(sr * seconds)) / sr
    mono = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sf.write(path, np.column_stack([mono, mono]), sr, subtype="PCM_16")
    return path


def _bpm_result() -> BPMResult:
    return BPMResult(
        bpm=120.0,
        confidence=0.9,
        beat_times=[DOWNBEAT + 0.5 * i for i in range(6)],
        downbeat_time=DOWNBEAT,
        leading_silence=0.0,
    )


@pytest.fixture()
def song_dir(tmp_path: Path) -> Path:
    src = tmp_path / "export"
    src.mkdir()
    _wav(src / f"0 {SONG}.wav", 48000)
    _wav(src / "1 Drums.wav", 48000, freq=110.0)
    _wav(src / "2 Choir.wav", 48000, freq=440.0)
    pm = pretty_midi.PrettyMIDI(initial_tempo=120)
    inst = pretty_midi.Instrument(program=0)
    inst.notes.append(pretty_midi.Note(velocity=100, pitch=60, start=1.5, end=2.0))
    pm.instruments.append(inst)
    pm.write(str(src / f"{SONG} (Bass).mid"))
    return src


@pytest.fixture()
def mock_bpm():
    with patch(
        "suno_to_logic.pipeline.analyze_bpm_from_inventory", return_value=_bpm_result()
    ) as m:
        yield m


def _fake_backend() -> MagicMock:
    """A separator that writes one untrimmed 44.1k stem, as demucs would."""
    def separate(input_path: Path, output_dir: Path) -> SeparationResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        stem = _wav(output_dir / "guitar.wav", 44100, freq=330.0)
        return SeparationResult(
            backend=SeparatorBackend.DEMUCS, model="htdemucs",
            input_path=input_path, output_stems=[stem],
        )

    backend = MagicMock()
    backend.separate.side_effect = separate
    return backend


def test_generated_stems_trimmed_like_originals(song_dir, mock_bpm):
    config = SunoPrepConfig(
        source_dir=song_dir, align_mode="downbeat", separate_missing=True
    )
    with patch("suno_to_logic.pipeline.get_backend", return_value=_fake_backend()):
        manifest = run_pipeline(config)

    assert manifest.offset_seconds == DOWNBEAT
    (gen,) = manifest.generated_stems
    (drums,) = [s for s in manifest.stems if s.stem_type.value == "drums"]
    gen_info, drums_info = sf.info(gen.output_path), sf.info(drums.output_path)
    # Same offset and target rate as the regular stems -> one shared timeline.
    assert gen_info.samplerate == drums_info.samplerate == 48000
    assert abs(gen_info.duration - (SECONDS - DOWNBEAT)) < 0.01
    assert abs(gen_info.frames - drums_info.frames) < 48
    assert any("trimmed" in s for s in gen.processing_steps)


def test_pipeline_records_source_names(song_dir, mock_bpm):
    manifest = run_pipeline(SunoPrepConfig(source_dir=song_dir, align_mode="downbeat"))
    by_type = {s.stem_type.value: s.source_name for s in manifest.stems}
    assert by_type["other"] == "2 Choir"
    assert by_type["drums"] == "1 Drums"
    assert [m.source_name for m in manifest.midi_files] == [f"{SONG} (Bass)"]
