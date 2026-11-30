"""Process command orchestrator."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn

from .alignment import compute_alignment
from .audio_processing import process_audio_file
from .bpm_detection import analyze_bpm_from_inventory
from .config import SunoPrepConfig
from .discovery import _probe_audio, discover_project
from .midi_cleanup import cleanup_midi
from .models import (
    AlignmentResult,
    BPMResult,
    DiscoveredFile,
    FileRole,
    ProcessedFile,
    ProcessingManifest,
    StemType,
)
from .reporting import (
    console,
    print_alignment,
    print_bpm_result,
    print_inventory,
    print_summary,
    write_json_report,
    write_manifest,
)
from .progress import ProgressCallback, StepStatus
from .separation import get_backend

_console = Console()


def _emit(
    on_progress: ProgressCallback | None,
    key: str,
    status: StepStatus,
    detail: str = "",
) -> None:
    if on_progress:
        on_progress(key, status, detail)


def run_pipeline(
    config: SunoPrepConfig,
    on_progress: ProgressCallback | None = None,
) -> ProcessingManifest:
    """Run the full processing pipeline."""
    manifest = ProcessingManifest(target_sr=config.target_sr)

    # Discovery only reads the source folder. Do it first so the export
    # pre-flight can name the output before any processing happens.
    inventory = discover_project(config.source_dir, exclude_dirs=[config.resolved_output_dir])
    if config.export_logic:
        from .features.export_logicx import check_export_targets
        check_export_targets(inventory.song_title, config)  # raises without --force

    # Step 1: Discovery
    _emit(on_progress, "discovery", StepStatus.RUNNING)
    console.print("\n[bold]Step 1:[/bold] Discovering files...")
    print_inventory(inventory)
    manifest.song_title = inventory.song_title
    manifest.warnings.extend(inventory.warnings)

    if not inventory.full_mix and not inventory.stems:
        console.print("[red]No audio files found. Aborting.[/red]")
        _emit(on_progress, "discovery", StepStatus.ERROR, "No audio files found")
        return manifest
    _emit(on_progress, "discovery", StepStatus.DONE)

    # Step 2: Create output dirs
    _emit(on_progress, "output_dirs", StepStatus.RUNNING)
    console.print("\n[bold]Step 2:[/bold] Creating output directories...")
    config.ensure_output_dirs()
    if config.dry_run:
        console.print("  [dim](dry run — no directories created)[/dim]")
    _emit(on_progress, "output_dirs", StepStatus.DONE)

    # Step 3: BPM detection
    _emit(on_progress, "bpm", StepStatus.RUNNING)
    console.print("\n[bold]Step 3:[/bold] Detecting BPM...")
    bpm_result: BPMResult | None = None
    try:
        bpm_result = analyze_bpm_from_inventory(
            inventory, detect_downbeat=config.detect_downbeat
        )
        if config.beat_offset:
            beat_seconds = 60.0 / bpm_result.bpm
            bpm_result.downbeat_time = max(
                0.0, bpm_result.downbeat_time + config.beat_offset * beat_seconds
            )
            console.print(
                f"  [yellow]Beat offset:[/yellow] downbeat shifted by {config.beat_offset} beats → {bpm_result.downbeat_time:.3f}s"
            )
        if config.bpm_override is not None:
            console.print(f"  [yellow]BPM override:[/yellow] {bpm_result.bpm:.3f} → {config.bpm_override}")
            bpm_result.bpm = float(config.bpm_override)
        elif config.snap_bpm:
            snapped = float(round(bpm_result.bpm))
            if snapped != bpm_result.bpm:
                console.print(f"  [yellow]BPM snap:[/yellow] {bpm_result.bpm:.3f} → {snapped}")
            bpm_result.bpm = snapped
        print_bpm_result(bpm_result)
        manifest.constant_tempo = config.bpm_override is not None or config.snap_bpm
        if manifest.constant_tempo and config.tempo_map and config.export_logic:
            console.print(
                "  [yellow]Note:[/yellow] a manual or snapped BPM implies a constant tempo "
                "(no tempo map) in the Logic export"
            )
        manifest.bpm = bpm_result.bpm
        manifest.bpm_confidence = bpm_result.confidence
        manifest.beat_times = list(bpm_result.beat_times)
        manifest.leading_silence = float(bpm_result.leading_silence)
        manifest.downbeat_time = float(bpm_result.downbeat_time)
        _emit(on_progress, "bpm", StepStatus.DONE)
    except Exception as e:
        msg = f"BPM detection failed: {e}"
        console.print(f"  [yellow]Warning: {msg}[/yellow]")
        manifest.warnings.append(msg)
        _emit(on_progress, "bpm", StepStatus.ERROR, msg)

    # Step 4: Alignment
    _emit(on_progress, "alignment", StepStatus.RUNNING)
    console.print("\n[bold]Step 4:[/bold] Computing alignment...")
    alignment: AlignmentResult | None = None
    if bpm_result:
        alignment = compute_alignment(bpm_result, config.target_sr)
        print_alignment(alignment)
        manifest.offset_seconds = alignment.offset_seconds
        manifest.offset_samples = alignment.offset_samples
        manifest.samples_per_beat = alignment.samples_per_beat
        _emit(on_progress, "alignment", StepStatus.DONE)
    else:
        console.print("  [yellow]Skipping alignment (no BPM data)[/yellow]")
        _emit(on_progress, "alignment", StepStatus.SKIPPED, "No BPM data")

    # Compute trim offset based on align_mode. Distinguishes:
    #   "silence"  → trim only leading silence (preserves intro audio that comes
    #                before the drums; default and recommended for Suno songs).
    #   "downbeat" → trim to first detected downbeat (legacy behavior; discards
    #                anything before the drums).
    #   "none"     → no trim.
    if not config.align_downbeat:
        trim_offset = 0.0
    elif config.align_mode == "downbeat":
        trim_offset = float(manifest.downbeat_time or 0.0)
    elif config.align_mode == "none":
        trim_offset = 0.0
    else:  # "silence"
        # Global min leading silence across ALL stems — preserves the earliest
        # audio in any stem (e.g. a Strings intro that starts before drums).
        # The single-stem leading_silence in BPMResult only reflects the rhythm
        # source (drums), which can be 10+ seconds late on Suno songs.
        try:
            import librosa
            min_lead = None
            scan_paths = []
            for s in inventory.stems:
                scan_paths.append(s.path)
            if inventory.full_mix:
                scan_paths.append(inventory.full_mix.path)
            for f in scan_paths:
                y, sr = librosa.load(str(f), sr=None, mono=True)
                rms = librosa.feature.rms(y=y, hop_length=512)[0]
                peak = float(rms.max()) if len(rms) else 0.0
                if peak == 0:
                    continue
                thr = peak * 0.01
                for i, v in enumerate(rms):
                    if v >= thr:
                        t = librosa.frames_to_time(i, sr=sr, hop_length=512)
                        if min_lead is None or t < min_lead:
                            min_lead = float(t)
                        break
            trim_offset = float(min_lead) if min_lead is not None else float(manifest.leading_silence or 0.0)
        except Exception:
            trim_offset = float(manifest.leading_silence or 0.0)
    # Record the trim that was actually applied to the stems. The Logic export
    # uses offset_seconds (not the detected downbeat) to place the audio, so the
    # first downbeat lands on a bar line and any kept intro sits in earlier bars.
    manifest.offset_seconds = trim_offset
    if config.target_sr:
        manifest.offset_samples = int(round(trim_offset * config.target_sr))
    offset = trim_offset

    # Step 5: Audio processing
    _emit(on_progress, "audio", StepStatus.RUNNING)
    console.print("\n[bold]Step 5:[/bold] Processing audio files...")
    all_audio_files = []
    if inventory.full_mix:
        all_audio_files.append(inventory.full_mix)
    all_audio_files.extend(inventory.stems)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=_console,
    ) as progress:
        reserved_audio_outputs: set[Path] = set()
        for file in all_audio_files:
            _emit(on_progress, "audio", StepStatus.RUNNING, file.path.name)
            task = progress.add_task(f"Processing {file.path.name}...", total=None)
            try:
                output_path, steps = process_audio_file(
                    file, config.stems_dir, offset, config,
                    reserved_outputs=reserved_audio_outputs,
                )
                manifest.stems.append(
                    ProcessedFile(
                        output_path=output_path,
                        stem_type=file.stem_type,
                        source_name=file.path.stem,
                        processing_steps=steps,
                    )
                )
                if config.verbose:
                    for step in steps:
                        console.print(f"    {step}")
            except Exception as e:
                msg = f"Failed to process {file.path.name}: {e}"
                console.print(f"  [yellow]Warning: {msg}[/yellow]")
                manifest.warnings.append(msg)
            finally:
                progress.remove_task(task)
    _emit(on_progress, "audio", StepStatus.DONE)

    # Step 6: MIDI cleanup
    if inventory.midi_files:
        _emit(on_progress, "midi", StepStatus.RUNNING)
        console.print("\n[bold]Step 6:[/bold] Cleaning MIDI files...")
        bpm_for_midi = manifest.bpm
        if bpm_for_midi is None:
            bpm_for_midi = 120.0
            console.print("  [yellow]Warning: No BPM detected, falling back to 120 BPM for MIDI cleanup[/yellow]")
            manifest.warnings.append("No BPM detected — MIDI cleanup used fallback of 120 BPM")

        reserved_midi_outputs: set[Path] = set()
        for midi_file in inventory.midi_files:
            _emit(on_progress, "midi", StepStatus.RUNNING, midi_file.path.name)
            try:
                result = cleanup_midi(
                    midi_file.path,
                    config.midi_dir,
                    offset,
                    bpm_for_midi,
                    config,
                    stem_type=midi_file.stem_type,
                    reserved_outputs=reserved_midi_outputs,
                )
                manifest.midi_files.append(
                    ProcessedFile(
                        output_path=result.output_path,
                        stem_type=midi_file.stem_type,
                        source_name=midi_file.path.stem,
                        processing_steps=[
                            f"tracks kept: {result.tracks_kept}",
                            f"tracks removed: {result.tracks_removed}",
                            f"short notes removed: {result.notes_removed_short}",
                            f"duplicate notes removed: {result.notes_removed_duplicate}",
                            f"pre-offset notes removed: {result.notes_removed_pre_offset}",
                            f"notes quantized: {result.notes_quantized}",
                            f"tempo set: {result.tempo_set:.1f}",
                            f"offset applied: {result.offset_applied:.4f}s",
                        ],
                    )
                )
                manifest.warnings.extend(result.warnings)
                for warning in result.warnings:
                    console.print(f"  [yellow]Warning: {warning}[/yellow]")
                if config.verbose:
                    console.print(f"    {midi_file.path.name} → {result.output_path.name}")
                    console.print(f"      Tracks: {result.tracks_kept} kept, {result.tracks_removed} removed")
                    console.print(f"      Notes quantized: {result.notes_quantized}")
            except Exception as e:
                msg = f"Failed to process MIDI {midi_file.path.name}: {e}"
                console.print(f"  [yellow]Warning: {msg}[/yellow]")
                manifest.warnings.append(msg)
        _emit(on_progress, "midi", StepStatus.DONE)
    else:
        console.print("\n[bold]Step 6:[/bold] No MIDI files to process.")
        _emit(on_progress, "midi", StepStatus.SKIPPED, "No MIDI files")

    # Step 7: Optional stem separation
    if config.separate_missing and inventory.full_mix:
        _emit(on_progress, "separation", StepStatus.RUNNING)
        console.print("\n[bold]Step 7:[/bold] Running stem separation...")
        try:
            backend = get_backend(config)
            result = backend.separate(
                inventory.full_mix.path, config.generated_stems_dir
            )
            for index, stem_path in enumerate(result.output_stems):
                stem_name = stem_path.stem.lower()
                stem_type = StemType.OTHER
                for st in StemType:
                    if st.value == stem_name:
                        stem_type = st
                        break
                aligned_path, steps = align_generated_stem(
                    stem_path, stem_type, offset, config, index
                )
                manifest.generated_stems.append(
                    ProcessedFile(
                        output_path=aligned_path,
                        stem_type=stem_type,
                        was_generated=True,
                        processing_steps=[
                            f"separated by {result.backend.value}",
                            f"model: {result.model}",
                            *steps,
                        ],
                    )
                )
            console.print(f"  Generated {len(result.output_stems)} stems")
            _emit(on_progress, "separation", StepStatus.DONE)
        except Exception as e:
            msg = f"Stem separation failed: {e}"
            console.print(f"  [yellow]Warning: {msg}[/yellow]")
            manifest.warnings.append(msg)
            _emit(on_progress, "separation", StepStatus.ERROR, msg)
    else:
        _emit(on_progress, "separation", StepStatus.SKIPPED, "Not requested")

    # Advanced optional features (only if explicitly requested)
    _emit(on_progress, "advanced", StepStatus.RUNNING)
    _run_advanced_features(config, manifest, inventory, bpm_result, alignment, on_progress)
    _emit(on_progress, "advanced", StepStatus.DONE)

    # Logic Pro export (after all processing, before reports)
    if config.export_logic:
        console.print("\n[bold]Logic Export:[/bold] Generating Logic Pro project...")
        try:
            from .features.export_logicx import bpm_summary, run_export_logic
            logic_result, logic_invocation = run_export_logic(manifest, config)
            manifest.features_invoked.append(logic_invocation)
            if logic_result.output_path:
                console.print(f"  Exported: {logic_result.output_path}")
                console.print(
                    f"  Tracks: {logic_result.audio_tracks} audio, "
                    f"{logic_result.midi_tracks} MIDI, {bpm_summary(logic_result)}"
                )
                if logic_result.max_grid_error_ms is not None:
                    console.print(
                        f"  Bar lines within {logic_result.max_grid_error_ms:.1f} ms of the grid"
                    )
            elif config.dry_run and logic_invocation.recommendation:
                console.print(f"  {logic_invocation.recommendation}")
            for w in logic_invocation.warnings:
                console.print(f"  [yellow]{w}[/yellow]")
            manifest.warnings.extend(logic_invocation.warnings)
        except Exception as e:
            msg = f"Logic export failed: {e}"
            console.print(f"  [yellow]{msg}[/yellow]")
            manifest.warnings.append(msg)

    # Step 8: Write reports
    _emit(on_progress, "reports", StepStatus.RUNNING)
    if not config.dry_run:
        console.print("\n[bold]Step 8:[/bold] Writing reports...")
        manifest_path = write_manifest(manifest, config)
        console.print(f"  Manifest: {manifest_path}")

        if bpm_result:
            bpm_report = {
                "bpm": bpm_result.bpm,
                "confidence": bpm_result.confidence,
                "downbeat_time": bpm_result.downbeat_time,
                "leading_silence": bpm_result.leading_silence,
                "beat_count": len(bpm_result.beat_times),
                "onset_count": len(bpm_result.onset_times),
            }
            write_json_report(bpm_report, "bpm_report.json", config)

        if alignment:
            timing_report = {
                "offset_seconds": alignment.offset_seconds,
                "offset_samples": alignment.offset_samples,
                "bpm": alignment.bpm,
                "samples_per_beat": alignment.samples_per_beat,
                "target_sr": config.target_sr,
            }
            write_json_report(timing_report, "timing_report.json", config)
        _emit(on_progress, "reports", StepStatus.DONE)
    else:
        console.print("\n[bold]Step 8:[/bold] [dim](dry run — no reports written)[/dim]")
        _emit(on_progress, "reports", StepStatus.SKIPPED, "Dry run")

    # Step 9: Summary
    print_summary(manifest)

    return manifest


def align_generated_stem(
    stem_path: Path,
    stem_type: StemType,
    offset: float,
    config: SunoPrepConfig,
    index: int,
) -> tuple[Path, list[str]]:
    """Run a separator output through the same processing as the original stems.

    Separation works on the untrimmed full mix (often 44.1k), so its output gets
    the same offset trim and target sample rate as every other stem; all
    manifest audio then shares one timeline. Results go to an `aligned/`
    subfolder, numbered by `index` so same-type stems don't collide.
    """
    discovered = DiscoveredFile(
        path=stem_path,
        role=FileRole.AUDIO_STEM,
        stem_type=stem_type,
        stem_name=stem_path.stem,
        **_probe_audio(stem_path),
    )
    return process_audio_file(
        discovered, config.generated_stems_dir / "aligned", offset, config, index=index
    )


def _section_timing(manifest: ProcessingManifest, config: SunoPrepConfig, bpm: float):
    """The tempo map and placement the Logic export will use, so section boundaries
    are that session's bar lines; a constant `bpm` grid when no BPM was detected."""
    from .features.export_logicx import session_timing
    from .logic_timeline import compute_placement
    from .tempo_map import TempoMap

    if manifest.bpm is not None:
        return session_timing(manifest, config)
    offset = manifest.offset_seconds or 0.0
    return TempoMap.constant(bpm), compute_placement(manifest.downbeat_time or 0.0, offset, bpm)


def _run_advanced_features(
    config: SunoPrepConfig,
    manifest: ProcessingManifest,
    inventory,
    bpm_result: BPMResult | None,
    alignment: AlignmentResult | None,
    on_progress: ProgressCallback | None = None,
) -> None:
    """Run any advanced optional features that were requested."""
    any_advanced = (
        config.choose_grid_anchor
        or config.detect_sections
        or config.reseparate
        or config.choose_stems
        or config.repair_midi
        or config.requantize_midi
    )
    if not any_advanced:
        return

    apply = config.apply_features
    bpm = manifest.bpm
    if bpm is None:
        bpm = 120.0
        console.print("  [yellow]Warning: No BPM detected, advanced features using fallback of 120 BPM[/yellow]")

    console.print("\n[bold]Advanced:[/bold] Running optional features...")

    # 1. choose-grid-anchor (may adjust offset)
    if config.choose_grid_anchor and bpm_result:
        console.print("  Running choose-grid-anchor...")
        try:
            from .features.choose_grid_anchor import run_choose_grid_anchor
            _, invocation = run_choose_grid_anchor(bpm_result, config, apply=apply)
            manifest.features_invoked.append(invocation)
            if invocation.recommendation:
                console.print(f"    {invocation.recommendation}")
            for w in invocation.warnings:
                console.print(f"    [yellow]{w}[/yellow]")
        except Exception as e:
            msg = f"choose-grid-anchor failed: {e}"
            console.print(f"    [yellow]{msg}[/yellow]")
            manifest.warnings.append(msg)

    # 2. detect-sections
    if config.detect_sections:
        from .features.detect_sections import run_detect_sections, section_audio

        # The whole song: the full mix, else a mixdown of every stem (source time).
        audio = section_audio(inventory)
        if audio is not None:
            console.print("  Running detect-sections...")
            try:
                tempo_map, placement = _section_timing(manifest, config, bpm)
                _, invocation = run_detect_sections(
                    audio, tempo_map, placement, manifest.offset_seconds or 0.0, config
                )
                manifest.features_invoked.append(invocation)
                if invocation.recommendation:
                    console.print(f"    {invocation.recommendation}")
                for w in invocation.warnings:
                    console.print(f"    [yellow]{w}[/yellow]")
            except Exception as e:
                msg = f"detect-sections failed: {e}"
                console.print(f"    [yellow]{msg}[/yellow]")
                manifest.warnings.append(msg)

    # 3. reseparate
    if config.reseparate:
        console.print("  Running reseparate...")
        try:
            from .features.reseparate import run_reseparate
            _, invocation = run_reseparate(inventory, config, target="full_mix")
            manifest.features_invoked.append(invocation)
            if invocation.recommendation:
                console.print(f"    {invocation.recommendation}")
            for w in invocation.warnings:
                console.print(f"    [yellow]{w}[/yellow]")
        except Exception as e:
            msg = f"reseparate failed: {e}"
            console.print(f"    [yellow]{msg}[/yellow]")
            manifest.warnings.append(msg)

    # 4. choose-stems (after reseparation)
    if config.choose_stems:
        console.print("  Running choose-stems...")
        try:
            from .features.choose_stems import run_choose_stems
            _, invocation = run_choose_stems(config, apply=apply)
            manifest.features_invoked.append(invocation)
            if invocation.recommendation:
                console.print(f"    {invocation.recommendation}")
            for w in invocation.warnings:
                console.print(f"    [yellow]{w}[/yellow]")
        except Exception as e:
            msg = f"choose-stems failed: {e}"
            console.print(f"    [yellow]{msg}[/yellow]")
            manifest.warnings.append(msg)

    # 5. repair-midi
    if config.repair_midi and manifest.midi_files:
        console.print("  Running repair-midi...")
        for midi_pf in manifest.midi_files:
            try:
                from .features.repair_midi import run_repair_midi
                _, invocation = run_repair_midi(
                    midi_pf.output_path, config, apply=apply
                )
                manifest.features_invoked.append(invocation)
                if invocation.recommendation:
                    console.print(f"    {invocation.recommendation}")
                for w in invocation.warnings:
                    console.print(f"    [yellow]{w}[/yellow]")
            except Exception as e:
                msg = f"repair-midi failed on {midi_pf.output_path.name}: {e}"
                console.print(f"    [yellow]{msg}[/yellow]")
                manifest.warnings.append(msg)

    # 6. requantize-midi (last MIDI step)
    if config.requantize_midi and manifest.midi_files:
        console.print("  Running requantize-midi...")
        for midi_pf in manifest.midi_files:
            try:
                from .features.requantize_midi import run_requantize_midi
                _, invocation = run_requantize_midi(
                    midi_pf.output_path, bpm, config, apply=apply
                )
                manifest.features_invoked.append(invocation)
                if invocation.recommendation:
                    console.print(f"    {invocation.recommendation}")
                for w in invocation.warnings:
                    console.print(f"    [yellow]{w}[/yellow]")
            except Exception as e:
                msg = f"requantize-midi failed on {midi_pf.output_path.name}: {e}"
                console.print(f"    [yellow]{msg}[/yellow]")
                manifest.warnings.append(msg)
