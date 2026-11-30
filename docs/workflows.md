# Workflow Examples

Common recipes for different use cases.

## Minimal — just get stems processed

```bash
suno-to-logic process ~/suno-exports/my-song
```

## Full analysis — inspect before committing

```bash
# 1. Read-only scan — see BPM, stem inventory, alignment info
suno-to-logic analyze ~/suno-exports/my-song

# 2. Dry run — see what processing would do without writing files
suno-to-logic process ~/suno-exports/my-song --dry-run

# 3. Process for real
suno-to-logic process ~/suno-exports/my-song
```

## Fix bad stems

When Suno's stems have bleed or quality issues, generate AI alternatives and auto-pick the better version:

```bash
suno-to-logic process ~/suno-exports/my-song \
  --separate-missing \
  --choose-stems \
  --apply
```

See [Stem Quality Judgment](features/stem-quality-judgment.md) and [Separation Strategy](features/separation-strategy.md) for details.

## Clean up MIDI for your own synths

When you want to use Suno's MIDI with your own instruments but the transcription has wrong notes:

```bash
suno-to-logic process ~/suno-exports/my-song \
  --repair-midi \
  --requantize-midi --requantize-mode light \
  --apply
```

See [Harmonic MIDI Repair](features/harmonic-midi-repair.md) and [MIDI Requantization](features/requantization.md) for details.

## Deep analysis — everything on

Run every advanced feature for maximum analysis and cleanup:

```bash
suno-to-logic process ~/suno-exports/my-song \
  --detect-sections \
  --choose-grid-anchor \
  --repair-midi \
  --requantize-midi --requantize-mode light \
  --separate-missing \
  --choose-stems \
  --apply
```

## Preview without applying

Most advanced features support preview mode — analyze and print results without modifying files. Just omit `--apply`:

```bash
# See what MIDI repair would fix
suno-to-logic repair-midi ~/suno-exports/my-song

# See which stems would be replaced
suno-to-logic choose-stems ~/suno-exports/my-song

# See detected sections
suno-to-logic detect-sections ~/suno-exports/my-song
```

## Batch processing

Process multiple songs in sequence:

```bash
for song in ~/suno-exports/*/; do
  echo "Processing: $song"
  suno-to-logic process "$song"
done
```
