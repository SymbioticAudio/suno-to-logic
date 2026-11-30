"""Write a native Logic Pro `.logicx` session via the `logicx` library."""

from __future__ import annotations

import json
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

from ..config import SunoPrepConfig
from ..logic_timeline import (
    BAR_TICKS,
    PPQ,
    Placement,
    audio_track_name,
    compute_placement,
    dedupe_track_names,
    logic_track_layout,
    midi_track_name,
    output_bundle_name,
    section_markers,
    select_midi_variant,
)
from ..models import (
    FeatureInvocation,
    LogicExportResult,
    ProcessingManifest,
    Section,
    SectionDetectionResult,
)
from ..reporting import write_json_report
from ..tempo_map import (
    TempoMap,
    TempoMapReport,
    as_tempo_map,
    build_tempo_map,
    grid_error_ms,
    tempo_map_report,
)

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
    """A Logic session. `tempo_map` is the authoritative tempo; `bpm` is its first
    tempo (given only `bpm`, the map is that constant tempo)."""

    bpm: float
    sample_rate: int
    audio: list[AudioTrackSpec]
    midi: list[MidiTrackSpec]
    markers: list[tuple[int, str]]
    tempo_map: TempoMap | None = None

    def __post_init__(self) -> None:
        if self.tempo_map is None:
            self.tempo_map = TempoMap.constant(self.bpm)
        self.bpm = self.tempo_map.first_bpm


def to_pcm24(src: Path, dst: Path, sample_rate: int) -> Path:
    """Write `src` as a 24-bit PCM WAV at `sample_rate` (logicx reads PCM only).

    Resampling goes through ffmpeg into a temporary float file; the final file is
    always written by soundfile, which emits a plain PCM fmt chunk (format tag 1)
    rather than ffmpeg's WAVE_FORMAT_EXTENSIBLE, which stdlib `wave` can't read
    before Python 3.12.
    """
    if sf.info(src).samplerate == sample_rate:
        data, sr = sf.read(src, always_2d=True)
        sf.write(dst, data, sr, subtype="PCM_24")
        return dst
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg not found on PATH — required to resample audio")
    with tempfile.TemporaryDirectory(prefix="suno-to-logic-rs-") as tmp:
        resampled = Path(tmp) / "resampled.wav"
        proc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-ar", str(sample_rate), "-c:a", "pcm_f32le", str(resampled)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg resample failed: {proc.stderr.strip()}")
        data, sr = sf.read(resampled, always_2d=True)
    sf.write(dst, data, sr, subtype="PCM_24")
    return dst


def midi_notes_from_file(
    path: Path, tempo: TempoMap | float, region_tick: int = 0
) -> list[Note]:
    """All instruments' notes as ticks relative to a region at `region_tick`.

    MIDI time 0 corresponds to sample 0 of the trimmed audio, which is where the
    region starts. Note times go through the tempo map on the project timeline and
    back to region-relative ticks, so they stay right across tempo changes.
    """
    tempo_map = as_tempo_map(tempo)
    region_s = tempo_map.ticks_to_seconds(region_tick)
    pm = pretty_midi.PrettyMIDI(str(path))
    notes = []
    for inst in pm.instruments:
        for n in inst.notes:
            start = tempo_map.seconds_to_ticks(region_s + n.start)
            end = tempo_map.seconds_to_ticks(region_s + n.end)
            notes.append((start - region_tick, n.pitch, n.velocity, max(1, end - start)))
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
            # The embedded mixed base already holds one instrument and one audio track,
            # and logicx's 1-based region ordinals count them. Use each base track as our
            # first track of its kind and synthesize only the rest, so ordinal i is the
            # track we name i. A kind with no parts leaves its base track empty (logicx
            # can't delete tracks); `leftover_base_track_warnings` reports that.
            logicx.synthesize_av_region_bundle(
                None, out_bundle,
                instruments=max(0, len(spec.midi) - BASE_INSTRUMENT_TRACKS),
                audio=max(0, len(spec.audio) - BASE_AUDIO_TRACKS),
                audio_regions=[(i + 1, wav, a.tick) for i, (a, wav) in enumerate(zip(spec.audio, wavs))],
                midi_regions=[(i + 1, m.notes, m.tick, m.name) for i, m in enumerate(spec.midi)],
                inst_names=[m.name for m in spec.midi[BASE_INSTRUMENT_TRACKS:]],
                audio_names=[a.name for a in spec.audio[BASE_AUDIO_TRACKS:]],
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


# The embedded mixed base's own tracks: channel slot 1 is "Inst 1", slot 2 "Audio 1"
# (`set_track_name` addresses a channel as KART_BASE_CHAN + (slot - 1) * 0x40000).
BASE_INSTRUMENT_TRACKS = 1
BASE_AUDIO_TRACKS = 1
_BASE_INST_SLOT = 1
_BASE_AUDIO_SLOT = 2


def _name_base_tracks(spec: SessionSpec, pd: ProjectData) -> None:
    """Give the base's own tracks the names of the first MIDI / audio part they carry."""
    if spec.midi:
        logicx.projectdata.set_track_name(pd, _BASE_INST_SLOT, spec.midi[0].name)
    if spec.audio:
        logicx.projectdata.set_track_name(pd, _BASE_AUDIO_SLOT, spec.audio[0].name)


def leftover_base_track_warnings(spec: SessionSpec) -> list[str]:
    """The base track a build leaves empty when it has no part of that kind."""
    out = []
    if not spec.midi:
        out.append("No MIDI parts: Logic project keeps an empty instrument track 'Inst 1' "
                   "(the writer cannot delete tracks)")
    if not spec.audio:
        out.append("No audio stems: Logic project keeps an empty audio track 'Audio 1' "
                   "(the writer cannot delete tracks)")
    return out


def _apply_session_maps(spec: SessionSpec, bundle: Path) -> None:
    pd_path = _project_data_path(bundle)
    pd = ProjectData.parse(pd_path.read_bytes())
    pd.set_tempo(spec.bpm)
    if len(spec.tempo_map.points) > 1:
        pd.set_tempo_map(spec.tempo_map.points, ppq=PPQ)
    pd.set_meter_map([(0, 4, 4)])
    _name_base_tracks(spec, pd)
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


# --- Processed song -> Logic project ---

DEFAULT_SAMPLE_RATE = 48000


MIDI_VARIANT_FEATURES = ("repair_midi", "requantize_midi")


def _run_outputs(manifest: ProcessingManifest, features: tuple[str, ...]) -> set[Path]:
    """Output files that this run's invocations of `features` wrote."""
    return {
        Path(p)
        for inv in manifest.features_invoked
        if inv.feature in features
        for p in inv.output_files
    }


def load_sections(config: SunoPrepConfig, manifest: ProcessingManifest) -> list[Section]:
    """Sections from `reports/sections.json` if this run detected sections, else none.

    A sections.json left over from an earlier run is ignored.
    """
    if not any(inv.feature == "detect_sections" for inv in manifest.features_invoked):
        return []
    path = config.reports_dir / "sections.json"
    if not path.exists():
        return []
    return SectionDetectionResult.model_validate_json(path.read_text()).sections


def _export_sample_rate(manifest: ProcessingManifest) -> int:
    if manifest.target_sr in SUPPORTED_SAMPLE_RATES:
        return manifest.target_sr
    return DEFAULT_SAMPLE_RATE


def follows_song_tempo(manifest: ProcessingManifest, config: SunoPrepConfig) -> bool:
    """A tempo map unless turned off, or the BPM was set by hand / snapped."""
    return config.tempo_map and not manifest.constant_tempo


def session_timing(
    manifest: ProcessingManifest, config: SunoPrepConfig
) -> tuple[TempoMap, Placement]:
    """The session's tempo map and region placement."""
    if manifest.bpm is None:
        raise ValueError("no BPM in manifest; cannot place regions on the bar grid")
    offset = manifest.offset_seconds or 0.0
    if follows_song_tempo(manifest, config):
        return build_tempo_map(
            manifest.beat_times, manifest.downbeat_time, offset, bpm=manifest.bpm
        )
    return TempoMap.constant(manifest.bpm), compute_placement(
        manifest.downbeat_time, offset, manifest.bpm
    )


def build_session_spec(
    manifest: ProcessingManifest, config: SunoPrepConfig, sections: list[Section]
) -> SessionSpec:
    tempo_map, placement = session_timing(manifest, config)
    offset = manifest.offset_seconds or 0.0
    tick = placement.region_tick

    # Generated stems only fill stem types the originals don't already cover. The
    # pipeline trims them by the same offset as the originals, so they share `tick`.
    files = list(manifest.stems)
    present = {f.stem_type for f in files}
    for g in manifest.generated_stems:
        if g.stem_type not in present:
            files.append(g)
            present.add(g.stem_type)

    produced = _run_outputs(manifest, MIDI_VARIANT_FEATURES)
    # The .logicx writer's rows are: MIDI 1, audio 1, the other MIDI tracks, then the
    # other audio tracks; `logic_track_layout` makes rows 1-2 a matching pair.
    midi_files, audio_files = logic_track_layout(files, manifest.midi_files)
    # De-duplicate names across the session.
    names = dedupe_track_names(
        [midi_track_name(f.stem_type, f.source_name) for f in midi_files]
        + [audio_track_name(f.stem_type, f.source_name) for f in audio_files]
    )
    midi_names, audio_names = names[:len(midi_files)], names[len(midi_files):]
    return SessionSpec(
        bpm=tempo_map.first_bpm,
        tempo_map=tempo_map,
        sample_rate=_export_sample_rate(manifest),
        audio=[
            AudioTrackSpec(name=name, wav=f.output_path, tick=tick)
            for name, f in zip(audio_names, audio_files)
        ],
        midi=[
            MidiTrackSpec(
                name=name,
                notes=midi_notes_from_file(
                    select_midi_variant(f.output_path, produced), tempo_map, tick
                ),
                tick=tick,
            )
            for name, f in zip(midi_names, midi_files)
        ],
        markers=section_markers(sections, offset, placement, tempo_map),
    )


EXPORT_FORMATS = ("logicx", "aaf")


def export_targets(song_title: str, config: SunoPrepConfig) -> list[Path]:
    """The files/bundle an export of `song_title` would write, primary output first."""
    out_dir = config.resolved_output_dir
    if config.export_format == "aaf":
        return [
            out_dir / output_bundle_name(song_title, ".aaf"),
            out_dir / output_bundle_name(song_title, " (Logic).mid"),
        ]
    return [out_dir / output_bundle_name(song_title, ".logicx")]


class ExportTargetExistsError(FileExistsError):
    """An export target already exists and --force was not given."""


def check_export_targets(song_title: str, config: SunoPrepConfig) -> None:
    """Pre-flight for `process --export-logic`: refuse early, before any processing,
    if an export target already exists and --force wasn't given."""
    if config.force:
        return
    existing = [p for p in export_targets(song_title, config) if p.exists() or p.is_symlink()]
    if existing:
        names = ", ".join(str(p) for p in existing)
        raise ExportTargetExistsError(
            f"{names} already exists; pass --force to overwrite it"
        )


def _clear_existing_bundle(bundle: Path, config: SunoPrepConfig) -> None:
    """Make way for `bundle`: refuse without --force, and only ever delete our own bundles."""
    if not (bundle.exists() or bundle.is_symlink()):
        return
    if not config.force:
        raise FileExistsError(f"{bundle} already exists; pass --force to overwrite it")
    out_root = config.resolved_output_dir.resolve()
    resolved = bundle.resolve()
    if (
        bundle.is_symlink()
        or not bundle.is_dir()
        or not resolved.name.endswith(".logicx")
        or not resolved.is_relative_to(out_root)
    ):
        raise FileExistsError(
            f"refusing to remove {bundle}: not a .logicx bundle inside {out_root}"
        )
    shutil.rmtree(bundle)


def _clear_existing_files(paths: list[Path], config: SunoPrepConfig) -> None:
    """AAF-path counterpart of `_clear_existing_bundle`: refuse without --force
    if any output exists; with --force, remove them (regular files/links only)."""
    existing = [p for p in paths if p.exists() or p.is_symlink()]
    if not existing:
        return
    if not config.force:
        names = ", ".join(str(p) for p in existing)
        raise FileExistsError(f"{names} already exists; pass --force to overwrite")
    for p in existing:
        if p.is_dir() and not p.is_symlink():
            raise FileExistsError(f"refusing to remove {p}: it is a directory")
    for p in existing:
        p.unlink()


LONG_GAP_BARS = 8  # warn when the tempo map has no beats for longer than this


def _clock(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60}:{total % 60:02d}"


def _coverage_warnings(
    report: TempoMapReport, manifest: ProcessingManifest, tempo_map: TempoMap, placement: Placement
) -> list[str]:
    """Warnings about parts of the song the tempo map doesn't follow. Times are shown
    on the Logic timeline (project seconds)."""
    region_s = tempo_map.ticks_to_seconds(placement.region_tick)
    offset = manifest.offset_seconds or 0.0

    def project(source_s: float) -> str:
        return _clock(region_s + source_s - offset)

    warnings = []
    if report.stopped_early and report.followed_until_s is not None:
        warnings.append(
            f"Tempo map follows the song only up to {project(report.followed_until_s)}; "
            "later beats looked off-grid — check that part in Logic or use --constant-tempo"
        )
    if report.longest_gap_bars > LONG_GAP_BARS and report.longest_gap_at_s is not None:
        warnings.append(
            f"No beats detected for {round(report.longest_gap_bars)} bars around "
            f"{project(report.longest_gap_at_s)} (e.g. a drumless breakdown); "
            "the tempo there is interpolated"
        )
    return warnings


def _export_result(
    fmt: str,
    manifest: ProcessingManifest,
    config: SunoPrepConfig,
    spec: SessionSpec,
    placement: Placement,
    invocation: FeatureInvocation,
) -> LogicExportResult:
    tempo_map = spec.tempo_map
    bpm_min, bpm_max = tempo_map.bpm_range
    coverage = {}
    if follows_song_tempo(manifest, config) and manifest.beat_times:
        report = tempo_map_report(manifest.beat_times, manifest.downbeat_time)
        coverage = dict(
            followed_until_s=report.followed_until_s,
            beats_used=report.beats_used,
            beats_rejected=report.beats_rejected,
            longest_offgrid_run=report.longest_offgrid_run,
            longest_gap_bars=report.longest_gap_bars,
        )
        invocation.warnings += _coverage_warnings(report, manifest, tempo_map, placement)
    return LogicExportResult(
        format=fmt,
        audio_tracks=len(spec.audio),
        midi_tracks=len(spec.midi),
        markers=len(spec.markers),
        bpm_set=spec.bpm,
        downbeat_bar=placement.downbeat_bar,
        tempo_points=tempo_map.points,
        bpm_min=bpm_min,
        bpm_max=bpm_max,
        max_grid_error_ms=grid_error_ms(
            tempo_map, placement, manifest.beat_times,
            manifest.downbeat_time, manifest.offset_seconds or 0.0,
        ),
        **coverage,
    )


def bpm_summary(result: LogicExportResult) -> str:
    """`BPM=120.0`, or `BPM 132.7-134.6 (tempo map, 12 points)`."""
    if result.bpm_min is None or result.bpm_min == result.bpm_max:
        return f"BPM={result.bpm_set}"
    return (
        f"BPM {result.bpm_min}-{result.bpm_max} "
        f"(tempo map, {len(result.tempo_points)} points)"
    )


def _run_export_aaf(
    manifest: ProcessingManifest,
    config: SunoPrepConfig,
    spec: SessionSpec,
    placement: Placement,
    invocation: FeatureInvocation,
) -> tuple[LogicExportResult, FeatureInvocation]:
    from .export_aaf import write_aaf, write_logic_midi

    if config.lossless:
        invocation.warnings.append(
            "ALAC (--alac/lossless) does not apply to AAF export; writing 24-bit PCM WAVs"
        )
    aaf_path, midi_path = export_targets(manifest.song_title, config)
    result = _export_result("aaf", manifest, config, spec, placement, invocation)

    _clear_existing_files([aaf_path, midi_path], config)
    write_logic_midi(spec, midi_path, title=manifest.song_title)
    try:
        result.output_path = write_aaf(spec, aaf_path)
    except BaseException:
        midi_path.unlink(missing_ok=True)
        raise
    invocation.output_files += [aaf_path, midi_path]

    write_json_report(json.loads(result.model_dump_json()), "logic_export.json", config)
    invocation.output_files.append(config.reports_dir / "logic_export.json")

    invocation.recommendation = (
        f"Exported {result.audio_tracks} audio tracks -> {aaf_path.name} and "
        f"{result.midi_tracks} MIDI tracks + tempo/markers -> {midi_path.name}, "
        f"{bpm_summary(result)}, downbeat at bar {result.downbeat_bar}. "
        f"In Logic, import the MIDI file first, then the AAF."
    )
    return result, invocation


def run_export_logic(
    manifest: ProcessingManifest,
    config: SunoPrepConfig,
) -> tuple[LogicExportResult, FeatureInvocation]:
    """Entry point for export-logic feature."""
    invocation = FeatureInvocation(feature="export_logic", mode="apply")

    try:
        if config.export_format not in EXPORT_FORMATS:
            raise ValueError(f"unknown export format {config.export_format!r}")
        if manifest.bpm is None:
            raise ValueError("no BPM in manifest; cannot place regions on the bar grid")
        if manifest.target_sr not in SUPPORTED_SAMPLE_RATES:
            invocation.warnings.append(
                f"target sample rate {manifest.target_sr} is not supported by Logic export; "
                f"resampling to {DEFAULT_SAMPLE_RATE}"
            )

        if config.dry_run:
            # Processed files don't exist in a dry run, so don't build the spec.
            names = " + ".join(p.name for p in export_targets(manifest.song_title, config))
            invocation.recommendation = f"Would export {names} (dry run)"
            return LogicExportResult(format=config.export_format, bpm_set=manifest.bpm), invocation

        spec = build_session_spec(manifest, config, load_sections(config, manifest))
        _tempo_map, placement = session_timing(manifest, config)
        if config.export_format == "aaf":
            return _run_export_aaf(manifest, config, spec, placement, invocation)

        (bundle,) = export_targets(manifest.song_title, config)
        result = _export_result("logicx", manifest, config, spec, placement, invocation)

        _clear_existing_bundle(bundle, config)
        result.output_path = build_logicx(spec, bundle, lossless=config.lossless)
        invocation.warnings += leftover_base_track_warnings(spec)
        invocation.output_files.append(result.output_path)

        write_json_report(json.loads(result.model_dump_json()), "logic_export.json", config)
        invocation.output_files.append(config.reports_dir / "logic_export.json")

        invocation.recommendation = (
            f"Exported {result.audio_tracks} audio + {result.midi_tracks} MIDI tracks, "
            f"{bpm_summary(result)}, downbeat at bar {result.downbeat_bar} "
            f"-> {result.output_path.name}"
        )
    except Exception as e:
        invocation.warnings.append(f"export-logic failed: {e}")
        result = LogicExportResult(format=config.export_format)

    return result, invocation
