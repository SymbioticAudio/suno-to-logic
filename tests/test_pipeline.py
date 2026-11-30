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


# --- process --export-logic end to end (F3) ---

BUNDLE = f"{SONG}.logicx"


def test_process_export_logic_writes_bundle(song_dir, mock_bpm):
    from suno_to_logic.features.export_logicx import read_back

    result = runner.invoke(
        app, ["process", str(song_dir), "--export-logic", "--align", "downbeat"]
    )
    assert result.exit_code == 0, result.output
    bundle = song_dir / "processed" / BUNDLE
    model = read_back(bundle)
    assert model["initial_bpm"] == 120.0
    assert len(model["audio_regions"]) == 3  # drums, choir, reference mix
    assert [r for r in model["midi_regions"] if r["notes"]]


def test_process_refuses_existing_bundle_before_processing(song_dir, mock_bpm):
    bundle = song_dir / "processed" / BUNDLE
    bundle.mkdir(parents=True)
    (bundle / "keep.txt").write_text("keep")

    result = runner.invoke(app, ["process", str(song_dir), "--export-logic"])
    assert result.exit_code != 0
    assert "--force" in result.output
    mock_bpm.assert_not_called()
    assert not (song_dir / "processed" / "stems").exists()
    assert (bundle / "keep.txt").read_text() == "keep"


def test_process_refuses_existing_aaf_outputs_before_processing(song_dir, mock_bpm):
    out = song_dir / "processed"
    out.mkdir()
    (out / f"{SONG} (Logic).mid").write_bytes(b"old")

    result = runner.invoke(
        app, ["process", str(song_dir), "--export-logic", "--format", "aaf"]
    )
    assert result.exit_code != 0
    assert "--force" in result.output
    mock_bpm.assert_not_called()
    assert (out / f"{SONG} (Logic).mid").read_bytes() == b"old"


def test_process_force_skips_preflight(song_dir, mock_bpm):
    bundle = song_dir / "processed" / BUNDLE
    bundle.mkdir(parents=True)
    result = runner.invoke(
        app, ["process", str(song_dir), "--export-logic", "--force", "--align", "downbeat"]
    )
    assert result.exit_code == 0, result.output
    assert (bundle / "Alternatives").is_dir()


def test_process_exits_nonzero_when_export_fails(song_dir, mock_bpm):
    import json

    with patch(
        "suno_to_logic.features.export_logicx.build_logicx",
        side_effect=RuntimeError("disk full"),
    ):
        result = runner.invoke(
            app, ["process", str(song_dir), "--export-logic", "--align", "downbeat"]
        )
    assert result.exit_code == 1
    manifest = json.loads(
        (song_dir / "processed" / "reports" / "manifest.json").read_text()
    )
    # Export warnings reach manifest.warnings, not just the invocation record.
    assert any("disk full" in w for w in manifest["warnings"])


def test_process_dry_run_export_reports_plan(song_dir, mock_bpm):
    result = runner.invoke(
        app, ["process", str(song_dir), "--export-logic", "--dry-run", "--align", "downbeat"]
    )
    assert result.exit_code == 0, result.output
    assert f"Would export {BUNDLE}" in result.output
    assert not (song_dir / "processed").exists()


@pytest.mark.parametrize(
    "names, stem_value",
    [
        (("Song (Choir)", "Song (Whistle)"), "other"),
        (("Song (Vocals)", "Song (Lead Vocals)"), "vocals"),
    ],
)
def test_unnumbered_stems_never_share_an_output(tmp_path, mock_bpm, names, stem_value):
    src = tmp_path / "export"
    src.mkdir()
    for name, freq in zip(names, (220.0, 660.0)):
        _wav(src / f"{name}.wav", 48000, freq=freq)

    manifest = run_pipeline(SunoPrepConfig(source_dir=src, align_mode="downbeat"))

    stems = [s for s in manifest.stems if s.stem_type.value == stem_value]
    assert len(stems) == 2
    paths = [s.output_path for s in stems]
    assert len(set(paths)) == 2
    assert paths[0].name == f"00_{stem_value}.wav"
    assert paths[1].name == f"00_{stem_value}_2.wav"
    a, _ = sf.read(paths[0])
    b, _ = sf.read(paths[1])
    n = min(len(a), len(b))
    assert not np.allclose(a[:n], b[:n], atol=1e-3)
