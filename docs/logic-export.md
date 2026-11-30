# Logic Export

`--export-logic` writes a native Logic Pro project, `processed/<Song Title>.logicx`. It is self-contained: the audio is packed inside the project, so you can move it anywhere.

```bash
suno-to-logic process ~/suno-exports/my-song --export-logic
```

For output you already processed, run `suno-to-logic export-logic ~/suno-exports/my-song`. Add `--force` to overwrite an existing export. Without it, `process --export-logic` checks for an existing export before doing any work and stops with an error, and `process` exits non-zero if a requested export fails.

## What is in the project

- **Tempo and time signature.** A tempo map that follows the song, in 4/4 (see [Tempo map](#tempo-map)). With `--constant-tempo`, `--bpm` or `--snap-bpm`, one BPM for the whole song instead.
- **Track order.** The writer can only add tracks as one software instrument track, one audio track, then more instrument tracks, then more audio tracks. So the first two tracks are a matching pair: the MIDI part and the audio stem of the first stem type (in the order below) that has both. Other, FX, Sample and the full mix never count as a pair. The other MIDI tracks come next, then the other audio tracks. If no stem type has both, the first MIDI part and the first audio stem go on top. An export with no MIDI parts keeps an empty "Inst 1" track, and one with no audio stems keeps an empty "Audio 1" track; the export report warns about it.
- **MIDI tracks**, in the same stem order as the audio tracks. Each MIDI part is a software instrument track. The most-processed version from this run is used: repaired, then requantized, then cleaned. When both `--repair-midi` and `--requantize-midi` run, the repaired MIDI is used.
- **Audio tracks**, in this order: Vocals, Backing Vocals, Drums, Percussion, Bass, Guitar, Piano, Keyboard, Organ, Synth, Pad, Lead, Strings, Brass, Woodwinds, Other, FX, Sample. The full mix comes last as "Reference Mix". A stem of unknown type is named after its source file (`3 Choir.wav` becomes "Choir", `Song (Whistle).wav` becomes "Whistle"), and repeated names get " 2", " 3", and so on.
- **No fixed track limit.** logicx grows its channel pool as needed; tested up to 24 audio and 16 MIDI tracks.
- **Section markers** snapped to bars. They come from `--detect-sections` in the same `process` run (a `sections.json` left by an earlier run is ignored), which works best when a full-mix file is present.

## Where the intro goes

The intro is kept, and the first downbeat lands exactly on a bar line. For example, at 134 BPM a downbeat 7.65 s into the audio puts the intro in bars 1 to 5 and the drums on bar 6.

With `--align downbeat`, the intro is trimmed and everything starts at bar 1.

## Tempo map

Suno songs are not always at one exact tempo. A song can speed up slowly, for example from 132.7 BPM at the start to 134.6 BPM near the end. With a single BPM, the drums fall behind or run ahead of Logic's bar lines as the song goes on.

So by default the export builds a Logic tempo map from the beats detected in the rhythm stem (drums, then percussion, then the full mix):

- Each bar's tempo is measured from the detected beats, smoothed over about 4 bars so tracker jitter doesn't make the map jump. Tempos are rounded to 0.01 BPM.
- Bars whose tempo differs by less than 0.05 BPM share one tempo point, so a steady song gets a single tempo.
- Intro bars use the first bar's tempo. After the last detected beat, the last tempo holds.
- A single late or early hit is weighted out.
- Off-beats: each beat is checked against the grid the map has followed so far. A short run of off-grid beats (up to 8, for example the tracker following a fill's off-beats) is skipped, and the map picks the beat up again afterwards. After a longer run, the tracker has probably switched to the off-beats for good, so the map **stops following**: it holds the last tempo from there on, and the export warns `Tempo map follows the song only up to m:ss; ...`. Check that part in Logic, or use `--constant-tempo`.
- Gaps: where no beats were detected (a drumless breakdown, say), the tempo is interpolated between the beats either side. A gap of more than 8 bars gives the warning `No beats detected for N bars around m:ss ...`.
- Audio is not time-stretched. Logic's grid bends to the audio, so the audio, the MIDI and the section markers stay on the bars.

`reports/logic_export.json` lists the tempo points (`tempo_points`, as 960-PPQ tick and BPM), the range (`bpm_min`, `bpm_max`), and `max_grid_error_ms`: how far the worst detected bar line is from its Logic bar line. `max_grid_error_ms` covers only the beats the map follows, so it says nothing about the part after following stopped or inside a gap. The coverage fields say how much that is: `followed_until_s` (source time of the last beat followed), `beats_used`, `beats_rejected`, `longest_offgrid_run` and `longest_gap_bars`. The console prints the BPM range, and any coverage warnings. Warning times are on the Logic timeline.

Use `--constant-tempo` (or untick **Follow song tempo** in the TUI) when you want one BPM, for example to edit to a click or when beat detection was poor. `--bpm` and `--snap-bpm` set a single tempo, so they also mean a constant tempo, and the tool prints a note saying so. A constant tempo can drift on a song whose tempo moves; `max_grid_error_ms` shows how far.

## Options

| Flag | Effect |
|------|--------|
| `--alac` | Store audio as Apple Lossless (`.caf`), about half the size |
| `--constant-tempo` | One BPM for the whole song instead of a tempo map (`--tempo-map` is the default) |
| `--force` | Overwrite an existing export |
| `--format aaf` | Write the AAF fallback instead (see below) |

## Limitations

- The tempo map follows bars, not single beats, and it can only follow beats the tracker found. Check `max_grid_error_ms`. If it is large (more than about 20 ms), the beat detection probably locked onto the wrong beats; try `--constant-tempo` or fix the tempo with Logic's Smart Tempo.
- Long stretches without detected beats, such as a drumless breakdown, give the map nothing to follow. The tempo there is interpolated, so a tempo change inside the breakdown is spread across it. If a breakdown looks wrong, use `--constant-tempo`.
- Discovery skips Logic "Smart Tempo Multitrack Set *.aif" files and prints a warning. Suno exports named like `Song (Drums).wav` work, and so do numbered ones.
- The bundled project data comes from Logic 12.0.1, and the output opened cleanly in Logic 13. If a future Logic rejects it, use `--format aaf`. For re-baking the project data, see LogicProFormatWriter's [DONORS.md](https://github.com/jonkubis/LogicProFormatWriter/blob/main/DONORS.md).

## Checking the result

`suno-to-logic logic-smoke <folder>` writes a tiny 4-bar project. Open it first to confirm Logic accepts the output. The full checklist is in [Logic Validation](logic-validation.md).

## AAF fallback

`--format aaf` needs `uv sync --extra aaf`. It writes two files:

- `<Song>.aaf` with the audio embedded, so it is self-contained and about the size of the 24-bit stems.
- `<Song> (Logic).mid` with the tempo map (one tempo event per point), 4/4, section markers, and one named track per MIDI part.

In Logic, import the MIDI file first, because it sets the tempo and markers. Then import the AAF. Check that the stems play in stereo.
