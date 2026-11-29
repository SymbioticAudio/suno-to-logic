"""Fallback export: an AAF of the audio stems plus a Standard MIDI File.

For Logic versions that reject the native `.logicx` writer. Logic imports AAF as
audio only, so tempo, meter, markers and MIDI regions travel in the MIDI file;
import the MIDI first (it sets the tempo), then the AAF.

`pyaaf2` is an optional extra (`--extra aaf`) and is imported lazily.

Each stem is one composition track whose clip references channel 1 of the
linked (stereo, interleaved) PCM24 WAV. Importers that follow the locator get
the whole file; a strict AAF reader would see only the first channel.
"""

from __future__ import annotations

from pathlib import Path

import mido
import soundfile as sf

from ..logic_timeline import PPQ
from .export_logicx import SessionSpec, to_pcm24

PCM24_DIR_NAME = "stems_pcm24"


def ticks_to_samples(tick: int, bpm: float, sample_rate: int) -> int:
    return round(tick / PPQ * 60 / bpm * sample_rate)


def _unique_names(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
        out.append(n if seen[n] == 1 else f"{n} {seen[n]}")
    return out


def _wav_metadata(path: Path) -> dict:
    """The subset of `ffprobe -show_format -show_streams` that pyaaf2's WAV linker reads."""
    info = sf.info(path)
    return {
        "format": {"filename": str(path), "format_name": "wav"},
        "streams": [{
            "codec_type": "audio",
            "sample_rate": str(info.samplerate),
            "duration_ts": info.frames,
            "channels": info.channels,
        }],
    }


def _fix_sequence_lengths(mob) -> None:
    """pyaaf2 leaves Sequence.length at 0 when components are appended; set it."""
    for slot in mob.slots:
        seg = slot.segment
        if type(seg).__name__ == "Sequence":
            seg.length = sum(c.length for c in seg.components)


def write_aaf(spec: SessionSpec, out_path: Path) -> Path:
    """One composition with one sound track per `spec.audio`, essence linked to
    24-bit PCM copies in `<out_path.parent>/stems_pcm24/`."""
    try:
        import aaf2
    except ImportError as e:  # pragma: no cover - exercised only without the extra
        raise RuntimeError(
            "AAF export needs pyaaf2; install it with `uv sync --extra aaf`"
        ) from e

    out_path = Path(out_path)
    if out_path.exists() or out_path.is_symlink():
        raise FileExistsError(f"refusing to overwrite {out_path}")
    pcm_dir = out_path.parent / PCM24_DIR_NAME
    pcm_dir.mkdir(parents=True, exist_ok=True)

    names = _unique_names([a.name for a in spec.audio])
    wavs = [
        to_pcm24(a.wav, pcm_dir / f"{name}.wav", spec.sample_rate).resolve()
        for a, name in zip(spec.audio, names)
    ]

    try:
        with aaf2.open(str(out_path), "w") as f:
            comp = f.create.CompositionMob(out_path.stem)
            f.content.mobs.append(comp)
            for a, name, wav in zip(spec.audio, names, wavs):
                linked = f.content.link_external_wav(_wav_metadata(wav))
                if linked is None:
                    raise RuntimeError(f"pyaaf2 could not link {wav}")
                for mob in linked:
                    _fix_sequence_lengths(mob)
                master = linked[0]
                master.name = name
                start = ticks_to_samples(a.tick, spec.bpm, spec.sample_rate)

                slot = comp.create_sound_slot(edit_rate=spec.sample_rate)
                slot.name = name
                # Channel 1 of the linked file; see the stereo note in the module docstring.
                clip = master.create_source_clip(slot_id=1, media_kind="sound")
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


def write_logic_midi(spec: SessionSpec, out_path: Path) -> Path:
    """Type-1 SMF at 960 PPQ: conductor track (tempo, 4/4, markers) + one named
    track per `spec.midi`, notes at `region tick + note tick`."""
    out_path = Path(out_path)
    if out_path.exists() or out_path.is_symlink():
        raise FileExistsError(f"refusing to overwrite {out_path}")

    mid = mido.MidiFile(type=1, ticks_per_beat=PPQ)

    conductor = [
        (0, 0, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(spec.bpm))),
        (0, 0, mido.MetaMessage("time_signature", numerator=4, denominator=4)),
    ]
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
