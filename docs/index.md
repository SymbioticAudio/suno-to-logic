# Suno to Logic

Turn your Suno AI songs into production-ready Logic Pro projects. Export stems and MIDI from [suno.ai](https://suno.ai), run one command, and open a native `.logicx` project with every track named, tempo-matched, and laid out on the bar grid.

## What it does

Automates all the tedious work between exporting from Suno and actually producing in Logic Pro:

- **Stem cleanup** — renames, normalizes, trims silence, and routes each stem to the correct track
- **Tempo and grid alignment** — detects BPM and puts the first downbeat on a bar line
- **MIDI cleanup** — strips junk notes, fixes quantization, and sets the correct tempo
- **Arrangement detection** — identifies song sections like intro, verse, chorus, and bridge
- **Stem comparison** — evaluates stem quality and picks the cleanest version when alternatives exist
- **Key and harmony correction** — detects the key and fixes wrong notes in MIDI
- **Logic export** — writes a `.logicx` project with MIDI tracks, audio tracks, tempo, and section markers; see [Logic Export](logic-export.md)

## Quick start

```bash
# 1. Install prerequisites (Python 3.11+, ffmpeg) — see Installation page
# 2. Install uv
# 3. Clone and install
git clone <your-repo-url>
cd suno-to-logic
uv sync

# 4. Export stems from Suno, unzip into a directory

# 5. Process
uv run suno-to-logic process ~/suno-exports/my-song --export-logic
```

The project is written to `processed/<Song Title>.logicx`. See [Logic Export](logic-export.md).

## Credits

- [steven-ahfu/suno-to-ableton](https://github.com/steven-ahfu/suno-to-ableton) — the upstream project this is forked from (AGPL-3.0)
- [jonkubis/LogicProFormatWriter](https://github.com/jonkubis/LogicProFormatWriter) — writes the `.logicx` projects (MIT)

## License

AGPL-3.0, the same as the upstream project. See [LICENSE](https://github.com/steven-ahfu/suno-to-ableton/blob/main/LICENSE).
