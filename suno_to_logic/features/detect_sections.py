"""Find arrangement sections on the Logic bar grid.

Sections are detected bar by bar on the whole song: the full mix when there is
one, else an in-memory mixdown of all the stems. Each bar gets a feature vector
(timbre, harmony, loudness) between consecutive Logic bar lines, a novelty curve
over bars picks the boundaries, and stem entries (a stem that comes in after two
or more silent bars, or drops out) move them onto the bar where the part starts.
Every boundary is therefore an exact Logic bar line, expressed in SOURCE time
(the export's `section_markers` subtracts the trim offset).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from ..config import SunoPrepConfig
from ..logic_timeline import BAR_TICKS, Placement
from ..models import (
    FeatureInvocation,
    ProjectInventory,
    Section,
    SectionDetectionResult,
    SectionLabels,
)
from ..reporting import write_json_report
from ..tempo_map import TempoMap

SR = 22050
HOP = 512
MIN_SECTION_BARS = 4  # also the novelty window on each side of a boundary
CUE_SNAP_BARS = 2  # a stem cue this close to a novelty peak moves the boundary onto it
SILENCE_DB = -40.0  # RMS below the stem's peak by more than this is silent
MIN_SILENT_BARS = 2  # a stem must be silent this long for its return to be a cue
ATTACK_DB = 20.0  # an entry starts where the stem first gets within this of its playing level
ATTACK_BARS = 2  # ... measured over the first (last, for an exit) bars of the part
ENSEMBLE_ENTRY_STEMS = 3  # this many stems entering on one bar is a strong cue too
STRONG_STEMS = frozenset({"vocals", "backing_vocals", "drums"})
METHOD = "bar_novelty+stem_cues"


# --- inputs and the bar grid ---

@dataclass(frozen=True)
class SectionAudio:
    """What to analyse; all files share the source timeline (Suno exports start together)."""

    full_mix: Path | None
    stems: list[tuple[str, Path]] = field(default_factory=list)  # (stem type, path)


@dataclass(frozen=True)
class BarGrid:
    """Logic bar lines in source seconds: `times[i]` starts Logic bar `first_bar + i`;
    the last entry closes the last bar (at or after the end of the audio)."""

    times: np.ndarray
    first_bar: int = 1

    @property
    def n_bars(self) -> int:
        return len(self.times) - 1

    def bar_number(self, i: int) -> int:
        return self.first_bar + int(i)

    def index_of_bar(self, bar: int) -> int:
        return int(bar) - self.first_bar

    def nearest(self, t: float) -> int:
        """Index of the bar line nearest `t` (bar starts only)."""
        return int(np.argmin(np.abs(self.times[:-1] - t)))


def section_audio(inventory: ProjectInventory) -> SectionAudio | None:
    """The whole song: the full mix if there is one (plus the stems, for entry cues),
    else every stem for a mixdown. None when there is no audio."""
    stems = [(f.stem_type.value, f.path) for f in inventory.stems]
    mix = inventory.full_mix.path if inventory.full_mix else None
    if mix is None and not stems:
        return None
    return SectionAudio(full_mix=mix, stems=stems)


def bar_grid(
    tempo_map: TempoMap, placement: Placement, offset_seconds: float, duration: float
) -> BarGrid:
    """The session's bar lines (Logic bar 1 on) mapped back to source time.

    Uses the same tempo map and placement as the export, so a time on this grid
    converts to exactly that Logic bar."""
    region_s = tempo_map.ticks_to_seconds(placement.region_tick)
    times = []
    bar = 0
    while True:
        t = tempo_map.ticks_to_seconds(bar * BAR_TICKS) - region_s + offset_seconds
        times.append(t)
        if t >= duration or bar > 100_000:
            break
        bar += 1
    if len(times) < 2:  # empty audio: one bar
        times.append(tempo_map.ticks_to_seconds(BAR_TICKS) - region_s + offset_seconds)
    return BarGrid(np.array(times), first_bar=1)


# --- audio ---

def _load(path: Path) -> np.ndarray:
    """Mono at `SR`. soundfile first: librosa.load's audioread fallback is only
    needed for formats libsndfile can't read."""
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception:
        y, _ = librosa.load(str(path), sr=SR, mono=True)
        return y
    y = data.mean(axis=1)
    return librosa.resample(y, orig_sr=sr, target_sr=SR) if sr != SR else y


def mixdown(signals: list[np.ndarray]) -> np.ndarray:
    """Sum signals that start together; scaled down if the sum would clip."""
    if not signals:
        return np.zeros(0, dtype=np.float32)
    out = np.zeros(max(len(s) for s in signals), dtype=np.float64)
    for s in signals:
        out[: len(s)] += s
    peak = float(np.max(np.abs(out))) if len(out) else 0.0
    if peak > 1.0:
        out /= peak
    return out.astype(np.float32)


def _bar_frames(grid: BarGrid, n_frames: int) -> list[tuple[int, int]]:
    """Frame span [a, b) of every bar (empty for bars outside the audio)."""
    edges = librosa.time_to_frames(np.clip(grid.times, 0.0, None), sr=SR, hop_length=HOP)
    edges = np.clip(edges, 0, n_frames)
    return [(int(edges[i]), int(edges[i + 1])) for i in range(grid.n_bars)]


def bar_features(y: np.ndarray, grid: BarGrid) -> tuple[np.ndarray, np.ndarray]:
    """(per-bar feature rows, per-bar RMS). Each feature group is z-scored over the
    bars so timbre, harmony and loudness weigh about the same."""
    mfcc = librosa.feature.mfcc(y=y, sr=SR, n_mfcc=20, hop_length=HOP)[1:]
    chroma = librosa.feature.chroma_stft(y=y, sr=SR, hop_length=HOP)
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    n = min(mfcc.shape[1], chroma.shape[1], len(rms))
    spans = _bar_frames(grid, n)
    loud = np.log(rms[:n] + 1e-6)[None, :]
    groups = []
    for g in (mfcc[:, :n], chroma[:, :n], loud):
        rows = np.array([g[:, a:b].mean(axis=1) if b > a else np.full(g.shape[0], np.nan)
                         for a, b in spans])
        groups.append(rows)
    bar_rms = np.array([float(np.sqrt(np.mean(rms[a:b] ** 2))) if b > a else 0.0
                        for a, b in spans])
    feats = []
    for rows in groups:
        ok = ~np.isnan(rows).any(axis=1)
        mu = rows[ok].mean(axis=0) if ok.any() else 0.0
        sd = rows[ok].std(axis=0) + 1e-6 if ok.any() else 1.0
        z = (rows - mu) / sd
        feats.append(z / np.sqrt(rows.shape[1]))  # each group has unit total variance
    return np.nan_to_num(np.hstack(feats)), bar_rms


def bar_novelty(feats: np.ndarray, first: int, window: int = MIN_SECTION_BARS) -> np.ndarray:
    """novelty[i]: distance between the mean features of the bars before bar i and from
    bar i on (up to `window` bars each side, at least 2; bars before `first` are
    outside the audio). A section that starts at bar i peaks exactly at i."""
    n = len(feats)
    nov = np.zeros(n)
    for i in range(first + 2, n - 1):
        w = min(window, i - first, n - i)
        if w < 2:
            continue
        nov[i] = float(np.linalg.norm(feats[i - w:i].mean(axis=0) - feats[i:i + w].mean(axis=0)))
    return nov


# --- stem cues ---

@dataclass(frozen=True)
class StemCue:
    bar: int  # grid index of the bar line
    kind: str  # "entry" | "exit"
    stem: str
    strong: bool

    @property
    def tag(self) -> str:
        return f"stem_{self.kind}:{self.stem}"


def find_stem_cues(
    y: np.ndarray,
    sr: int,
    grid: BarGrid,
    stem: str,
    *,
    silence_db: float = SILENCE_DB,
    min_silent_bars: float = MIN_SILENT_BARS,
) -> list[StemCue]:
    """Bars where `stem` comes in after, or drops out for, `min_silent_bars` or more.

    Silent = frame RMS more than `silence_db` below the stem's peak. Shorter gaps
    are part of the part; an active run shorter than a bar is a blip and ignored.
    The entry is where the stem first comes within `ATTACK_DB` of its level over the
    part's first bars (so a quiet breath before the line doesn't count), and the exit
    is the mirror; each is snapped to the nearest bar line (a pickup lands on its bar).
    Entries of vocals, backing vocals and drums are strong cues."""
    if len(y) == 0:
        return []
    hop = HOP
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    peak = float(np.max(rms))
    if peak <= 0:
        return []
    db = 20 * np.log10(rms / peak + 1e-12)
    active = db > silence_db
    frame_s = hop / sr
    bar_s = float(np.median(np.diff(grid.times)))
    long_silence = (min_silent_bars - 0.25) * bar_s  # frame smearing shortens a gap a little

    def runs(mask: np.ndarray) -> list[tuple[int, int]]:
        d = np.diff(np.concatenate([[0], mask.astype(int), [0]]))
        return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))

    on = np.ones(len(active), dtype=bool)
    for a, b in runs(~active):
        if (b - a) * frame_s >= long_silence:
            on[a:b] = False
    for a, b in runs(on):
        if (b - a) * frame_s < bar_s:
            on[a:b] = False

    edge = max(1, int(round(ATTACK_BARS * bar_s / frame_s)))

    def level(seg: np.ndarray) -> float:
        loud = seg[seg > silence_db]
        return float(np.median(loud)) if len(loud) else silence_db

    cues: dict[tuple[int, str], StemCue] = {}
    for a, b in runs(on):
        if a > 0:
            # The part starts where it first comes near its playing level, not at a
            # breath or a noise a bar before it.
            head = db[a:min(b, a + edge)]
            start = a + int(np.argmax(head >= level(head) - ATTACK_DB))
            i = grid.nearest(start * frame_s)
            cues[(i, "entry")] = StemCue(i, "entry", stem, stem in STRONG_STEMS)
        if b < len(on):
            tail = db[max(a, b - edge):b]
            end = b - int(np.argmax(tail[::-1] >= level(tail) - ATTACK_DB))
            i = grid.nearest(end * frame_s)
            cues[(i, "exit")] = StemCue(i, "exit", stem, False)
    return sorted(cues.values(), key=lambda c: (c.bar, c.kind))


# --- boundaries ---

@dataclass
class Boundary:
    bar: int  # grid index
    strength: float  # novelty at the boundary, 0..1 of the song's peak novelty
    evidence: list[str]

    @property
    def source(self) -> str:
        return "+".join(self.evidence)


def _peaks(nov: np.ndarray, radius: int = 2) -> list[int]:
    """Local maxima (within `radius` bars) that stand out from the curve."""
    if not np.any(nov > 0):
        return []
    vals = nov[nov > 0]
    thresh = max(float(np.median(vals) + 0.5 * np.std(vals)), 0.25 * float(nov.max()))
    out = []
    for i in range(len(nov)):
        lo, hi = max(0, i - radius), min(len(nov), i + radius + 1)
        if nov[i] >= thresh and nov[i] == nov[lo:hi].max():
            if not out or i - out[-1] > radius:  # plateau: keep its first bar
                out.append(i)
    return out


def choose_boundaries(
    nov: np.ndarray, cues: list[StemCue], first: int, n_bars: int,
    min_bars: int = MIN_SECTION_BARS,
) -> list[Boundary]:
    """Novelty peaks, moved onto a stem cue within `CUE_SNAP_BARS`, then strong
    entries (vocals, backing vocals or drums, or `ENSEMBLE_ENTRY_STEMS` stems on one
    bar) at least `min_bars` from every other boundary. Every
    section, the first and last included, is at least `min_bars` long."""
    # Only bars that can start a section count (this also drops the jump into the
    # song at its first bars, which would otherwise set the scale for every peak).
    nov = nov.copy()
    nov[: first + min_bars] = 0.0
    nov[max(0, n_bars - min_bars + 1):] = 0.0
    top = float(nov.max()) if len(nov) and nov.max() > 0 else 1.0
    by_bar: dict[int, list[StemCue]] = {}
    for c in cues:
        by_bar.setdefault(c.bar, []).append(c)

    def tags(bar: int) -> list[str]:
        cs = sorted(by_bar.get(bar, []), key=lambda c: (not c.strong, c.kind, c.stem))
        return [c.tag for c in cs]

    def fits(bar: int, chosen: list[Boundary]) -> bool:
        return (bar - first >= min_bars and n_bars - bar >= min_bars
                and all(abs(bar - b.bar) >= min_bars for b in chosen))

    def strong_entry(cs: list[StemCue]) -> bool:
        entries = {c.stem for c in cs if c.kind == "entry"}
        return any(c.strong for c in cs) or len(entries) >= ENSEMBLE_ENTRY_STEMS

    chosen: list[Boundary] = []
    for p in sorted(_peaks(nov), key=lambda i: -nov[i]):
        near = [b for b in by_bar if abs(b - p) <= CUE_SNAP_BARS]
        if near:
            # Prefer a strong cue, then the nearest, then the earlier bar.
            bar = min(near, key=lambda b: (not strong_entry(by_bar[b]), abs(b - p), b))
            cand = Boundary(bar, nov[p] / top, ["novelty"] + tags(bar))
        else:
            cand = Boundary(p, nov[p] / top, ["novelty"])
        if fits(cand.bar, chosen):
            chosen.append(cand)
    for bar in sorted(b for b, cs in by_bar.items() if strong_entry(cs)):
        if fits(bar, chosen):
            chosen.append(Boundary(bar, nov[bar] / top, tags(bar)))
    return sorted(chosen, key=lambda b: b.bar)


# --- labels (swappable) ---

@dataclass(frozen=True)
class SectionSpan:
    """What a labeler sees of one section."""

    bars: int
    energy: float  # mean bar RMS of the analysed audio
    features: np.ndarray  # mean bar timbre + harmony vector (no loudness)


LETTER_DISTANCE = 0.5  # cosine distance under which two sections share a letter


def _letters(i: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA, 27 -> AB, ..."""
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(ord("A") + r) + out
    return out


def _similarity_letters(spans: list[SectionSpan]) -> list[str]:
    """Agglomerative (average-link) clusters of the sections' mean features by
    cosine distance; clusters are lettered in order of first appearance."""
    if len(spans) < 2:
        return ["A"] * len(spans)
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import pdist

    x = np.array([s.features for s in spans], dtype=float)
    dist = np.nan_to_num(pdist(x, metric="cosine"), nan=1.0)  # a zero vector matches nothing
    clusters = fcluster(linkage(dist, method="average"), t=LETTER_DISTANCE, criterion="distance")
    order: dict[int, str] = {}
    return [order.setdefault(c, _letters(len(order))) for c in clusters]


_SECTION_LABELS = ["intro", "verse", "chorus", "verse", "chorus", "bridge", "chorus", "outro"]


def _song_form_names(spans: list[SectionSpan]) -> list[str]:
    """The usual song form by position, then louder = chorus; a short first section
    is the intro and the last is the outro."""
    median = float(np.median([s.energy for s in spans]))
    labels = []
    for i, s in enumerate(spans):
        if i < len(_SECTION_LABELS):
            label = _SECTION_LABELS[i]
        else:
            label = "chorus" if s.energy > median else "verse"
        if i == 0 and s.bars < 8:
            label = "intro"
        if i == len(spans) - 1 and len(spans) > 1:
            label = "outro"
        labels.append(label)
    return labels


def label_sections(
    spans: list[SectionSpan], mode: SectionLabels = SectionLabels.LETTERS
) -> list[str]:
    """One label per section: similarity letters (default) or song-form names."""
    if not spans:
        return []
    if SectionLabels(mode) is SectionLabels.NAMES:
        return _song_form_names(spans)
    return _similarity_letters(spans)


# --- detection ---

def _confidence(b: Boundary | None) -> float:
    """Novelty strength (0..1 of the song's peak), +0.3 when a stem cue backs it."""
    if b is None:
        return 1.0
    cue = any(e.startswith("stem_") for e in b.evidence)
    return round(min(1.0, b.strength + (0.3 if cue else 0.0)), 2)


def detect_sections(
    audio: SectionAudio,
    tempo_map: TempoMap,
    placement: Placement,
    offset_seconds: float,
    config: SunoPrepConfig | None = None,
    *,
    labels: SectionLabels | None = None,
) -> SectionDetectionResult:
    """Sections on the session's bar grid; times are source seconds. `labels`
    defaults to the config's `section_labels` (similarity letters)."""
    if labels is None:
        labels = config.section_labels if config is not None else SectionLabels.LETTERS
    stems = [(name, _load(p)) for name, p in audio.stems]
    if audio.full_mix is not None:
        y = _load(audio.full_mix)
    elif stems:
        y = mixdown([s for _, s in stems])
    else:
        raise ValueError("no audio to detect sections on")
    duration = len(y) / SR
    grid = bar_grid(tempo_map, placement, offset_seconds, duration)
    first = int(np.argmax(grid.times[1:] > 0.0))  # the bar that contains time 0

    feats, bar_rms = bar_features(y, grid)
    nov = bar_novelty(feats, first)
    cues = [c for name, s in stems for c in find_stem_cues(s, SR, grid, name)]
    bounds = choose_boundaries(nov, cues, first, grid.n_bars)

    starts = [first] + [b.bar for b in bounds]
    ends = starts[1:] + [grid.n_bars]
    timbre_harmony = feats[:, :-1]  # the last column is loudness
    spans = [
        SectionSpan(e - s, float(np.mean(bar_rms[s:e])), timbre_harmony[s:e].mean(axis=0))
        for s, e in zip(starts, ends)
    ]
    names = label_sections(spans, labels)
    sections = []
    for k, (s, e) in enumerate(zip(starts, ends)):
        b = bounds[k - 1] if k else None
        sections.append(Section(
            label=names[k],
            start_time=0.0 if k == 0 else round(float(grid.times[s]), 6),
            end_time=round(duration, 6) if e == grid.n_bars else round(float(grid.times[e]), 6),
            start_bar=grid.bar_number(s),
            end_bar=grid.bar_number(e - 1),
            confidence=_confidence(b),
            source=b.source if b else "start",
        ))
    return SectionDetectionResult(sections=sections, method=METHOD)


def run_detect_sections(
    audio: SectionAudio,
    tempo_map: TempoMap,
    placement: Placement,
    offset_seconds: float,
    config: SunoPrepConfig,
) -> tuple[SectionDetectionResult, FeatureInvocation]:
    """Entry point for detect-sections: writes reports/sections.json (source time)."""
    invocation = FeatureInvocation(feature="detect_sections", mode="report")
    try:
        result = detect_sections(audio, tempo_map, placement, offset_seconds, config)
        if not config.dry_run:
            write_json_report(json.loads(result.model_dump_json()), "sections.json", config)
            invocation.output_files.append(config.reports_dir / "sections.json")
        invocation.recommendation = f"{len(result.sections)} sections detected"
        if result.sections:
            invocation.recommendation += ": " + ", ".join(
                f"{s.label}@bar {s.start_bar}" for s in result.sections
            )
    except Exception as e:
        invocation.warnings.append(f"detect-sections failed: {e}")
        result = SectionDetectionResult()
    return result, invocation
