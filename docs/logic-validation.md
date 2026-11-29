# Checking an export in Logic Pro

Use this checklist on the Mac with Logic Pro 13. Run it first on the smoke
project, then on a real song.

## Smoke project

Make it with `suno-to-logic logic-smoke <folder>`, copy
`suno-to-logic smoke.logicx` to the Mac, and double-click it.

1. The project opens without a "repair" or "damaged file" message. A message
   saying it was made with an older version of Logic is fine.
2. The tempo in the control bar reads 120.
3. The tracks are in this order: MIDI tracks first, then audio tracks. Here that
   means "Smoke MIDI" on top, then "Smoke Audio".
4. Press play. Each click in the audio lines up with a MIDI note and with each
   beat; the first click is right on bar 1, and the clicks stop at the end of bar 4.
5. The marker "Start" sits at bar 1 and "Bar 3" sits at bar 3.

## Real song

Export a song, copy its `.logicx` to the Mac, and open it.

1. The project opens without a "repair" or "damaged file" message. A message
   saying it was made with an older version of Logic is fine.
2. The tempo reads the song's BPM.
3. The tracks are named after their stems and are in this order: MIDI tracks
   first, then audio tracks in the usual stem order, with "Reference Mix" last.
4. The audio lines up with the MIDI notes and the bar lines.
5. The section markers sit at the right bars.
6. The song's first downbeat lands exactly on bar `downbeat_bar` (shown in the
   export report).
7. Jump to the end of the song: the drums still hit on the grid.

## AAF fallback

Only needed if you exported with `--format aaf`. In Logic, import the
`(Logic).mid` file first, because it sets the tempo and markers. Then import the
`.aaf` file.

1. The tempo and markers match the real-song checklist above.
2. The audio tracks are present and line up with the MIDI notes and bar lines.
3. Every stem plays in stereo. A stem that plays on one side only is a bug.
