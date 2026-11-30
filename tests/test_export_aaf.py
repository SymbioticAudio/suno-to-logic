"""Tests for the AAF (audio) + Standard MIDI File fallback export."""

from __future__ import annotations

from pathlib import Path

import mido
import numpy as np
import pytest
import soundfile as sf

from suno_to_logic.features.export_aaf import write_aaf, write_logic_midi
from suno_to_logic.features.export_logicx import AudioTrackSpec, MidiTrackSpec, SessionSpec

SR = 48000


def _sine_wav(path: Path, freq: float = 440.0, seconds: float = 0.25, channels: int = 2) -> Path:
    t = np.arange(int(SR * seconds)) / SR
    data = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sf.write(path, np.column_stack([data] * channels), SR, subtype="FLOAT")
    return path


def _spec(tmp_path: Path) -> SessionSpec:
    src = tmp_path / "src"
    src.mkdir()
    return SessionSpec(
        bpm=120,
        sample_rate=SR,
        audio=[
            AudioTrackSpec(name="Vocals", wav=_sine_wav(src / "vocals.wav", 440.0), tick=1920),
            AudioTrackSpec(name="Bass", wav=_sine_wav(src / "bass.wav", 110.0, channels=1), tick=1920),
        ],
        midi=[
            MidiTrackSpec(name="MIDI Bass", notes=[(960, 43, 100, 960), (1920, 45, 90, 960)], tick=1920),
            MidiTrackSpec(name="MIDI Drums", notes=[], tick=1920),
        ],
        markers=[(0, "Intro"), (15360, "Verse")],
    )


def _clip_start(slot) -> tuple[int, object]:
    """(start in edit units, the first SourceClip) of a composition slot's sequence."""
    pos = 0
    for comp in slot.segment.components:
        if type(comp).__name__ == "SourceClip":
            return pos, comp
        pos += comp.length
    raise AssertionError("no SourceClip in slot")


def test_aaf_round_trip(tmp_path):
    aaf2 = pytest.importorskip("aaf2")
    spec = _spec(tmp_path)  # Vocals stereo, Bass mono
    out_dir = tmp_path / "processed"
    out_dir.mkdir()
    out = out_dir / "My Song.aaf"

    assert write_aaf(spec, out) == out
    assert not (out_dir / "stems_pcm24").exists()
    assert sorted(p.name for p in out_dir.iterdir()) == ["My Song.aaf"]

    with aaf2.open(str(out), "r") as f:
        # Essence is embedded, one stream per stem.
        assert len(list(f.content.essencedata)) == 2
        (comp,) = list(f.content.compositionmobs())
        slots = [s for s in comp.slots if s.media_kind == "Sound"]
        assert len(slots) == 2
        assert [s.name for s in slots] == ["Vocals", "Bass"]
        for slot, name, channels in zip(slots, ["Vocals", "Bass"], [2, 1]):
            assert slot.edit_rate == SR
            start, clip = _clip_start(slot)
            assert start == 48000  # tick 1920 @ 120 BPM, 48 kHz = 1 s
            assert clip.length == int(SR * 0.25)
            assert slot.segment.length == 48000 + clip.length
            master = clip.mob
            assert master.name == name
            source = master.slot_at(clip.slot_id).segment.mob
            desc = source.descriptor
            assert type(desc).__name__ == "PCMDescriptor"
            assert desc["Channels"].value == channels
            assert desc["QuantizationBits"].value == 24
            assert desc["SampleRate"].value == SR


def test_aaf_refuses_existing(tmp_path):
    pytest.importorskip("aaf2")
    out = tmp_path / "song.aaf"
    out.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        write_aaf(_spec(tmp_path), out)
    assert out.read_bytes() == b"old"


def test_logic_midi(tmp_path):
    spec = _spec(tmp_path)
    out = tmp_path / "My Song (Logic).mid"

    assert write_logic_midi(spec, out) == out

    mid = mido.MidiFile(str(out))
    assert mid.type == 1
    assert mid.ticks_per_beat == 960
    assert len(mid.tracks) == 3
    assert [m.name for m in mid.tracks[0] if m.type == "track_name"] == []

    def absolute(track):
        t = 0
        for msg in track:
            t += msg.time
            yield t, msg

    meta = list(absolute(mid.tracks[0]))
    (tempo,) = [m for _, m in meta if m.type == "set_tempo"]
    assert tempo.tempo == 500000
    (ts,) = [m for _, m in meta if m.type == "time_signature"]
    assert (ts.numerator, ts.denominator) == (4, 4)
    assert [(t, m.text) for t, m in meta if m.type == "marker"] == [(0, "Intro"), (15360, "Verse")]

    bass, drums = mid.tracks[1], mid.tracks[2]
    assert [m.name for m in bass if m.type == "track_name"] == ["MIDI Bass"]
    assert [m.name for m in drums if m.type == "track_name"] == ["MIDI Drums"]
    ons = [(t, m.note, m.velocity) for t, m in absolute(bass) if m.type == "note_on" and m.velocity > 0]
    assert ons == [(1920 + 960, 43, 100), (1920 + 1920, 45, 90)]
    offs = [(t, m.note) for t, m in absolute(bass)
            if m.type == "note_off" or (m.type == "note_on" and m.velocity == 0)]
    assert offs == [(1920 + 1920, 43), (1920 + 2880, 45)]
    assert not [m for m in drums if m.type in ("note_on", "note_off")]


def test_logic_midi_names_conductor_track(tmp_path):
    out = write_logic_midi(_spec(tmp_path), tmp_path / "s.mid", title="My Song")
    conductor = mido.MidiFile(str(out)).tracks[0]
    assert [m.name for m in conductor if m.type == "track_name"] == ["My Song"]


def test_logic_midi_refuses_existing(tmp_path):
    out = tmp_path / "song (Logic).mid"
    out.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        write_logic_midi(_spec(tmp_path), out)
    assert out.read_bytes() == b"old"


# --- Tempo map ---

from suno_to_logic.tempo_map import TempoMap  # noqa: E402

RAMP = TempoMap([(0, 120.0), (3840, 150.0), (7680, 140.0)])


def _ramp_spec(tmp_path: Path) -> SessionSpec:
    spec = _spec(tmp_path)
    spec.tempo_map = RAMP
    for t in spec.audio + spec.midi:
        t.tick = 4800  # 2 s at 120, then 960 ticks at 150 = 2.4 s
    return spec


def test_logic_midi_tempo_per_map_point(tmp_path):
    out = write_logic_midi(_ramp_spec(tmp_path), tmp_path / "ramp.mid")
    t, tempos = 0, []
    for msg in mido.MidiFile(str(out)).tracks[0]:
        t += msg.time
        if msg.type == "set_tempo":
            tempos.append((t, round(mido.tempo2bpm(msg.tempo), 2)))
    assert tempos == [(0, 120.0), (3840, 150.0), (7680, 140.0)]


def test_aaf_clip_start_follows_tempo_map(tmp_path):
    aaf2 = pytest.importorskip("aaf2")
    out = write_aaf(_ramp_spec(tmp_path), tmp_path / "ramp.aaf")
    with aaf2.open(str(out), "r") as f:
        (comp,) = list(f.content.compositionmobs())
        for slot in [s for s in comp.slots if s.media_kind == "Sound"]:
            start, _clip = _clip_start(slot)
            assert start == round(RAMP.ticks_to_seconds(4800) * SR) == round(2.4 * SR)
