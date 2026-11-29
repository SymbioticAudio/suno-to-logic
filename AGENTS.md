# AGENTS entrypoint
This tracked file is a lightweight pointer.
## Source of truth
If `.agents/AGENTS.md` exists locally, read and follow it first. That private
file is the authoritative instruction set for this repository.
## Fallback behavior
If `.agents/AGENTS.md` is missing, use `README.md`, `package.json` scripts, and
inline code comments as the baseline guidance.

## Project overview
`suno-to-logic` preprocesses Suno stem and MIDI exports and writes native Logic
Pro `.logicx` projects (`--export-logic`, or `export-logic` on processed output)
using LogicProFormatWriter. `--format aaf` writes an AAF plus a MIDI file as a
fallback. It is a fork of steven-ahfu/suno-to-ableton (AGPL-3.0); the Ableton
export was removed. See `docs/logic-export.md`.
