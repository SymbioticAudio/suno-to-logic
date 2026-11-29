"""Tests for the native .logicx session writer (read-back via logicx.session_model)."""

from __future__ import annotations

import plistlib
from pathlib import Path

import numpy as np
import pretty_midi
import pytest
import soundfile as sf

from logicx import ProjectData

from suno_to_logic.features.export_logicx import (
    AudioTrackSpec,
    MidiTrackSpec,
    SessionSpec,
    build_logicx,
    midi_notes_from_file,
    read_back,
    to_pcm24,
)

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

    assert midi_notes_from_file(path, bpm=120, region_tick=1920) == [(960, 60, 100, 480)]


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

    notes = midi_notes_from_file(path, bpm=120, region_tick=0)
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


def test_to_pcm24_without_ffmpeg(tmp_path, monkeypatch):
    src = tmp_path / "a44.wav"
    sf.write(src, np.zeros((441, 2), dtype=np.float32), 44100, subtype="FLOAT")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(RuntimeError, match="ffmpeg not found on PATH"):
        to_pcm24(src, tmp_path / "out.wav", SR)
