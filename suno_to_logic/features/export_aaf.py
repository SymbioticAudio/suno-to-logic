"""Fallback export: an AAF of the audio stems plus a Standard MIDI File.

For Logic versions that reject the native `.logicx` writer. Logic imports AAF as
audio only, so tempo, meter, markers and MIDI regions travel in the MIDI file;
import the MIDI first (it sets the tempo), then the AAF.

`pyaaf2` is an optional extra (`--extra aaf`) and is imported lazily.

The AAF is self-contained: each stem's audio is embedded as 24-bit PCM (all
channels in one essence), so the file is roughly the size of the PCM24 stems
and can be copied to another machine on its own.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import mido

from ..logic_timeline import PPQ
from ..tempo_map import TempoMap, as_tempo_map
from .export_logicx import SessionSpec, to_pcm24


def ticks_to_samples(tick: int, tempo: TempoMap | float, sample_rate: int) -> int:
    """Sample position of `tick` on the project timeline (through the tempo map)."""
    return round(as_tempo_map(tempo).ticks_to_seconds(tick) * sample_rate)


def write_aaf(spec: SessionSpec, out_path: Path) -> Path:
    """One composition with one sound track per `spec.audio`, each referencing
    a MasterMob whose 24-bit PCM essence is embedded in the AAF."""
    try:
        import aaf2
    except ImportError as e:  # pragma: no cover - exercised only without the extra
        raise RuntimeError(
            "AAF export needs pyaaf2; install it with `uv sync --extra aaf`"
        ) from e

    out_path = Path(out_path)
    if out_path.exists() or out_path.is_symlink():
        raise FileExistsError(f"refusing to overwrite {out_path}")

    try:
        with tempfile.TemporaryDirectory(prefix="suno-to-logic-aaf-") as tmp_dir, \
                aaf2.open(str(out_path), "w") as f:
            comp = f.create.CompositionMob(out_path.stem)
            f.content.mobs.append(comp)
            for i, a in enumerate(spec.audio):
                # Index-based temp names: track names may contain "/" or differ only by case.
                wav = to_pcm24(a.wav, Path(tmp_dir) / f"{i:02d}.wav", spec.sample_rate)
                master = f.create.MasterMob(a.name)
                f.content.mobs.append(master)
                master_slot = master.import_audio_essence(str(wav), spec.sample_rate)

                start = ticks_to_samples(a.tick, spec.tempo_map, spec.sample_rate)
                slot = comp.create_sound_slot(edit_rate=spec.sample_rate)
                slot.name = a.name
                clip = master.create_source_clip(slot_id=master_slot.slot_id, media_kind="sound")
                if start > 0:
                    slot.segment.components.append(f.create.Filler("sound", start))
                slot.segment.components.append(clip)
                slot.segment.length = start + clip.length
    except BaseException:
        out_path.unlink(missing_ok=True)
        raise
    return out_path


def _absolute_to_delta(events: list[tuple[int, int, mido.Message]]) -> list[mido.Message]:
    """`(tick, order, msg)` events -> delta-timed messages (stable on ties)."""
    out, last = [], 0
    for tick, _order, msg in sorted(events, key=lambda e: (e[0], e[1])):
        out.append(msg.copy(time=tick - last))
        last = tick
    return out


def write_logic_midi(spec: SessionSpec, out_path: Path, title: str = "") -> Path:
    """Type-1 SMF at 960 PPQ: conductor track (named `title`; a tempo per tempo-map point,
    4/4, markers) + one named
    track per `spec.midi`, notes at `region tick + note tick`."""
    out_path = Path(out_path)
    if out_path.exists() or out_path.is_symlink():
        raise FileExistsError(f"refusing to overwrite {out_path}")

    mid = mido.MidiFile(type=1, ticks_per_beat=PPQ)

    conductor = [(0, 0, mido.MetaMessage("track_name", name=title))] if title else []
    conductor += [
        (tick, 0, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm)))
        for tick, bpm in spec.tempo_map.points
    ]
    conductor.append((0, 0, mido.MetaMessage("time_signature", numerator=4, denominator=4)))
    conductor += [(tick, 1, mido.MetaMessage("marker", text=name)) for tick, name in spec.markers]
    mid.tracks.append(mido.MidiTrack(_absolute_to_delta(conductor)))

    for m in spec.midi:
        events = []
        for note_tick, pitch, vel, length in m.notes:
            on = m.tick + note_tick
            # note_off sorts before note_on at the same tick so repeated pitches retrigger.
            events.append((on, 1, mido.Message("note_on", note=pitch, velocity=max(1, min(127, vel)))))
            events.append((on + length, 0, mido.Message("note_off", note=pitch, velocity=0)))
        track = mido.MidiTrack([mido.MetaMessage("track_name", name=m.name)])
        track.extend(_absolute_to_delta(events))
        mid.tracks.append(track)

    try:
        mid.save(str(out_path))
    except BaseException:
        out_path.unlink(missing_ok=True)
        raise
    return out_path
