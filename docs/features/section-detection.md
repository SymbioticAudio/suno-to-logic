# Section Detection (Arrangement Reconstruction)

**Flags:** `--detect-sections`, `--section-labels letters|names` (default `letters`)

Finds where the song's sections start and puts a Logic marker on each one. Every
boundary is an exact bar line of the exported Logic project.

## How it works

1. **Whole song.** It analyses the full mix when the export has one. Without a full
   mix it sums all the stems into an in-memory mixdown, scaled so it can't clip.
   Suno stems all start at the same moment, so the mixdown shares the source
   timeline.
2. **The Logic bar grid.** The bar lines come from the same tempo map and placement
   the Logic export uses: the detected beats with `--tempo-map`, or one constant BPM.
   They are converted back to source seconds, including the intro bars before the
   first downbeat. A section boundary therefore always lands on a Logic bar.
3. **Features per bar.** Each bar gets the mean of its MFCCs (timbre), chroma
   (harmony) and log RMS (loudness), measured between consecutive bar lines. Each
   group is z-scored over the song so all three count about equally.
4. **Novelty over bars.** At each bar it measures the distance between the mean
   features of up to 4 bars before and 4 bars from that bar on. A section that starts
   at bar *n* gives a peak exactly at *n*.
5. **Stem-entry cues.** For each stem, a frame counts as silent when its RMS is more
   than 40 dB below the stem's peak. A stem that comes in after 2 or more silent bars
   is an entry, and one that drops out for 2 or more bars is an exit. The cue is
   placed where the part reaches its playing level, so a breath before the line
   doesn't count, then snapped to the nearest bar line, so a pickup lands on its bar.
   Vocals, backing vocals and drums entries are strong cues, and so is any bar where 3
   or more stems enter at once.
6. **Boundaries.** Novelty peaks are taken strongest first. A cue within 2 bars of a
   peak moves the boundary onto the cue's bar. A strong entry with no peak nearby is
   still added. No section is shorter than 4 bars, including the first and last.
7. **Labels** (`--section-labels`):
   - `letters` (the default): sections are clustered by their mean timbre and harmony
     features, using cosine distance and average-link clustering with a 0.5 distance
     threshold. Clusters are lettered A, B, C… in order of first appearance, so the
     first section is always A and sections that sound alike share a letter. After Z
     come AA, AB, and so on.
   - `names`: the old heuristic. It uses song-form position (intro, verse, chorus,
     …), then energy, and makes the last section the outro.

## Output

`reports/sections.json` holds the sections in **source time**. The export subtracts
the trim offset when it places the markers. For each section it records:

- `start_time` / `end_time`: source seconds. The first section starts at 0.
- `start_bar` / `end_bar`: Logic bar numbers, both inclusive.
- `source`: the evidence for the boundary, joined with `+`. The tags are `novelty`,
  `stem_entry:<stem>` and `stem_exit:<stem>`, or `start` for the first section.
- `confidence`: the novelty strength relative to the song's strongest peak, plus 0.3
  when a stem cue backs the boundary.

With `--export-logic`, each section becomes a marker named after its label. Letters
are kept as they are ("A", "AB"); names are title-cased ("Verse").

## Example

```bash
suno-to-logic detect-sections /path/to/my-song
suno-to-logic process /path/to/my-song --detect-sections --export-logic
suno-to-logic process /path/to/my-song --detect-sections --section-labels names
```

```
         A     0.0s -    5.8s  bars 1-4     conf=1.00  start
         B     5.8s -   22.1s  bars 5-13    conf=1.00  novelty+stem_entry:drums+...
         C    22.1s -   36.5s  bars 14-21   conf=0.66  novelty+stem_entry:backing_vocals+stem_entry:vocals+...
```
