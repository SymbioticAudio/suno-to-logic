"""Tests for the native .logicx session writer (read-back via logicx.session_model)."""

from __future__ import annotations

import json
import plistlib
from pathlib import Path

import numpy as np
import pretty_midi
import pytest
import soundfile as sf

from logicx import ProjectData
from logicx import inspect as lx_inspect

from suno_to_logic.config import SunoPrepConfig
from suno_to_logic.features.export_logicx import (
    AudioTrackSpec,
    MidiTrackSpec,
    SessionSpec,
    build_logicx,
    build_session_spec,
    build_smoke,
    load_sections,
    midi_notes_from_file,
    read_back,
    run_export_logic,
    to_pcm24,
)
from suno_to_logic.models import FeatureInvocation, ProcessedFile, ProcessingManifest, StemType
from suno_to_logic.reporting import write_manifest

SR = 48000


def _sine_wav(path: Path, freq: float = 440.0, seconds: float = 0.5) -> Path:
    t = np.arange(int(SR * seconds)) / SR
    data = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sf.write(path, np.column_stack([data, data]), SR, subtype="FLOAT")
    return path


def _project_data(bundle: Path) -> bytes:
    return (bundle / "Alternatives" / "000" / "ProjectData").read_bytes()


def _midi_regions_with_notes(model: dict) -> list[dict]:
    return [r for r in model["midi_regions"] if r["notes"]]


def test_build_round_trip(tmp_path):
    vocals = _sine_wav(tmp_path / "vocals.wav", 440.0)
    bass = _sine_wav(tmp_path / "bass.wav", 110.0)
    spec = SessionSpec(
        bpm=128,
        sample_rate=SR,
        audio=[
            AudioTrackSpec(name="Vocals", wav=vocals, tick=1920),
            AudioTrackSpec(name="Bass", wav=bass, tick=1920),
        ],
        midi=[
            MidiTrackSpec(
                name="MIDI Bass",
                notes=[(0, 36, 100, 480), (960, 38, 90, 480)],
                tick=1920,
            )
        ],
        markers=[(0, "Intro"), (15360, "Verse")],
    )
    out = tmp_path / "song.logicx"

    assert build_logicx(spec, out) == out

    model = read_back(out)
    assert model["initial_bpm"] == 128.0
    assert model["meter_map"] == [(0, 4, 4)]
    assert model["markers"] == [(0, "Intro"), (15360, "Verse")]
    assert len(model["audio_regions"]) == 2
    assert all(r["position_tick"] == 1920 for r in model["audio_regions"])
    midi = _midi_regions_with_notes(model)
    assert len(midi) == 1
    assert midi[0]["position_tick"] == 1920
    assert len(midi[0]["notes"]) == 2

    data = _project_data(out)
    for name in (b"Vocals", b"MIDI Bass"):
        assert name in data
    assert b"Bass" in data.replace(b"MIDI Bass", b"")

    # Track order: logicx puts instrument tracks above audio; audio keeps spec order.
    audio_regions = sorted(model["audio_regions"], key=lambda r: r["track"])
    assert [r["name"] for r in audio_regions] == ["Vocals", "Bass"]
    assert midi[0]["track"] < min(r["track"] for r in audio_regions)

    md = plistlib.loads((out / "Alternatives" / "000" / "MetaData.plist").read_bytes())
    assert md["BeatsPerMinute"] == 128.0

    wavs = list(out.rglob("*.wav"))
    assert len(wavs) == 2
    for w in wavs:
        assert sf.info(w).subtype == "PCM_24"


def _track_contents(bundle: Path) -> list[tuple[str, list]]:
    """[(track name, [regions on it])] per arrange row, in arrange (stream) order.

    The arrange rows are the populated `karT`@0x040000 rows of row_type 1 (3 = master);
    each points at an environment channel slot whose `ivnE` carries the display name.
    Placement events address tracks by 1-based arrange position. Audio regions are
    identified by name, MIDI regions by their note count.
    """
    pd = ProjectData.parse(_project_data(bundle))
    names = {e["slot"]: e["name"] for e in lx_inspect.environment(pd)}
    rows = [t for t in lx_inspect.tracks(pd)
            if t["cluster"] == 0x040000 and t.get("row_type") == 1]
    model = read_back(bundle)
    out = []
    for pos, row in enumerate(rows, start=1):
        regions = [r["name"] for r in model["audio_regions"] if r["track"] == pos]
        regions += [len(r["notes"]) for r in model["midi_regions"]
                    if r["track"] == pos and r["notes"]]
        out.append((names[row["channel_slot"]], regions))
    return out


def _three_by_three_spec(tmp_path: Path) -> SessionSpec:
    audio = [
        AudioTrackSpec(name=n, wav=_sine_wav(tmp_path / f"{n}.wav", 200.0 + 100 * i), tick=0)
        for i, n in enumerate(["Vocals", "Drums", "Bass"])
    ]
    midi = [
        MidiTrackSpec(name=n, notes=[(j * 480, 60, 100, 240) for j in range(k)], tick=0)
        for n, k in [("MIDI Vocals", 1), ("MIDI Drums", 2), ("MIDI Bass", 3)]
    ]
    return SessionSpec(bpm=120, sample_rate=SR, audio=audio, midi=midi, markers=[])


def test_each_region_on_its_own_named_track(tmp_path):
    out = build_logicx(_three_by_three_spec(tmp_path), tmp_path / "3x3.logicx")

    contents = dict(_track_contents(out))
    assert contents == {
        "MIDI Vocals": [1], "MIDI Drums": [2], "MIDI Bass": [3],
        "Vocals": ["Vocals"], "Drums": ["Drums"], "Bass": ["Bass"],
    }
    # exactly our six tracks: no leftover base "Inst 1" / "Audio 1"
    assert len(_track_contents(out)) == 6


def test_writer_rows_follow_spec_order(tmp_path):
    # The writer's fixed layout: MIDI 1, audio 1, the other MIDI tracks, the other audio.
    out = build_logicx(_three_by_three_spec(tmp_path), tmp_path / "order.logicx")
    assert _track_contents(out) == [
        ("MIDI Vocals", [1]), ("Vocals", ["Vocals"]), ("MIDI Drums", [2]),
        ("MIDI Bass", [3]), ("Drums", ["Drums"]), ("Bass", ["Bass"]),
    ]


def test_smoke_regions_on_named_tracks(tmp_path):
    out = build_smoke(tmp_path)
    assert _track_contents(out) == [("Smoke MIDI", [16]), ("Smoke Audio", ["Smoke Audio"])]


def test_build_audio_only(tmp_path):
    wav = _sine_wav(tmp_path / "a.wav")
    spec = SessionSpec(
        bpm=120, sample_rate=SR,
        audio=[AudioTrackSpec(name="Vocals", wav=wav, tick=0)],
        midi=[], markers=[(0, "Intro")],
    )
    out = build_logicx(spec, tmp_path / "audio.logicx")
    model = read_back(out)
    assert len(model["audio_regions"]) == 1
    assert _midi_regions_with_notes(model) == []
    # logicx can't delete tracks: the base's instrument track stays, empty.
    assert _track_contents(out) == [("Inst 1", []), ("Vocals", ["Vocals"])]


def test_build_midi_only_keeps_empty_base_audio_track(tmp_path):
    spec = SessionSpec(
        bpm=120, sample_rate=SR, audio=[],
        midi=[MidiTrackSpec(name="MIDI Bass", notes=[(0, 36, 100, 480)], tick=0)],
        markers=[],
    )
    out = build_logicx(spec, tmp_path / "midi.logicx")
    assert _track_contents(out) == [("MIDI Bass", [1]), ("Audio 1", [])]


def test_build_without_markers(tmp_path):
    wav = _sine_wav(tmp_path / "a.wav")
    spec = SessionSpec(
        bpm=120, sample_rate=SR,
        audio=[AudioTrackSpec(name="Vocals", wav=wav, tick=0)],
        midi=[], markers=[],
    )
    model = read_back(build_logicx(spec, tmp_path / "nomarkers.logicx"))
    assert "Intro" not in [name for _tick, name in model["markers"]]


def test_build_resamples_to_project_rate(tmp_path):
    src = tmp_path / "a44.wav"
    sf.write(src, np.zeros((4410, 2), dtype=np.float32), 44100, subtype="FLOAT")
    spec = SessionSpec(
        bpm=120, sample_rate=SR,
        audio=[AudioTrackSpec(name="Vocals", wav=src, tick=0)],
        midi=[], markers=[],
    )
    out = build_logicx(spec, tmp_path / "rs.logicx")
    (wav,) = list(out.rglob("*.wav"))
    info = sf.info(wav)
    assert info.samplerate == SR
    assert info.subtype == "PCM_24"


def test_midi_notes_from_file(tmp_path):
    pm = pretty_midi.PrettyMIDI(initial_tempo=120)
    inst = pretty_midi.Instrument(program=0)
    inst.notes.append(pretty_midi.Note(velocity=100, pitch=60, start=0.5, end=0.75))
    pm.instruments.append(inst)
    path = tmp_path / "n.mid"
    pm.write(str(path))

    assert midi_notes_from_file(path, 120) == [(960, 60, 100, 480)]


def test_midi_notes_from_file_merges_sorts_and_min_length(tmp_path):
    # High file resolution so a sub-tick (@960) note survives the MIDI round trip.
    pm = pretty_midi.PrettyMIDI(resolution=9600, initial_tempo=120)
    a = pretty_midi.Instrument(program=0)
    a.notes.append(pretty_midi.Note(velocity=80, pitch=64, start=1.0, end=1.5))
    b = pretty_midi.Instrument(program=33)
    b.notes.append(pretty_midi.Note(velocity=90, pitch=40, start=0.0, end=0.0002))
    pm.instruments.extend([a, b])
    path = tmp_path / "m.mid"
    pm.write(str(path))

    notes = midi_notes_from_file(path, 120)
    assert [n[1] for n in notes] == [40, 64]
    assert notes[0][3] == 1


def test_refuses_existing_bundle(tmp_path):
    wav = _sine_wav(tmp_path / "a.wav")
    spec = SessionSpec(
        bpm=120, sample_rate=SR,
        audio=[AudioTrackSpec(name="Vocals", wav=wav, tick=0)],
        midi=[], markers=[],
    )
    out = build_logicx(spec, tmp_path / "dup.logicx")
    with pytest.raises(FileExistsError):
        build_logicx(spec, out)


def test_build_lossless_packs_caf(tmp_path):
    wav = _sine_wav(tmp_path / "a.wav")
    spec = SessionSpec(
        bpm=120, sample_rate=SR,
        audio=[AudioTrackSpec(name="Vocals", wav=wav, tick=0)],
        midi=[], markers=[],
    )
    out = build_logicx(spec, tmp_path / "alac.logicx", lossless=True)
    assert list(out.rglob("*.wav")) == []
    assert read_back(out)["audio_regions"][0]["file"] == "Vocals.caf"


def _one_track_spec(wav: Path, sample_rate: int = SR, markers=None) -> SessionSpec:
    return SessionSpec(
        bpm=120, sample_rate=sample_rate,
        audio=[AudioTrackSpec(name="Vocals", wav=wav, tick=0)],
        midi=[], markers=markers or [],
    )


def test_rejects_unsupported_sample_rate(tmp_path):
    wav = _sine_wav(tmp_path / "a.wav")
    out = tmp_path / "sr.logicx"
    with pytest.raises(ValueError, match="sample rate"):
        build_logicx(_one_track_spec(wav, sample_rate=96000), out)
    assert not out.exists()


def test_removes_partial_bundle_on_failure(tmp_path, monkeypatch):
    def boom(self, *args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(ProjectData, "set_markers", boom)
    wav = _sine_wav(tmp_path / "a.wav")
    out = tmp_path / "partial.logicx"
    with pytest.raises(RuntimeError, match="boom"):
        build_logicx(_one_track_spec(wav, markers=[(0, "Intro")]), out)
    assert not out.exists()


def _wav_format_tag(path: Path) -> int:
    """The fmt chunk's wFormatTag, read from the raw RIFF bytes (1 = PCM)."""
    import struct

    data = path.read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    pos = 12
    while pos + 8 <= len(data):
        chunk_id, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        if chunk_id == b"fmt ":
            return struct.unpack("<H", data[pos + 8:pos + 10])[0]
        pos += 8 + size + (size & 1)
    raise AssertionError("no fmt chunk")


def test_to_pcm24_resample_writes_plain_pcm(tmp_path):
    # Stdlib `wave` before 3.12 can't read WAVE_FORMAT_EXTENSIBLE (0xFFFE).
    src = tmp_path / "a44.wav"
    sf.write(src, np.zeros((4410, 2), dtype=np.float32), 44100, subtype="FLOAT")
    out = to_pcm24(src, tmp_path / "out.wav", SR)
    assert _wav_format_tag(out) == 1
    info = sf.info(out)
    assert (info.samplerate, info.subtype, info.channels) == (SR, "PCM_24", 2)


def test_to_pcm24_without_ffmpeg(tmp_path, monkeypatch):
    src = tmp_path / "a44.wav"
    sf.write(src, np.zeros((441, 2), dtype=np.float32), 44100, subtype="FLOAT")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(RuntimeError, match="ffmpeg not found on PATH"):
        to_pcm24(src, tmp_path / "out.wav", SR)


# --- Manifest -> session spec -> bundle (Task 5) ---

SONG_TITLE = "My Song"
BUNDLE_NAME = f"{SONG_TITLE}.logicx"


def _write_midi(path: Path, notes: list[tuple[int, float, float]]) -> Path:
    pm = pretty_midi.PrettyMIDI(initial_tempo=120)
    inst = pretty_midi.Instrument(program=33)
    for pitch, start, end in notes:
        inst.notes.append(pretty_midi.Note(velocity=100, pitch=pitch, start=start, end=end))
    pm.instruments.append(inst)
    pm.write(str(path))
    return path


def make_processed_song(root: Path) -> tuple[ProcessingManifest, SunoPrepConfig]:
    """A processed song dir: 3 stems + full mix + generated stems, MIDI, sections."""
    config = SunoPrepConfig(source_dir=root)
    config.ensure_output_dirs()
    # The pipeline trims separator output like the original stems and records the
    # aligned copies, so every manifest audio path shares one timeline.
    aligned_dir = config.generated_stems_dir / "aligned"
    aligned_dir.mkdir(parents=True, exist_ok=True)

    def stem(name: str, stem_type: StemType, directory: Path, generated=False) -> ProcessedFile:
        wav = _sine_wav(directory / f"{name}.wav", seconds=0.25)
        return ProcessedFile(output_path=wav, stem_type=stem_type, was_generated=generated)

    cleaned = _write_midi(config.midi_dir / "song.mid", [(40, 0.0, 0.5)])
    repaired = _write_midi(
        config.midi_dir / "song.repaired.mid", [(43, 0.5, 1.0), (45, 1.0, 1.5)]
    )
    sections_path = config.reports_dir / "sections.json"

    manifest = ProcessingManifest(
        song_title=SONG_TITLE,
        bpm=120.0,
        offset_seconds=0.5,
        downbeat_time=5.5,
        target_sr=48000,
        stems=[
            stem("full_mix", StemType.FULL_MIX, config.stems_dir),
            stem("bass", StemType.BASS, config.stems_dir),
            stem("vocals", StemType.VOCALS, config.stems_dir),
            stem("drums", StemType.DRUMS, config.stems_dir),
        ],
        generated_stems=[
            stem("00_vocals", StemType.VOCALS, aligned_dir, generated=True),
            stem("01_guitar", StemType.GUITAR, aligned_dir, generated=True),
        ],
        midi_files=[ProcessedFile(output_path=cleaned, stem_type=StemType.BASS)],
        features_invoked=[
            FeatureInvocation(feature="detect_sections", output_files=[sections_path]),
            FeatureInvocation(
                feature="repair_midi", mode="apply",
                output_files=[config.reports_dir / "midi_repair.json", repaired],
            ),
        ],
    )
    sections_path.write_text(json.dumps({
        "method": "fixture",
        "sections": [
            {"label": "intro", "start_time": 0.0, "end_time": 6.6},
            {"label": "verse", "start_time": 6.6, "end_time": 20.0},
        ],
    }))
    write_manifest(manifest, config)
    return manifest, config


def test_load_sections(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    assert [s.label for s in load_sections(config, manifest)] == ["intro", "verse"]
    (config.reports_dir / "sections.json").unlink()
    assert load_sections(config, manifest) == []


def test_load_sections_ignores_stale_file(tmp_path):
    # sections.json from an earlier run is ignored unless this run detected sections.
    manifest, config = make_processed_song(tmp_path)
    manifest.features_invoked = [
        f for f in manifest.features_invoked if f.feature != "detect_sections"
    ]
    assert (config.reports_dir / "sections.json").exists()
    assert load_sections(config, manifest) == []


def test_spec_ignores_stale_midi_variant(tmp_path):
    # song.repaired.mid is on disk but this run's repair_midi didn't produce it.
    manifest, config = make_processed_song(tmp_path)
    manifest.features_invoked = [
        f for f in manifest.features_invoked if f.feature != "repair_midi"
    ]
    spec = build_session_spec(manifest, config, [])
    assert spec.midi[0].notes == [(0, 40, 100, 960)]


def test_spec_from_manifest(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    spec = build_session_spec(manifest, config, load_sections(config, manifest))

    assert spec.bpm == 120.0
    assert spec.sample_rate == 48000
    # Generated vocals are dropped (vocals already present); generated guitar fills a gap.
    # Bass has both MIDI and audio, so its audio pairs with the MIDI track (rows 1-2).
    assert [a.name for a in spec.audio] == ["Bass", "Vocals", "Drums", "Guitar", "Reference Mix"]
    assert spec.audio[-1].wav == config.stems_dir / "full_mix.wav"
    # Generated stems are placed from their trimmed copies, at the shared tick.
    assert spec.audio[3].wav == config.generated_stems_dir / "aligned" / "01_guitar.wav"
    assert [m.name for m in spec.midi] == ["MIDI Bass"]
    # Notes come from the .repaired.mid sibling, not the cleaned file.
    assert spec.midi[0].notes == [(960, 43, 100, 960), (1920, 45, 100, 960)]
    assert {t.tick for t in spec.audio + spec.midi} == {1920}
    assert spec.markers == [(0, "Intro"), (15360, "Verse")]


def test_spec_names_other_stems_from_source_and_dedupes(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    d = config.stems_dir

    def pf(name: str, stem_type: StemType, source: str) -> ProcessedFile:
        wav = _sine_wav(d / f"{name}.wav", seconds=0.25)
        return ProcessedFile(output_path=wav, stem_type=stem_type, source_name=source)

    manifest.stems = [
        pf("05_other", StemType.OTHER, "5 Choir"),
        pf("06_other", StemType.OTHER, "6 Whistle"),
        pf("07_other", StemType.OTHER, "7 Choir"),
        pf("08_vocals", StemType.VOCALS, "8 Vocals"),
        pf("09_vocals", StemType.VOCALS, "9 Lead Vocal"),
    ]
    manifest.generated_stems = []
    manifest.midi_files = [
        ProcessedFile(
            output_path=manifest.midi_files[0].output_path,
            stem_type=StemType.OTHER, source_name="My Song (Whistle)",
        ),
        ProcessedFile(
            output_path=manifest.midi_files[0].output_path,
            stem_type=StemType.OTHER, source_name="My Song",
        ),
    ]
    spec = build_session_spec(manifest, config, [])
    assert [a.name for a in spec.audio] == ["Vocals", "Vocals 2", "Choir", "Whistle", "Choir 2"]
    assert [m.name for m in spec.midi] == ["MIDI Whistle", "MIDI (Song)"]


def test_spec_dedupes_across_audio_and_midi(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    manifest.stems = manifest.stems[:1]  # just the reference mix
    manifest.generated_stems = []
    manifest.midi_files = manifest.midi_files * 2  # two MIDI Bass parts
    spec = build_session_spec(manifest, config, [])
    names = [m.name for m in spec.midi] + [a.name for a in spec.audio]
    assert names == ["MIDI Bass", "MIDI Bass 2", "Reference Mix"]


def test_spec_falls_back_to_48k_for_unsupported_rate(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    manifest.target_sr = 96000
    assert build_session_spec(manifest, config, []).sample_rate == 48000


def test_run_export_logic_writes_bundle_and_report(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    result, invocation = run_export_logic(manifest, config)

    bundle = config.resolved_output_dir / BUNDLE_NAME
    assert invocation.feature == "export_logic"
    assert invocation.warnings == []
    assert result.output_path == bundle
    assert (result.audio_tracks, result.midi_tracks, result.markers) == (5, 1, 2)
    assert result.bpm_set == 120.0

    model = read_back(bundle)
    assert model["initial_bpm"] == 120.0
    assert model["markers"] == [(0, "Intro"), (15360, "Verse")]
    audio = sorted(model["audio_regions"], key=lambda r: r["track"])
    assert [r["name"] for r in audio] == ["Bass", "Vocals", "Drums", "Guitar", "Reference Mix"]
    assert all(r["position_tick"] == 1920 for r in audio)
    (midi,) = _midi_regions_with_notes(model)
    assert midi["position_tick"] == 1920
    assert len(midi["notes"]) == 2

    report_path = config.reports_dir / "logic_export.json"
    assert report_path in invocation.output_files
    report = json.loads(report_path.read_text())
    assert report["downbeat_bar"] == 4
    assert report["format"] == "logicx"


def test_refuses_overwrite(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    first, _ = run_export_logic(manifest, config)
    before = _project_data(first.output_path)

    result, invocation = run_export_logic(manifest, config)
    assert result.output_path is None
    assert any("--force" in w for w in invocation.warnings)
    assert _project_data(first.output_path) == before


def test_force_overwrites(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    run_export_logic(manifest, config)
    bundle = config.resolved_output_dir / BUNDLE_NAME
    (bundle / "stale.txt").write_text("old")

    config.force = True
    result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == []
    assert result.output_path == bundle
    assert not (bundle / "stale.txt").exists()
    assert read_back(bundle)["initial_bpm"] == 120.0


def test_force_refuses_non_bundle_path(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    target = config.resolved_output_dir / BUNDLE_NAME
    target.write_text("not a bundle")

    config.force = True
    result, invocation = run_export_logic(manifest, config)
    assert result.output_path is None
    assert any("refusing" in w for w in invocation.warnings)
    assert target.read_text() == "not a bundle"


def test_force_refuses_bundle_outside_output_dir(tmp_path):
    manifest, config = make_processed_song(tmp_path / "song")
    outside = tmp_path / "elsewhere.logicx"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (config.resolved_output_dir / BUNDLE_NAME).symlink_to(outside)

    config.force = True
    result, invocation = run_export_logic(manifest, config)
    assert result.output_path is None
    assert any("refusing" in w for w in invocation.warnings)
    assert (outside / "keep.txt").read_text() == "keep"


def test_missing_bpm_warns(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    manifest.bpm = None
    result, invocation = run_export_logic(manifest, config)
    assert result.output_path is None
    assert any("BPM" in w for w in invocation.warnings)
    assert not (config.resolved_output_dir / BUNDLE_NAME).exists()


AAF_NAME = f"{SONG_TITLE}.aaf"
MIDI_NAME = f"{SONG_TITLE} (Logic).mid"


def test_aaf_export_writes_aaf_and_midi(tmp_path):
    pytest.importorskip("aaf2")
    manifest, config = make_processed_song(tmp_path)
    config.export_format = "aaf"
    result, invocation = run_export_logic(manifest, config)

    out = config.resolved_output_dir
    assert invocation.warnings == []
    assert result.format == "aaf"
    assert result.output_path == out / AAF_NAME
    assert (out / AAF_NAME).is_file()
    assert (out / MIDI_NAME).is_file()
    assert {out / AAF_NAME, out / MIDI_NAME} <= set(invocation.output_files)
    assert (result.audio_tracks, result.midi_tracks, result.markers) == (5, 1, 2)
    assert not (out / "stems_pcm24").exists()
    import mido
    conductor = mido.MidiFile(str(out / MIDI_NAME)).tracks[0]
    assert [m.name for m in conductor if m.type == "track_name"] == [SONG_TITLE]
    assert list(out.glob("*.logicx")) == []
    report = json.loads((config.reports_dir / "logic_export.json").read_text())
    assert report["format"] == "aaf"


def test_aaf_export_refuses_overwrite_without_force(tmp_path):
    pytest.importorskip("aaf2")
    manifest, config = make_processed_song(tmp_path)
    config.export_format = "aaf"
    out = config.resolved_output_dir
    (out / MIDI_NAME).write_bytes(b"old midi")

    result, invocation = run_export_logic(manifest, config)
    assert result.output_path is None
    assert any("--force" in w for w in invocation.warnings)
    assert not (out / AAF_NAME).exists()
    assert (out / MIDI_NAME).read_bytes() == b"old midi"


def test_aaf_export_force_replaces_both(tmp_path):
    pytest.importorskip("aaf2")
    manifest, config = make_processed_song(tmp_path)
    config.export_format = "aaf"
    out = config.resolved_output_dir
    (out / AAF_NAME).write_bytes(b"old aaf")
    (out / MIDI_NAME).write_bytes(b"old midi")

    config.force = True
    result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == []
    assert result.output_path == out / AAF_NAME
    assert (out / AAF_NAME).read_bytes() != b"old aaf"
    assert (out / MIDI_NAME).read_bytes() != b"old midi"


def test_aaf_export_ignores_lossless_with_warning(tmp_path):
    pytest.importorskip("aaf2")
    manifest, config = make_processed_song(tmp_path)
    config.export_format = "aaf"
    config.lossless = True
    result, invocation = run_export_logic(manifest, config)
    assert result.output_path == config.resolved_output_dir / AAF_NAME
    assert any("ALAC" in w and "AAF" in w for w in invocation.warnings)


def test_dry_run_skips_session_spec(tmp_path, monkeypatch):
    # In a dry run the processed files don't exist, so the spec must not be built.
    manifest, config = make_processed_song(tmp_path)
    config.dry_run = True

    def boom(*args, **kwargs):
        raise AssertionError("build_session_spec called in dry run")

    monkeypatch.setattr("suno_to_logic.features.export_logicx.build_session_spec", boom)
    result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == []
    assert result.output_path is None
    assert BUNDLE_NAME in invocation.recommendation
    assert "dry run" in invocation.recommendation
    assert not (config.resolved_output_dir / BUNDLE_NAME).exists()


def test_dry_run_aaf_names_both_outputs(tmp_path, monkeypatch):
    manifest, config = make_processed_song(tmp_path)
    config.dry_run = True
    config.export_format = "aaf"
    monkeypatch.setattr(
        "suno_to_logic.features.export_logicx.build_session_spec",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")),
    )
    result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == []
    assert AAF_NAME in invocation.recommendation
    assert MIDI_NAME in invocation.recommendation


# --- Tempo map (Task 11) ---

from suno_to_logic.logic_timeline import BAR_TICKS, PPQ, section_markers  # noqa: E402
from suno_to_logic.models import Section  # noqa: E402
from suno_to_logic.tempo_map import TempoMap  # noqa: E402

RAMP = TempoMap([(0, 120.0), (2 * BAR_TICKS, 150.0)])  # 2 bars of 120 (4 s), then 150


def test_build_writes_tempo_map(tmp_path):
    points = [(0, 132.7), (5 * BAR_TICKS, 133.12), (9 * BAR_TICKS, 134.61)]
    spec = SessionSpec(
        bpm=132.7, sample_rate=SR,
        audio=[AudioTrackSpec(name="Vocals", wav=_sine_wav(tmp_path / "a.wav"), tick=960)],
        midi=[MidiTrackSpec(name="MIDI Bass", notes=[(0, 36, 100, 480)], tick=960)],
        markers=[(0, "Intro")],
        tempo_map=TempoMap(points),
    )
    out = build_logicx(spec, tmp_path / "map.logicx")
    model = read_back(out)
    got = model["tempo_map"]
    assert [t for t, _ in got] == [t for t, _ in points]
    assert all(abs(g - b) <= 0.01 for (_, g), (_, b) in zip(got, points))
    assert model["initial_bpm"] == pytest.approx(132.7, abs=0.01)
    md = plistlib.loads((out / "Alternatives" / "000" / "MetaData.plist").read_bytes())
    assert md["BeatsPerMinute"] == pytest.approx(132.7)
    assert model["audio_regions"][0]["position_tick"] == 960


def test_spec_bpm_defaults_to_constant_map():
    spec = SessionSpec(bpm=128, sample_rate=SR, audio=[], midi=[], markers=[])
    assert spec.tempo_map.points == [(0, 128.0)]
    spec = SessionSpec(bpm=1, sample_rate=SR, audio=[], midi=[], markers=[], tempo_map=RAMP)
    assert spec.bpm == 120.0


def test_midi_note_under_ramp_lands_on_absolute_tick(tmp_path):
    pm = pretty_midi.PrettyMIDI(initial_tempo=120)
    inst = pretty_midi.Instrument(program=0)
    # Region starts at tick 1920 = 1.0 s; note at region time 5.0 s = project 6.0 s,
    # which is 2 s into the 150 BPM part: tick 7680 + 2 * 2400 = 12480.
    inst.notes.append(pretty_midi.Note(velocity=100, pitch=60, start=5.0, end=5.2))
    pm.instruments.append(inst)
    path = tmp_path / "r.mid"
    pm.write(str(path))

    (note,) = midi_notes_from_file(path, RAMP, region_tick=1920)
    assert note[0] + 1920 == 12480
    assert note[3] == 480  # 0.2 s at 150 BPM


def test_markers_under_ramp():
    from suno_to_logic.logic_timeline import Placement

    p = Placement(downbeat_offset_s=0.0, intro_bars=0, region_tick=1920, downbeat_bar=1)
    # Region at tick 1920 = 1.0 s; offset 0.5. Verse at 8.0 s -> region time 7.5 s ->
    # project 8.5 s -> tick 7680 + 4.5 * 2400 = 18480 (4.81 bars) -> bar line 19200.
    # A constant 120 BPM map gives 16320 (4.25 bars) -> 15360.
    secs = [Section(label="intro", start_time=0.0, end_time=1.0),
            Section(label="verse", start_time=8.0, end_time=9.0)]
    assert section_markers(secs, 0.5, p, RAMP) == [(0, "Intro"), (19200, "Verse")]
    assert section_markers(secs, 0.5, p, TempoMap.constant(120)) == [(0, "Intro"), (15360, "Verse")]


def _ramp_beats(bpm0: float, bpm1: float, duration: float, start: float) -> list[float]:
    beats, t = [], start
    while t < start + duration:
        beats.append(t)
        t += 60.0 / (bpm0 + (bpm1 - bpm0) * (t - start) / duration)
    return beats


def _ramp_song(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    manifest.beat_times = _ramp_beats(120.0, 126.0, 60.0, start=manifest.downbeat_time)
    return manifest, config


def test_spec_follows_tempo_map(tmp_path):
    from suno_to_logic.tempo_map import build_tempo_map

    manifest, config = _ramp_song(tmp_path)
    spec = build_session_spec(manifest, config, load_sections(config, manifest))
    tm, placement = build_tempo_map(
        manifest.beat_times, manifest.downbeat_time, manifest.offset_seconds, bpm=manifest.bpm
    )
    assert len(spec.tempo_map.points) > 1
    assert spec.tempo_map == tm
    assert spec.bpm == tm.points[0][1]
    assert {t.tick for t in spec.audio + spec.midi} == {placement.region_tick}
    # Notes are region-relative through the map.
    region_s = tm.ticks_to_seconds(placement.region_tick)
    assert spec.midi[0].notes[0][0] == tm.seconds_to_ticks(region_s + 0.5) - placement.region_tick


def test_spec_constant_tempo_when_disabled(tmp_path):
    manifest, config = _ramp_song(tmp_path)
    config.tempo_map = False
    spec = build_session_spec(manifest, config, [])
    assert spec.tempo_map.points == [(0, 120.0)]
    assert {t.tick for t in spec.audio} == {1920}


def test_spec_constant_tempo_when_bpm_was_overridden(tmp_path):
    manifest, config = _ramp_song(tmp_path)
    manifest.constant_tempo = True
    assert build_session_spec(manifest, config, []).tempo_map.points == [(0, 120.0)]


def test_run_export_logic_reports_tempo_map(tmp_path):
    manifest, config = _ramp_song(tmp_path)
    result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == []
    report = json.loads((config.reports_dir / "logic_export.json").read_text())
    points = [tuple(p) for p in report["tempo_points"]]
    assert len(points) > 1
    assert report["bpm_min"] == min(b for _, b in points)
    assert report["bpm_max"] == max(b for _, b in points)
    assert report["bpm_min"] < report["bpm_max"]
    assert 0 <= report["max_grid_error_ms"] < 15
    assert report["bpm_set"] == points[0][1]
    got = read_back(result.output_path)["tempo_map"]
    assert [t for t, _ in got] == [t for t, _ in points]
    assert "BPM" in invocation.recommendation and "-" in invocation.recommendation


def test_run_export_logic_constant_report(tmp_path):
    manifest, config = make_processed_song(tmp_path)  # no beats -> constant
    run_export_logic(manifest, config)
    report = json.loads((config.reports_dir / "logic_export.json").read_text())
    assert [tuple(p) for p in report["tempo_points"]] == [(0, 120.0)]
    assert report["bpm_min"] == report["bpm_max"] == 120.0
    assert report["max_grid_error_ms"] is None


def test_aaf_export_uses_tempo_map(tmp_path):
    pytest.importorskip("aaf2")
    import mido

    manifest, config = _ramp_song(tmp_path)
    config.export_format = "aaf"
    run_export_logic(manifest, config)
    report = json.loads((config.reports_dir / "logic_export.json").read_text())
    conductor = mido.MidiFile(str(config.resolved_output_dir / MIDI_NAME)).tracks[0]
    tempos = [m for m in conductor if m.type == "set_tempo"]
    assert len(tempos) == len(report["tempo_points"]) > 1


def _layout_song(root: Path, audio_types, midi_parts) -> tuple[ProcessingManifest, SunoPrepConfig]:
    """A minimal processed song: one stem per audio type; MIDI parts as (type, note count)."""
    config = SunoPrepConfig(source_dir=root)
    config.ensure_output_dirs()
    stems = [
        ProcessedFile(output_path=_sine_wav(config.stems_dir / f"{t.value}.wav", seconds=0.25),
                      stem_type=t)
        for t in audio_types
    ]
    midi = [
        ProcessedFile(
            output_path=_write_midi(config.midi_dir / f"{t.value}.mid",
                                    [(60, j * 0.25, j * 0.25 + 0.1) for j in range(n)]),
            stem_type=t,
        )
        for t, n in midi_parts
    ]
    manifest = ProcessingManifest(
        song_title=SONG_TITLE, bpm=120.0, offset_seconds=0.0, downbeat_time=0.0,
        target_sr=48000, constant_tempo=True, stems=stems, midi_files=midi,
    )
    return manifest, config


def test_export_pairs_first_matching_type_on_rows_1_and_2(tmp_path):
    S = StemType
    # Backing Vocals has MIDI only, so the first type with both is Drums (2nd MIDI part).
    manifest, config = _layout_song(
        tmp_path,
        [S.BASS, S.VOCALS, S.DRUMS],
        [(S.BASS, 3), (S.BACKING_VOCALS, 1), (S.DRUMS, 2)],
    )
    result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == []

    assert _track_contents(result.output_path) == [
        ("MIDI Drums", [2]), ("Drums", ["Drums"]),
        ("MIDI Backing Vocals", [1]), ("MIDI Bass", [3]),
        ("Vocals", ["Vocals"]), ("Bass", ["Bass"]),
    ]


def test_export_without_midi_warns_about_empty_instrument_track(tmp_path):
    manifest, config = _layout_song(tmp_path, [StemType.VOCALS], [])
    _result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == [
        "No MIDI parts: Logic project keeps an empty instrument track 'Inst 1' "
        "(the writer cannot delete tracks)"
    ]


def test_export_without_audio_warns_about_empty_audio_track(tmp_path):
    manifest, config = _layout_song(tmp_path, [], [(StemType.BASS, 1)])
    _result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == [
        "No audio stems: Logic project keeps an empty audio track 'Audio 1' "
        "(the writer cannot delete tracks)"
    ]


def test_report_has_tempo_coverage_fields(tmp_path):
    manifest, config = _ramp_song(tmp_path)
    result, invocation = run_export_logic(manifest, config)
    assert invocation.warnings == []
    report = json.loads((config.reports_dir / "logic_export.json").read_text())
    assert report["followed_until_s"] == pytest.approx(manifest.beat_times[-1])
    assert report["beats_used"] == len(manifest.beat_times)
    assert report["beats_rejected"] == 0
    assert report["longest_offgrid_run"] == 0
    assert report["longest_gap_bars"] == pytest.approx(0.25)


def test_warns_when_tempo_following_stops_early(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    period = 60 / 120
    beats = [manifest.downbeat_time + i * period for i in range(200)]
    # From beat 100 on, the tracker follows the off-beats.
    manifest.beat_times = beats[:100] + [t + period / 2 for t in beats[100:]]
    _result, invocation = run_export_logic(manifest, config)
    (warning,) = [w for w in invocation.warnings if "Tempo map follows" in w]
    # Beat 99 at source 5.5 + 49.5 s -> project 1.0 + 54.5 = 55.5 s
    assert "Tempo map follows the song only up to 0:55" in warning
    assert "--constant-tempo" in warning
    report = json.loads((config.reports_dir / "logic_export.json").read_text())
    assert report["longest_offgrid_run"] == 9


def test_warns_about_long_beat_gap(tmp_path):
    manifest, config = make_processed_song(tmp_path)
    period = 60 / 120
    beats = [manifest.downbeat_time + i * period for i in range(200)]
    manifest.beat_times = beats[:40] + beats[104:]  # 64 beats (16 bars) without drums
    _result, invocation = run_export_logic(manifest, config)
    (warning,) = [w for w in invocation.warnings if "No beats detected" in w]
    # gap starts at beat 39: source 5.5 + 19.5 s -> project 1.0 + 24.5 = 25.5 s
    assert warning.startswith("No beats detected for 16 bars around 0:25")
    assert "interpolated" in warning


def test_no_coverage_fields_for_constant_tempo(tmp_path):
    manifest, config = _ramp_song(tmp_path)
    config.tempo_map = False
    run_export_logic(manifest, config)
    report = json.loads((config.reports_dir / "logic_export.json").read_text())
    assert report["followed_until_s"] is None
