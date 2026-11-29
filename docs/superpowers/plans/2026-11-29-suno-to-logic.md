# suno-to-logic Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fork suno-to-ableton into `suno-to-logic`, replacing the Ableton `.als` export with a native Logic Pro `.logicx` export (plus an AAF + `.mid` fallback).

**Architecture:** Keep upstream's discovery → BPM → alignment → stem/MIDI processing → feature pipeline untouched. Add a pure, unit-tested timeline module (seconds → 960-PPQ ticks, intro placement, markers, MIDI part selection, track order) and a thin writer that feeds it to `logicx.synthesize_av_region_bundle` and the `ProjectData` map setters. Fallback writer uses `pyaaf2` + `mido`.

**Tech Stack:** Python ≥3.11, uv, typer, pydantic, pretty_midi/mido, soundfile, ffmpeg; `logicx` (LogicProFormatWriter, git dep); `pyaaf2` (optional extra).

**Spec:** `docs/superpowers/specs/2026-11-29-suno-to-logic-design.md`

## Global Constraints

- License stays **AGPL-3.0**; README credits steven-ahfu/suno-to-ableton and jonkubis/LogicProFormatWriter (MIT).
- `logicx` pinned: `logicx @ git+https://github.com/jonkubis/LogicProFormatWriter@9935ca88a3fad4c4232eb9dd755149e9cc9b9b65`.
- Package `suno_to_logic`, CLI `suno-to-logic`. macOS only.
- PPQ = 960. Tick 0 = bar 1. Meter 4/4 only. Single tempo (no tempo maps).
- `logicx` accepts **44100 or 48000 Hz PCM WAV** only (reads with Python `wave`): stems are converted to 24-bit PCM at the project rate before building; any other `target_sr` → resample to 48000 with a warning.
- Output only inside `processed/`; never modify Suno source files. Refuse to overwrite an existing output unless `--force`.
- A Logic "created with an older version" prompt is acceptable; repair/damaged-project prompts are failures.
- Reference clones used for this plan (read-only): upstream `ref/`, library `lpfw/` in the session scratchpad; re-clone from GitHub if gone.

## Review Focus

1. **Song with no MIDI** → project with audio tracks only, no instrument tracks, no error. (Task 4 test `test_build_audio_only`.)
2. **No sections detected / `detect_sections` off** → no markers written; `set_markers` is skipped for an empty list. (Task 3 `test_markers_empty`; Task 4 `test_build_without_markers`.)
3. **Song title with `/`, `:`, or leading dots** → sanitized output filename, never a path escape. (Task 3 `test_output_name_sanitized`.)
4. **Output already exists** → clear error naming `--force`; with `--force` old bundle replaced. (Task 5 `test_refuses_overwrite` / `test_force_overwrites`.)
5. **Downbeat earlier than trim offset or exactly 0** (e.g. `align_mode=downbeat`) → `d=0`, everything at tick 0, intro_bars=0. (Task 3 `test_placement_zero_intro`.)

---

### Task 1: Bootstrap the repo from upstream

**Files:**
- Repo root `/Users/lattawb/workspace/Suno2Logic` (same folder as `.../suno2logic`; case-insensitive FS)

- [ ] **Step 1:** Move `docs/superpowers/` to the scratchpad, then `git clone https://github.com/steven-ahfu/suno-to-ableton.git .` into the (now empty) folder; `git remote rename origin upstream`; move `docs/superpowers/` back.
- [ ] **Step 2:** `git checkout -b logic-port` (off upstream `main`).
- [ ] **Step 3:** Baseline: `uv sync && uv run pytest -q`. Expected: upstream suite passes (record count in commit message). If some tests need optional deps, note which and skip-list nothing.
- [ ] **Step 4:** Commit: `git add docs/superpowers && git commit -m "docs: add suno-to-logic design and plan"`.

### Task 2: Rename to suno-to-logic and remove Ableton export

**Files:**
- Rename: `suno_to_ableton/` → `suno_to_logic/` (`git mv`)
- Delete: `suno_to_logic/features/export_als.py`, `templates/`, `tests/test_export_als.py`, `docs/als-export.md`
- Modify: `pyproject.toml` (name `suno-to-logic`, description "Suno AI export preprocessor for Logic Pro", script `suno-to-logic = "suno_to_logic.cli:app"`, packages include `suno_to_logic*`), `suno_to_logic/config.py:44-46` (drop `export_als`, `als_template`, `ableton_version`), `suno_to_logic/pipeline.py:311-321` (drop ALS block), `suno_to_logic/cli.py` (drop `--export-als`/`--als-template`/`--ableton-version`, delete `export_als_cmd` ~line 435), `suno_to_logic/tui.py` (drop ALS checkbox/template input/template finder ~787-800, titles → "suno-to-logic" / "Suno AI Export Preprocessor for Logic Pro"), all `import suno_to_ableton` in package and tests, `mkdocs.yml`, any Ableton wording in remaining docs/help text.

- [ ] **Step 1:** Do the rename and deletions; `grep -rni "ableton\|\.als\b\|als_" suno_to_logic tests pyproject.toml` → only intentional hits (e.g. upstream credit).
- [ ] **Step 2:** Update `tests/test_cli.py` / `tests/test_tui_integration.py` / `tests/test_config.py` assertions that reference ALS flags (delete those cases, don't fake them).
- [ ] **Step 3:** `uv sync && uv run pytest -q` → PASS; `uv run suno-to-logic --help` shows no ALS options.
- [ ] **Step 4:** Commit `refactor: rename to suno-to-logic and remove Ableton export`.

### Task 3: Timeline module (pure logic)

**Files:**
- Create: `suno_to_logic/logic_timeline.py`
- Test: `tests/test_logic_timeline.py`

**Interfaces:**
- Produces:
  - `PPQ = 960`
  - `seconds_to_ticks(seconds: float, bpm: float) -> int` = `round(seconds * bpm / 60 * PPQ)`
  - `@dataclass(frozen=True) class Placement: downbeat_offset_s: float; intro_bars: int; region_tick: int; downbeat_bar: int`
  - `compute_placement(downbeat_time: float, offset_seconds: float, bpm: float) -> Placement` —
    `d = max(0, downbeat_time - offset_seconds)`; `bar_ticks = 4*PPQ`; `intro_bars = ceil(seconds_to_ticks(d,bpm)/bar_ticks)`; `region_tick = intro_bars*bar_ticks - seconds_to_ticks(d,bpm)`; `downbeat_bar = intro_bars + 1`. (`align_mode="none"`: caller passes `offset_seconds=0`.)
  - `section_markers(sections: list[Section], offset_seconds: float, placement: Placement, bpm: float) -> list[tuple[int, str]]` — sections come from the **untrimmed** full mix, so audio-time `t = start_time - offset_seconds`; tick = `placement.region_tick + seconds_to_ticks(t,bpm)`, **snapped to nearest bar** (multiple of 3840), clamped ≥0; name = `label.title()`; duplicates on the same bar keep the first; empty input → `[]`.
  - `select_midi_variant(cleaned: Path) -> Path` — returns `cleaned.with_name(cleaned.stem + ".repaired.mid")` if exists, else `.requantized.mid` if exists, else `cleaned`.
  - `AUDIO_ORDER: list[StemType]` = VOCALS, BACKING_VOCALS, DRUMS, PERCUSSION, BASS, GUITAR, PIANO, KEYBOARD, ORGAN, SYNTH, PAD, LEAD, STRINGS, BRASS, WOODWINDS, OTHER, FX, SAMPLE (unknown types go before FX in enum order).
  - `order_stems(files: list[ProcessedFile]) -> list[ProcessedFile]` (stable within a type).
  - `audio_track_name(stem_type: StemType) -> str` (e.g. `BACKING_VOCALS` → "Backing Vocals"); full mix → "Reference Mix".
  - `midi_track_name(stem_type: StemType) -> str` → `"MIDI " + audio_track_name(...)`; StemType.OTHER for a whole-song MIDI → "MIDI (Song)".
  - `output_bundle_name(song_title: str, suffix: str) -> str` — replace `/ : \` and control chars with `-`, strip leading dots/space, empty → "Suno Import"; returns `f"{name}{suffix}"`.

- [ ] **Step 1: Write failing tests** (bpm 120 → 1 s = 1920 ticks, bar = 3840 ticks):
  - `test_seconds_to_ticks`: `seconds_to_ticks(1.0,120)==1920`; `(0.25,128)==512`.
  - `test_placement_with_intro`: `compute_placement(downbeat_time=7.0, offset_seconds=1.0, bpm=120)` → d=6s=11520 ticks, `intro_bars==3`, `region_tick==0`, `downbeat_bar==4`; and `(5.5,0.5,120)` → 9600 ticks, `intro_bars==3`, `region_tick==1920`.
  - `test_placement_zero_intro`: `(2.0, 2.0, 120)` and `(1.0, 2.0, 120)` → `intro_bars==0, region_tick==0, downbeat_bar==1`.
  - `test_section_markers_offset_and_snap`: placement `region_tick=1920`, offset 0.5, sections `[intro@0.0, verse@6.6]` → `[(0,"Intro"),(15360,"Verse")]` (intro: t=-0.5s→-960+1920=960 → bar 0; verse: t=6.1s→11712+1920=13632 → nearest bar 15360).
  - `test_markers_empty`: `[]` → `[]`.
  - `test_select_midi_variant` (tmp_path): only cleaned → cleaned; +requantized → requantized; +repaired → repaired.
  - `test_order_stems`: shuffled Drums/FX/Vocals/Bass → Vocals, Drums, Bass, FX.
  - `test_track_names`: "Backing Vocals", "MIDI Bass", "MIDI (Song)".
  - `test_output_name_sanitized`: `"a/b: c"`→`"a-b- c.logicx"`; `"..x"`→`"x.logicx"`; `""`→`"Suno Import.logicx"`.
- [ ] **Step 2:** `uv run pytest tests/test_logic_timeline.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement in `suno_to_logic/logic_timeline.py` (imports `StemType`, `ProcessedFile`, `Section` from `.models`).
- [ ] **Step 4:** Re-run → PASS.
- [ ] **Step 5:** Commit `feat: add Logic timeline placement helpers`.

### Task 4: `.logicx` session writer + Logic 13 smoke milestone

**Files:**
- Modify: `pyproject.toml` (add pinned `logicx` dependency)
- Create: `suno_to_logic/features/export_logicx.py`
- Modify: `suno_to_logic/cli.py` (add `logic-smoke` command)
- Create: `docs/logic-validation.md`
- Test: `tests/test_export_logicx.py`, fixtures generated in-test (sine WAVs via soundfile, float32 48 kHz to exercise conversion)

**Interfaces:**
- Consumes: Task 3 `PPQ`, `seconds_to_ticks`.
- Produces:
  - `@dataclass class AudioTrackSpec: name: str; wav: Path; tick: int`
  - `@dataclass class MidiTrackSpec: name: str; notes: list[tuple[int,int,int,int]]; tick: int` (notes `(tick, pitch, vel, len)` region-relative @960)
  - `@dataclass class SessionSpec: bpm: float; sample_rate: int; audio: list[AudioTrackSpec]; midi: list[MidiTrackSpec]; markers: list[tuple[int,str]]`
  - `to_pcm24(src: Path, dst: Path, sample_rate: int) -> Path` — soundfile read, resample via ffmpeg only if rate differs, write `PCM_24` WAV.
  - `midi_notes_from_file(path: Path, bpm: float, region_tick: int) -> list[tuple[int,int,int,int]]` — all instruments merged (pretty_midi), tick = `seconds_to_ticks(start,bpm)`, len ≥1 tick, sorted. (MIDI time 0 ≙ trimmed audio sample 0, so ticks are region-relative directly.)
  - `build_logicx(spec: SessionSpec, out_bundle: Path, *, lossless: bool = False) -> Path` — converts wavs to a temp dir with `to_pcm24`; calls `logicx.synthesize_av_region_bundle(None, out_bundle, instruments=len(midi), audio=len(audio), audio_regions=[(i+1, wav, tick)], midi_regions=[(i+1, notes, tick, name)], inst_names=..., audio_names=..., drummer=False, verbose=False)`; then parses `Alternatives/000/ProjectData`, `set_tempo(bpm)`, `set_meter_map([(0,4,4)])`, `set_markers(markers)` **only if markers non-empty**; writes back; sets `MetaData.plist["BeatsPerMinute"] = float(bpm)` (binary plist, as `export_beatmap` does); if `lossless`, `logicx.convert_bundle_to_alac(out_bundle, verbose=False)`. Raises `FileExistsError` if `out_bundle` exists.
  - `read_back(bundle: Path) -> dict` — `logicx.session_model(ProjectData.parse(...))`, used by tests.

- [ ] **Step 1: Write failing tests:**
  - `test_build_round_trip`: 2 audio (`Vocals` tick 1920, `Bass` tick 1920), 1 MIDI (`MIDI Bass`, 2 notes, tick 1920), bpm 128, markers `[(0,"Intro"),(15360,"Verse")]` → `read_back`: `initial_bpm==128.0`, `meter_map==[(0,4,4)]`, `markers==[(0,"Intro"),(15360,"Verse")]`, two audio regions with `position_tick==1920`, one MIDI region at 1920 with 2 notes; `b"Vocals"`, `b"Bass"`, `b"MIDI Bass"` each in ProjectData bytes; `MetaData.plist` BPM 128.0; WAVs inside bundle are PCM_24 (`soundfile.info(...).subtype == "PCM_24"`).
  - `test_build_audio_only`: zero MIDI → succeeds, no MIDI regions.
  - `test_build_without_markers`: markers `[]` → succeeds, `markers==[]` or only base markers (assert no "Intro").
  - `test_midi_notes_from_file`: pretty_midi file with note at 0.5 s, 0.25 s long, bpm 120 → `[(960, p, v, 480)]`.
  - `test_refuses_existing_bundle`: second build to same path → `FileExistsError`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Add dependency (`uv add "logicx @ git+...@9935ca8..."`), implement module.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Add `suno-to-logic logic-smoke OUT_DIR` → writes `OUT_DIR/suno-to-logic smoke.logicx`: 1 audio track "Smoke Audio" (4 bars of a click at 120 BPM, one click per beat), 1 instrument track "Smoke MIDI" (quarter notes C4 on each beat for 4 bars), tempo 120, markers `[(0,"Start"),(7680,"Bar 3")]`. CLI test `test_logic_smoke_cli` asserts the bundle exists.
- [ ] **Step 6:** Write `docs/logic-validation.md` checklist: opens without repair/damaged prompt (an "older version" prompt is OK); tempo shows 120 (or song BPM); tracks named and in order; audio clicks line up with MIDI notes and bar lines; markers at the right bars; for real songs, first downbeat sits on bar `downbeat_bar` and drums stay on grid at the end of the song.
- [ ] **Step 7:** Commit `feat: add native .logicx session writer and smoke command`.
- [ ] **Step 8: USER GATE — Milestone 1.** Ask the user to copy the smoke bundle to the Logic 13 Mac and run the checklist. Do not start Task 5 until they report back. If Logic 13 rejects it: stop and follow the spec's contingency (re-bake donors per `DONORS.md`), reprioritizing Task 7.

### Task 5: Full Logic export wired into the pipeline and CLI

**Files:**
- Modify: `suno_to_logic/features/export_logicx.py` (add manifest → spec + entry point)
- Modify: `suno_to_logic/models.py` (add `LogicExportResult`)
- Modify: `suno_to_logic/config.py` (add `export_logic: bool=False`, `export_format: str="logicx"`, `lossless: bool=False`, `force: bool=False`)
- Modify: `suno_to_logic/pipeline.py` (export step where ALS block was), `suno_to_logic/cli.py` (`process --export-logic --format logicx|aaf --alac --force`; new `export-logic` command reading `processed/reports/manifest.json`, like `report` at cli.py ~240)
- Test: `tests/test_export_logicx.py` (extend), `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 3 helpers, Task 4 `SessionSpec`, `build_logicx`, `midi_notes_from_file`.
- Produces:
  - `class LogicExportResult(BaseModel): output_path: Optional[Path]=None; format: str="logicx"; audio_tracks: int=0; midi_tracks: int=0; markers: int=0; bpm_set: Optional[float]=None; downbeat_bar: int=1`
  - `load_sections(config: SunoPrepConfig) -> list[Section]` — from `reports/sections.json` if present else `[]`.
  - `build_session_spec(manifest: ProcessingManifest, config: SunoPrepConfig, sections: list[Section]) -> SessionSpec` — placement from `manifest.downbeat_time`, `manifest.offset_seconds or 0`, `manifest.bpm`; audio = `order_stems(manifest.stems)` (+ generated stems if they replaced originals per manifest) then full mix last as "Reference Mix" if a processed full-mix file exists; MIDI = one track per `manifest.midi_files` entry via `select_midi_variant`, named `midi_track_name`; all at `placement.region_tick`; sample rate = `manifest.target_sr` if in {44100,48000} else 48000 (+warning).
  - `run_export_logic(manifest, config) -> tuple[LogicExportResult, FeatureInvocation]` — mirrors upstream `run_export_als` (feature name `"export_logic"`, writes `reports/logic_export.json`, catches exceptions into warnings); handles `--force` (remove existing bundle with `shutil.rmtree` only if it ends in `.logicx` inside `resolved_output_dir`); dispatches to AAF writer when `export_format=="aaf"` (Task 7; until then raise `NotImplementedError` with a clear message). Missing `manifest.bpm` → warning + no export.

- [ ] **Step 1: Write failing tests** (build a fake manifest + processed dir in `tmp_path`: 3 stems float32 48k, 1 cleaned MIDI + a `.repaired.mid` sibling, `sections.json` with 2 sections, `downbeat_time=5.5`, `offset_seconds=0.5`, bpm 120):
  - `test_spec_from_manifest`: track names in canonical order ending with "Reference Mix"; MIDI path is the repaired file; all ticks == 1920; markers == `[(0,"Intro"),(15360,"Verse")]` given fixture sections at 0.0 s and 6.6 s.
  - `test_run_export_logic_writes_bundle_and_report`: bundle at `processed/<Title>.logicx`, `reports/logic_export.json` with `downbeat_bar==4`.
  - `test_refuses_overwrite`: second run → invocation warning mentions `--force`, original bundle untouched.
  - `test_force_overwrites`: with `force=True` → succeeds.
  - `test_missing_bpm_warns`: `manifest.bpm=None` → no bundle, warning.
  - `test_cli_export_logic` (typer `CliRunner`): `export-logic <dir>` on the fixture → exit 0, bundle exists.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** `uv run pytest -q` → all PASS.
- [ ] **Step 5:** Commit `feat: export processed songs to Logic Pro projects`.

### Task 6: TUI export option

**Files:** Modify `suno_to_logic/tui.py` (checkbox `#export-logic` "Generate a Logic Pro project (.logicx)", select `#export-format` logicx/aaf, checkbox `#alac`; wire into the `SunoPrepConfig(...)` construction ~line 984); Test `tests/test_tui_integration.py`.

- [ ] **Step 1:** Failing test: toggling `#export-logic` produces config with `export_logic=True`, `export_format="logicx"` (follow existing TUI test patterns in that file).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: add Logic export to the TUI`.

### Task 7: AAF + MIDI fallback

**Files:**
- Modify: `pyproject.toml` (optional extra `aaf = ["pyaaf2>=1.7"]`)
- Create: `suno_to_logic/features/export_aaf.py`
- Modify: `suno_to_logic/features/export_logicx.py` (`export_format=="aaf"` dispatch)
- Test: `tests/test_export_aaf.py` (`pytest.importorskip("aaf2")`)

**Interfaces:**
- Consumes: Task 5 `SessionSpec` (reuse the same spec), Task 3 `PPQ`.
- Produces:
  - `write_aaf(spec: SessionSpec, out_path: Path) -> Path` — one composition, one audio track per `spec.audio` (name = track name), essence **linked** (not embedded) to the PCM24 copies written to `processed/stems_pcm24/`, each clip starting at `spec.audio[i].tick` converted to samples (`tick / PPQ * 60 / bpm * sample_rate`).
  - `write_logic_midi(spec: SessionSpec, out_path: Path) -> Path` — mido type-1 file, ticks_per_beat 960: track 0 = tempo `bpm2tempo(bpm)`, 4/4 time signature, marker meta events from `spec.markers`; one named track per `spec.midi` with notes at `tick + note_tick`.
  - Output names: `output_bundle_name(title, ".aaf")` and `output_bundle_name(title, " (Logic).mid")`.

- [ ] **Step 1: Failing tests:** `test_aaf_round_trip` (reopen with `aaf2.open`: track count, names, clip start samples = 48000 for tick 1920 @120 BPM/48k); `test_logic_midi` (mido read: tempo 500000 µs, time sig 4/4, markers, track names "MIDI Bass", first note at tick 1920 + note tick).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** `uv sync --extra aaf && uv run pytest -q` → PASS.
- [ ] **Step 5:** Commit `feat: add AAF + MIDI fallback export`.

### Task 8: Docs and final validation

**Files:** `README.md`, `docs/index.md`, `docs/logic-export.md` (new: what's in the project, intro-in-opening-bars behavior with an example, no-warp/Smart Tempo limitation, `--alac`, `--force`, AAF import order: **MIDI first, then AAF**), `docs/usage-cli.md`, `docs/cli-flags.md`, `docs/install.md` (logicx comes with `uv sync`; `--extra aaf`), `mkdocs.yml` nav, `AGENTS.md` (rename references).

- [ ] **Step 1:** Write docs; `grep -rni ableton docs README.md AGENTS.md` → only credit/history mentions.
- [ ] **Step 2:** `uv run pytest -q` → PASS; `uv run suno-to-logic --help` lists `export-logic`, `logic-smoke`.
- [ ] **Step 3:** Commit `docs: document Logic export`.
- [ ] **Step 4: USER GATE — Milestone 2.** User runs `suno-to-logic process <real song> --export-logic` (or sends a song folder), opens the result in Logic 13, and runs the full `docs/logic-validation.md` checklist. Fix any findings before calling the port done.
