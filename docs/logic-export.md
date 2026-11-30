# Logic Export

`--export-logic` writes a native Logic Pro project, `processed/<Song Title>.logicx`. It is self-contained: the audio is packed inside the project, so you can move it anywhere.

```bash
suno-to-logic process ~/suno-exports/my-song --export-logic
```

For output you already processed, run `suno-to-logic export-logic ~/suno-exports/my-song`. Add `--force` to overwrite an existing export. Without it, `process --export-logic` checks for an existing export before doing any work and stops with an error, and `process` exits non-zero if a requested export fails.

## What is in the project

- **Tempo and time signature.** The detected BPM, in 4/4. `--snap-bpm` rounds it to a whole number first.
- **MIDI tracks first.** Each MIDI part is a software instrument track. The most-processed version from this run is used: repaired, then requantized, then cleaned. When both `--repair-midi` and `--requantize-midi` run, the repaired MIDI is used.
- **Audio tracks next**, in this order: Vocals, Backing Vocals, Drums, Percussion, Bass, Guitar, Piano, Keyboard, Organ, Synth, Pad, Lead, Strings, Brass, Woodwinds, Other, FX, Sample. The full mix comes last as "Reference Mix". A stem of unknown type is named after its source file (`3 Choir.wav` becomes "Choir", `Song (Whistle).wav` becomes "Whistle"), and repeated names get " 2", " 3", and so on.
- **No fixed track limit.** logicx grows its channel pool as needed; tested up to 24 audio and 16 MIDI tracks.
- **Section markers** snapped to bars. They come from `--detect-sections` in the same `process` run (a `sections.json` left by an earlier run is ignored), which works best when a full-mix file is present.

## Where the intro goes

The intro is kept, and the first downbeat lands exactly on a bar line. For example, at 134 BPM a downbeat 7.65 s into the audio puts the intro in bars 1 to 5 and the drums on bar 6.

With `--align downbeat`, the intro is trimmed and everything starts at bar 1.

## Options

| Flag | Effect |
|------|--------|
| `--alac` | Store audio as Apple Lossless (`.caf`), about half the size |
| `--force` | Overwrite an existing export |
| `--format aaf` | Write the AAF fallback instead (see below) |

## Limitations

- There is no per-beat warping. A small BPM error can drift over the song. Suno stems are tempo-locked, so this is rare. If a song does drift, fix it with Logic's Smart Tempo.
- Discovery skips Logic "Smart Tempo Multitrack Set *.aif" files and prints a warning. Suno exports named like `Song (Drums).wav` work, and so do numbered ones.
- The bundled project data comes from Logic 12.0.1, and the output opened cleanly in Logic 13. If a future Logic rejects it, use `--format aaf`. For re-baking the project data, see LogicProFormatWriter's [DONORS.md](https://github.com/jonkubis/LogicProFormatWriter/blob/main/DONORS.md).

## Checking the result

`suno-to-logic logic-smoke <folder>` writes a tiny 4-bar project. Open it first to confirm Logic accepts the output. The full checklist is in [Logic Validation](logic-validation.md).

## AAF fallback

`--format aaf` needs `uv sync --extra aaf`. It writes two files:

- `<Song>.aaf` with the audio embedded, so it is self-contained and about the size of the 24-bit stems.
- `<Song> (Logic).mid` with the tempo, 4/4, section markers, and one named track per MIDI part.

In Logic, import the MIDI file first, because it sets the tempo and markers. Then import the AAF. Check that the stems play in stereo.
