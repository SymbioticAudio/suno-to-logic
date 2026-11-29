# Suno to Ableton

![Suno to Ableton](assets/suno-to-ableton-header.png)

Turn your Suno AI songs into production-ready Ableton Live sessions. Export stems and MIDI from [suno.ai](https://suno.ai), run one command, and open a fully laid-out `.als` file — every track named, grid-aligned, tempo-matched, and ready to remix.

## What it does

Automates all the tedious work between exporting from Suno and actually producing in Ableton:

- **Stem cleanup** — renames, normalizes, trims silence, and routes each stem to the correct track
- **Tempo and grid alignment** — detects BPM, aligns the first downbeat, and snaps everything to the grid
- **MIDI cleanup** — strips junk notes, fixes quantization, and sets the correct tempo
- **Arrangement detection** — identifies song sections like intro, verse, chorus, and bridge
- **Stem comparison** — evaluates stem quality and picks the cleanest version when alternatives exist
- **Key and harmony correction** — detects the key and fixes wrong notes in MIDI

## Quick start

```bash
# 1. Install prerequisites (Python 3.11+, ffmpeg) — see Installation page
# 2. Install uv
# 3. Clone and install
git clone https://github.com/steven-ahfu/suno-to-ableton.git
cd suno-to-ableton
uv sync

# 4. Export stems from Suno, unzip into a directory

# 5. Process
uv run suno-to-logic process ~/suno-exports/my-song
```

## Acknowledgments

- [suno-to-ableton](https://github.com/steven-ahfu/suno-to-ableton) — the upstream project this is forked from (AGPL-3.0)

## License

See [LICENSE](https://github.com/steven-ahfu/suno-to-ableton/blob/main/LICENSE).
