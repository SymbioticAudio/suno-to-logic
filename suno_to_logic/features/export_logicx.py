"""Write a native Logic Pro `.logicx` session via the `logicx` library."""

from __future__ import annotations

import plistlib
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import logicx
import numpy as np
import pretty_midi
import soundfile as sf
from logicx import ProjectData

from ..logic_timeline import BAR_TICKS, PPQ, seconds_to_ticks

Note = tuple[int, int, int, int]  # (tick, pitch, velocity, length) @ 960 PPQ

SUPPORTED_SAMPLE_RATES = (44100, 48000)  # the rates logicx/Logic are validated at


@dataclass
class AudioTrackSpec:
    name: str
    wav: Path
    tick: int


@dataclass
class MidiTrackSpec:
    name: str
    notes: list[Note]
    tick: int


@dataclass
class SessionSpec:
    bpm: float
    sample_rate: int
    audio: list[AudioTrackSpec]
    midi: list[MidiTrackSpec]
    markers: list[tuple[int, str]]


def to_pcm24(src: Path, dst: Path, sample_rate: int) -> Path:
    """Write `src` as a 24-bit PCM WAV at `sample_rate` (logicx reads PCM only)."""
    if sf.info(src).samplerate != sample_rate:
        if shutil.which("ffmpeg") is None:
            raise RuntimeError("ffmpeg not found on PATH — required to resample audio")
        proc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-ar", str(sample_rate), "-c:a", "pcm_s24le", str(dst)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg resample failed: {proc.stderr.strip()}")
        return dst
    data, sr = sf.read(src, always_2d=True)
    sf.write(dst, data, sr, subtype="PCM_24")
    return dst


def midi_notes_from_file(path: Path, bpm: float, region_tick: int) -> list[Note]:
    """All instruments' notes as region-relative ticks.

    MIDI time 0 corresponds to sample 0 of the trimmed audio, which is where the
    region starts, so note times map to region-relative ticks directly and
    `region_tick` does not shift them.
    """
    pm = pretty_midi.PrettyMIDI(str(path))
    notes = []
    for inst in pm.instruments:
        for n in inst.notes:
            start = seconds_to_ticks(n.start, bpm)
            length = max(1, seconds_to_ticks(n.end, bpm) - start)
            notes.append((start, n.pitch, n.velocity, length))
    return sorted(notes)


def _project_data_path(bundle: Path) -> Path:
    return bundle / "Alternatives" / "000" / "ProjectData"


def build_logicx(spec: SessionSpec, out_bundle: Path, *, lossless: bool = False) -> Path:
    out_bundle = Path(out_bundle)
    if out_bundle.exists():
        raise FileExistsError(f"refusing to overwrite {out_bundle}")
    if spec.sample_rate not in SUPPORTED_SAMPLE_RATES:
        raise ValueError(
            f"unsupported sample rate {spec.sample_rate}; use one of {SUPPORTED_SAMPLE_RATES}"
        )

    try:
        with tempfile.TemporaryDirectory(prefix="suno-to-logic-") as tmp_dir:
            tmp = Path(tmp_dir)
            wavs = []
            for i, a in enumerate(spec.audio):
                # The region takes the wav's stem as its name; a subdir per track keeps
                # same-named tracks from clobbering each other.
                (tmp / str(i)).mkdir()
                wavs.append(to_pcm24(a.wav, tmp / str(i) / f"{a.name}.wav", spec.sample_rate))
            logicx.synthesize_av_region_bundle(
                None, out_bundle,
                instruments=len(spec.midi),
                audio=len(spec.audio),
                audio_regions=[(i + 1, wav, a.tick) for i, (a, wav) in enumerate(zip(spec.audio, wavs))],
                midi_regions=[(i + 1, m.notes, m.tick, m.name) for i, m in enumerate(spec.midi)],
                inst_names=[m.name for m in spec.midi],
                audio_names=[a.name for a in spec.audio],
                drummer=False,
                verbose=False,
            )
        _apply_session_maps(spec, out_bundle)
        if lossless:
            logicx.convert_bundle_to_alac(out_bundle, verbose=False)
    except BaseException:
        shutil.rmtree(out_bundle, ignore_errors=True)
        raise
    return out_bundle


def _apply_session_maps(spec: SessionSpec, bundle: Path) -> None:
    pd_path = _project_data_path(bundle)
    pd = ProjectData.parse(pd_path.read_bytes())
    pd.set_tempo(spec.bpm)
    pd.set_meter_map([(0, 4, 4)])
    if spec.markers:
        pd.set_markers(spec.markers)
    pd_path.write_bytes(pd.serialize())

    md_path = bundle / "Alternatives" / "000" / "MetaData.plist"
    md = plistlib.loads(md_path.read_bytes())
    md["BeatsPerMinute"] = float(spec.bpm)
    md_path.write_bytes(plistlib.dumps(md, fmt=plistlib.FMT_BINARY))


def read_back(bundle: Path) -> dict:
    return logicx.session_model(ProjectData.parse(_project_data_path(Path(bundle)).read_bytes()))


SMOKE_BUNDLE_NAME = "suno-to-logic smoke.logicx"


def build_smoke(out_dir: Path) -> Path:
    """A 4-bar 120 BPM click + matching quarter-note MIDI, for checking Logic opens it."""
    bpm, sr, beats = 120, 48000, 16
    samples_per_beat = int(sr * 60 / bpm)
    click_len = int(sr * 0.03)
    t = np.arange(click_len) / sr
    click = (0.8 * np.sin(2 * np.pi * 1000 * t) * np.exp(-t * 150)).astype(np.float32)
    mono = np.zeros(samples_per_beat * beats, dtype=np.float32)
    for b in range(beats):
        mono[b * samples_per_beat:b * samples_per_beat + click_len] = click

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="suno-to-logic-smoke-") as tmp:
        wav = Path(tmp) / "click.wav"
        sf.write(wav, np.column_stack([mono, mono]), sr, subtype="PCM_24")
        spec = SessionSpec(
            bpm=bpm,
            sample_rate=sr,
            audio=[AudioTrackSpec(name="Smoke Audio", wav=wav, tick=0)],
            midi=[MidiTrackSpec(
                name="Smoke MIDI",
                notes=[(b * PPQ, 60, 100, PPQ) for b in range(beats)],
                tick=0,
            )],
            markers=[(0, "Start"), (2 * BAR_TICKS, "Bar 3")],
        )
        return build_logicx(spec, out_dir / SMOKE_BUNDLE_NAME)
