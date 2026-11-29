# CLI Usage

The command-line tool is called `suno-to-logic`.

## Quick analysis (read-only)

Scan a project directory and print BPM, alignment, and inventory info without writing any files:

```bash
suno-to-logic analyze /path/to/my-song
```

This is useful for previewing what the tool will detect before committing to a full processing run.

## Full processing pipeline

Process audio and MIDI, write normalized stems and cleaned MIDI to a `processed/` subdirectory:

```bash
suno-to-logic process /path/to/my-song
```

Output structure:

```
my-song/
└── processed/
    ├── stems/          # Normalized, trimmed WAVs
    ├── midi/           # Cleaned MIDI files
    └── reports/        # manifest.json, bpm_report.json, timing_report.json
```

## Export to Logic Pro

```bash
suno-to-logic process /path/to/my-song --export-logic
```

This writes `processed/<Song Title>.logicx`, a self-contained Logic Pro project. To export from output you already processed:

```bash
suno-to-logic export-logic /path/to/my-song
```

`logic-smoke <out_dir>` writes a tiny test project for checking that Logic opens the output. See [Logic Export](logic-export.md) for what the project contains.

## Process with all options

```bash
suno-to-logic process /path/to/my-song \
  --detect-sections \
  --choose-grid-anchor \
  --repair-midi \
  --requantize-midi --requantize-mode light \
  --apply
```

## Standalone commands

Each subcommand can be run independently:

```bash
# Stem separation only
suno-to-logic separate /path/to/my-song --separator demucs

# View existing manifest
suno-to-logic report /path/to/my-song

```

### Advanced feature commands

These can also be run standalone outside the main pipeline:

```bash
suno-to-logic choose-stems /path/to/my-song --apply
suno-to-logic choose-grid-anchor /path/to/my-song
suno-to-logic detect-sections /path/to/my-song
suno-to-logic repair-midi /path/to/my-song --apply
suno-to-logic requantize-midi /path/to/my-song --mode swing --apply
suno-to-logic reseparate /path/to/my-song --target full_mix
```

See [Advanced Features](features/index.md) for detailed documentation on each.

## The `--apply` flag

Many advanced features operate in **preview mode** by default — they analyze and print results but don't modify files. Pass `--apply` to write changes to the output directory.

This lets you inspect what the tool would do before committing:

```bash
# Preview: prints analysis only
suno-to-logic repair-midi /path/to/my-song

# Apply: writes corrected MIDI files
suno-to-logic repair-midi /path/to/my-song --apply
```

For the full flag reference, see [CLI Flags](cli-flags.md).
