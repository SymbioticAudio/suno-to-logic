# suno-to-logic — Design

Date: 2026-11-29
Status: Draft for approval (user answers incorporated)

## Intent

Turn a Suno export (numbered WAV stems + optional MIDI) into a Logic Pro project that opens
ready to produce: every stem on its own named audio track, every MIDI part on its own named
software-instrument track, the project tempo set to the song's BPM, bar 1 on the first real
downbeat, and the song's sections (intro/verse/chorus/…) as Logic arrangement markers.

**Why:** today the user does all of this by hand in Logic for every Suno song — importing
stems and MIDI, matching the tempo, aligning to the grid, naming and organizing tracks.
`suno-to-ableton` (https://github.com/steven-ahfu/suno-to-ableton) already automates this
for Ableton; the user wants the same thing for Logic.

**Who:** the user, running it on Suno exports; Logic Pro 13 lives on a *different* Mac than
the one this is developed on.

## Goals

1. One command: `suno-to-logic process <song-dir> --export-logic` → `<song-dir>/processed/<Song>.logicx`.
2. Feature parity with suno-to-ableton's processing: stem discovery/renaming/normalization,
   silence trim, BPM detection, downbeat/grid alignment (incl. `--choose-grid-anchor`),
   MIDI cleanup, requantization, harmonic MIDI repair, section detection, stem-quality
   comparison, optional re-separation, reports, and the TUI.
3. Native `.logicx` output containing:
   - tempo (detected BPM) and 4/4 meter,
   - one audio track per processed stem, named by canonical stem type (Drums, Bass, Vocals, …),
     region starting at bar 1,
   - one software-instrument track per cleaned MIDI part, named by part (e.g. "MIDI Bass"),
   - arrangement markers from section detection,
   - all media packed inside the bundle (self-contained, movable to the Logic Mac).
4. A fallback export — AAF (audio tracks) + a tempo/marker-stamped `.mid` — for when the
   native writer can't produce a project Logic 13 accepts.

## Non-goals

- Choosing specific Logic instruments/patches, plugins, mixer settings, colors, or track stacks
  (instrument tracks get whatever default the writer produces; user assigns sounds in Logic).
- Tempo maps with tempo changes — Suno stems are tempo-locked, a single tempo is enough.
- Ableton export. It's removed from the fork.
- Windows/Linux support (the Logic writer uses macOS `afconvert`; Logic is Mac-only anyway).
- Driving Logic itself (AppleScript/UI scripting).

## Anti-goals (failure even if it "works")

- A project that triggers Logic repair/damaged-project prompts, or silently drops tracks/regions.
- Stems or MIDI landing off-grid relative to each other (anything that requires manual nudging).
- Modifying or deleting the user's original Suno files — all output goes in `processed/`.

## Constraints

- **License:** fork of an AGPL-3.0 project → this repo is AGPL-3.0. Credit upstream in README.
  LogicProFormatWriter is MIT and compatible.
- **Logic writer dependency:** `logicx` from https://github.com/jonkubis/LogicProFormatWriter —
  not on PyPI; pin by git commit in `pyproject.toml`. Its embedded donor data was made in
  **Logic Pro 12.0.1**; the user runs **Logic 13**. Reverse-engineered format, one maintainer.
- **Validation is manual and remote:** Logic isn't on the dev machine. The only true check is
  opening the output on the user's Logic 13 Mac. Automated tests can only check structure
  (e.g. round-trip parsing with `logicx`'s own reader/inspector).
- Python ≥ 3.11 (upstream), uv for env management, ffmpeg on PATH (upstream), macOS.
- `logicx` supports 44.1 kHz and 48 kHz only; Suno stems at other rates must be resampled
  (upstream normalization already handles conversion).

## Approaches considered

- **A. Fork suno-to-ableton, replace the `.als` writer with a `.logicx` writer** — *chosen*.
  Reuses ~4.5k lines of tested analysis/cleanup; fastest to parity; upstream fixes can still
  be merged. Costs: AGPL, and Ableton-specific code to strip.
- B. Clean-room MIT rewrite — permissive license, Logic-first design, but several times the
  work and re-discovers upstream's edge cases. Rejected: license not a concern for the user.
- C. Contribute a Logic backend upstream — least maintenance, but depends on upstream
  acceptance and the user wouldn't own the repo. Rejected.

Output format: native `.logicx` via LogicProFormatWriter is primary (single file, carries
tempo + MIDI + markers). AAF was the original idea but carries audio only; OMF is not
importable by modern Logic. AAF + `.mid` is kept as the fallback.

## Design

### Repo setup
- New repo at `/Users/lattawb/workspace/Suno2Logic`, created by cloning upstream with history,
  remote `upstream` → steven-ahfu/suno-to-ableton, so upstream changes can be merged later.
- Rename package `suno_to_ableton` → `suno_to_logic`, CLI `suno-to-ableton` → `suno-to-logic`.
- Remove: `features/export_als.py`, `templates/*.als`, `--export-als` / `export-als` /
  `--ableton-version`, ALS tests, `docs/als-export.md`, Ableton wording in docs/TUI.

### Pipeline (unchanged from upstream except the last step)
discover → (optional separation / stem choice) → BPM + downbeat → alignment offset →
normalize + trim each stem by the offset (so sample 0 = bar 1 downbeat) → MIDI cleanup
(shifted by the same offset, tempo set) → optional requantize / harmonic repair →
section detection → reports → **export**.

**Region placement (decided).** Upstream's default `align_mode="silence"` trims only leading
silence, so intro audio is kept and the first downbeat falls `d` seconds into every clip
(upstream relied on Ableton warp markers to put it on a bar; `.logicx` has no equivalent).
The Logic export keeps the intro and places it in the opening bars:
- `bar_sec = 4 * 60 / bpm`; `intro_bars = ceil(d / bar_sec)`; downbeat bar `k = intro_bars + 1`.
- Every audio region starts at tick `(k-1)*4*960 - round(d * bpm/60 * 960)` (≥ 0), so the
  first downbeat lands exactly on bar `k`. All stems share one offset, so they stay in sync.
- MIDI is placed with the same shift (MIDI time 0 ≙ audio sample 0 after trim).
- Section markers are positioned in the same timeline (bar `k` = first downbeat).
- `align_mode="downbeat"` gives `d = 0` → everything at bar 1. `align_mode="none"` uses
  the untrimmed downbeat time as `d`.
- **Accepted limitation:** no per-beat warping, so a small BPM error can drift over the song.
  Suno stems are tempo-locked; user fixes outliers with Logic Smart Tempo. Document this.

### New: `features/export_logicx.py`
Input: the processed output directory (processed stems, cleaned MIDI, BPM, sections), so it
can also run standalone: `suno-to-logic export-logic <song-dir>`.

Builds one session with `logicx`:
- instrument tracks + audio tracks + regions via `synthesize_av_region_bundle`
  (M instrument tracks, N audio tracks), names from canonical stem/part names,
- then tempo, 4/4 meter, and markers via the library's map writers / `TimeMap`,
- media packed inside the bundle; WAV by default, `--alac` option for smaller files.

Track order: audio stems in a fixed canonical order (Vocals, Backing Vocals, Drums,
Percussion, Bass, Synth, other instruments…, FX, Sample), then MIDI tracks; the full mix
("0 Song Name.wav") goes last as a "Reference Mix" audio track. Writer track limits
(~16 audio via `export_beatmap`; check `synthesize_av_region_bundle`'s) must be checked and
reported clearly if exceeded.

Output: `processed/<Song Title>.logicx`. Refuse to overwrite unless `--force`.

### New: fallback `--format aaf`
- `processed/<Song Title>.aaf` via `pyaaf2`: one audio track per stem, linked (not
  embedded) to the processed WAVs, all at time 0, named canonically.
- `processed/<Song Title> (Logic).mid`: all cleaned MIDI parts as named tracks, with tempo
  and section markers as MIDI markers. Import order documented: MIDI first (sets tempo and
  markers), then AAF.
- `pyaaf2` as an optional extra (`uv sync --extra aaf`).

### CLI
- `process <dir> [--export-logic] [--format logicx|aaf] [--alac] [--force]` plus all upstream flags.
- `export-logic <dir> [--format …]` for already-processed output.
- TUI gains the same export option in place of the ALS one.

### Testing
- Port upstream tests; drop ALS ones.
- Export tests: generate a `.logicx` from small synthetic stems/MIDI (fixtures), then re-parse
  it with `logicx` and assert track count, names, tempo, meter, marker names/positions,
  region start ticks, and note counts per instrument track.
- AAF test: re-open with `pyaaf2`, assert tracks/names/positions.
- **Logic 13 acceptance (manual, on the Logic Mac):** a short checklist doc
  (`docs/logic-validation.md`) — open the project, no repair prompt, tempo correct, tracks
  named and ordered, stems play in sync, MIDI on grid, markers present. First milestone is
  a minimal export (1 audio + 1 MIDI track + tempo) validated in Logic 13 *before* the
  full exporter is built, to retire the version risk early.

The user can validate on the Logic Mac within about a day, so the milestone order is:
minimal native export → Logic 13 check → full exporter → AAF fallback.
A one-time "created with an older version of Logic" prompt is **acceptable**; repair /
damaged-project prompts are not.

### Contingency: Logic 13 rejects 12.0.1-based output
Follow LogicProFormatWriter's `DONORS.md`: user recreates the donor sessions in Logic 13 on
the Logic Mac, copies them over, run `bake_seeds.py`, and point `logicx` at the re-baked data
(via vendored/forked `logicx` or the library's override parameters). Until then, the AAF
fallback is the working path.

## Calls made by the designer (not user-confirmed)
- MIDI used per part: the most-processed version (`*.repaired.mid` > `*.requantized.mid` >
  cleaned). One track per part, no duplicates.
- Upstream writes float32 WAVs; `logicx` reads with Python's `wave` module (PCM only), so
  the exporter converts to 24-bit PCM before building the session.
- Repo bootstrap: `/Users/lattawb/workspace/Suno2Logic` and `.../suno2logic` are the same
  folder (case-insensitive FS). Clone upstream into it (move `docs/superpowers/` aside and
  back), keeping history and an `upstream` remote.
- Full mix included as a "Reference Mix" track; canonical track order as above.
- Ableton export removed rather than kept alongside.

## Left to the builder
- Exact mapping from upstream's MIDI part names to instrument tracks, and how a single
  combined Suno MIDI file is split into parts.
- Whether to vendor `logicx` or depend on it by git commit (start with git dependency).
- Marker naming format and whether section boundaries snap to bars (they should land on bars).
- Docs restructuring (mkdocs) beyond replacing Ableton content.
