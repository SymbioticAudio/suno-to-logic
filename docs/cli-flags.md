# CLI Flags Reference

## Pipeline tuning

These adjust the automatic pipeline. You usually don't need to change them.

| Flag | Default | Description |
|------|---------|-------------|
| `--output-dir`, `-o` | `processed` | Output directory |
| `--dry-run` | off | Show what would be done without writing files |
| `--verbose`, `-v` | off | Verbose output |
| `--skip-existing` | off | Skip already-processed files |
| `--force` | off | Overwrite existing files |
| `--target-sr` | 48000 | Target sample rate |
| `--quantize-grid` | 1/16 | MIDI quantization grid |
| `--min-note-ms` | 40 | Minimum MIDI note duration in ms |
| `--separate-missing` | off | Run stem separation on full mix |
| `--separator` | demucs | Separation backend: `demucs` or `uvr` |

## Logic export

| Flag | Default | Description |
|------|---------|-------------|
| `--export-logic` | off | Write a Logic Pro project after processing (`process` only) |
| `--format` | logicx | Export format: `logicx` or `aaf` (`process` and `export-logic`) |
| `--alac` | off | Store `.logicx` audio as Apple Lossless (`.caf`), about half the size |
| `--force` | off | Overwrite an existing export (`export-logic`; `process` has its own `--force`) |
| `--snap-bpm` | off | Round the detected BPM to a whole number |
| `--align` | silence | `silence` keeps the intro; `downbeat` starts everything at bar 1; `none` disables alignment |

`export-logic <dir>` takes `--output-dir`, `--format`, `--alac` and `--force`. `logic-smoke <out_dir>` takes no options. See [Logic Export](logic-export.md).

## Advanced features (opt-in)

None of these run unless you explicitly pass the flag. Use them when the automatic results need manual correction or deeper analysis. Each has a detailed doc explaining the decisions it makes.

| Flag | Description | Details |
|------|-------------|---------|
| `--choose-stems` | Compare original vs AI-generated stems, recommend the better version | [Stem Quality Judgment](features/stem-quality-judgment.md) |
| `--choose-grid-anchor` | Analyze grid anchor candidates when the intro downbeat is unclear | [Grid Anchor](features/grid-anchor.md) |
| `--detect-sections` | Identify arrangement sections (intro, verse, chorus, etc.) | [Section Detection](features/section-detection.md) |
| `--repair-midi` | Detect key, flag out-of-key notes, fix stacked chords | [Harmonic MIDI Repair](features/harmonic-midi-repair.md) |
| `--requantize-midi` | Re-snap notes to grid while preserving feel | [MIDI Requantization](features/requantization.md) |
| `--requantize-mode` | Requantize mode: `strict`, `light`, `swing`, `triplet` | [MIDI Requantization](features/requantization.md) |
| `--reseparate` | Re-run AI stem separation on the full mix or a specific stem | [Separation Strategy](features/separation-strategy.md) |
| `--apply` | Write advanced feature changes to output files (without this, features only print analysis) | — |
