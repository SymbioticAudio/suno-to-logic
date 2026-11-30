"""A Logic tempo map that follows the song's detected beats.

Pure functions only. Times passed to a `TempoMap` are seconds on the PROJECT
timeline (seconds since tick 0); `build_tempo_map` takes the pipeline's
source-time beats and returns the map plus the region `Placement`.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

import numpy as np

from .logic_timeline import BAR_TICKS, PPQ, Placement, compute_placement

MERGE_BPM = 0.05  # consecutive bars closer than this share one tempo point
MIN_BARS = 3  # fewer detected bars than this -> constant tempo


@dataclass(frozen=True)
class TempoMap:
    """(tick, bpm) points at 960 PPQ, tick 0 first; tempo is constant between points."""

    points: list[tuple[int, float]]
    _ticks: list[int] = field(init=False, repr=False, compare=False)
    _starts: list[float] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        pts = [(int(t), float(b)) for t, b in self.points]
        if not pts or pts[0][0] != 0:
            raise ValueError("a tempo map needs a point at tick 0")
        if any(b <= 0 for _, b in pts):
            raise ValueError("tempo must be positive")
        if any(t1 <= t0 for (t0, _), (t1, _) in zip(pts, pts[1:])):
            raise ValueError("tempo points must have strictly increasing ticks")
        starts = [0.0]
        for (t0, b0), (t1, _) in zip(pts, pts[1:]):
            starts.append(starts[-1] + (t1 - t0) / PPQ * 60.0 / b0)
        object.__setattr__(self, "points", pts)
        object.__setattr__(self, "_ticks", [t for t, _ in pts])
        object.__setattr__(self, "_starts", starts)

    @classmethod
    def constant(cls, bpm: float) -> TempoMap:
        return cls([(0, float(bpm))])

    @property
    def first_bpm(self) -> float:
        return self.points[0][1]

    @property
    def bpm_range(self) -> tuple[float, float]:
        bpms = [b for _, b in self.points]
        return min(bpms), max(bpms)

    def ticks_to_seconds(self, tick: float) -> float:
        i = max(0, bisect.bisect_right(self._ticks, tick) - 1)
        t0, bpm = self.points[i]
        return self._starts[i] + (tick - t0) / PPQ * 60.0 / bpm

    def seconds_to_ticks(self, t_audio: float) -> int:
        i = max(0, bisect.bisect_right(self._starts, t_audio) - 1)
        t0, bpm = self.points[i]
        return round(t0 + (t_audio - self._starts[i]) * bpm / 60.0 * PPQ)


def as_tempo_map(tempo: TempoMap | float) -> TempoMap:
    return tempo if isinstance(tempo, TempoMap) else TempoMap.constant(tempo)


PHASE_TOLERANCE = 0.25  # max distance (in beats) from the running grid to keep a beat
PHASE_FIT_BEATS = 16  # kept beats the running grid is fitted to
# More consecutive off-grid beats than this and the map stops following: the tracker
# has locked onto the off-beats, and re-locking later could land half a beat out.
MAX_OFFGRID_RUN_BEATS = 8


@dataclass
class _Indexing:
    idx: np.ndarray  # admitted beats' indices (downbeat = 0)
    times: np.ndarray  # admitted beats' source times
    candidates: int  # detected beats from the downbeat on
    longest_offgrid_run: int
    stopped: bool  # following stopped at a long off-grid run
    last_beat_s: float | None  # last detected beat


def _index_beats(beat_times: list[float], downbeat_time: float) -> _Indexing:
    """Index the beats from the one nearest the downbeat (index 0) on.

    Each beat's index comes from a running grid: a line fitted to the last
    `PHASE_FIT_BEATS` admitted beats (time vs index), which gives the local period
    and phase. A beat more than `PHASE_TOLERANCE` beats off that grid is rejected.
    A short off-grid run (an off-beat fill) is skipped and indexing re-locks on the
    next on-grid beat; after more than `MAX_OFFGRID_RUN_BEATS` in a row, following
    stops and no later beat is admitted. A missed beat just skips an index.
    """
    beats = np.sort(np.asarray(beat_times, dtype=float))
    if len(beats) == 0:
        return _Indexing(np.array([], dtype=int), np.array([]), 0, 0, False, None)
    beats = beats[int(np.argmin(np.abs(beats - downbeat_time))):]
    last_beat = float(beats[-1])
    if len(beats) < 2:
        return _Indexing(np.array([0]), beats, len(beats), 0, False, last_beat)
    first_period = float(np.median(np.diff(beats)))
    idx, times = [0], [float(beats[0])]
    run = longest = 0
    stopped = False
    for t in beats[1:]:
        if len(idx) < 2:
            period, origin = first_period, times[0]  # grid: time = origin + period * index
        else:
            period, origin = np.polyfit(idx[-PHASE_FIT_BEATS:], times[-PHASE_FIT_BEATS:], 1)
        f = (float(t) - origin) / period  # fractional beat index on the running grid
        n = round(f)
        if abs(f - n) > PHASE_TOLERANCE or n <= idx[-1]:
            run += 1
            longest = max(longest, run)
            if run > MAX_OFFGRID_RUN_BEATS:
                stopped = True
                break
            continue
        run = 0
        idx.append(n)
        times.append(float(t))
    return _Indexing(np.array(idx), np.array(times), len(beats), longest, stopped, last_beat)


def _indexed_beats(beat_times: list[float], downbeat_time: float) -> tuple[np.ndarray, np.ndarray]:
    """(beat index, time) of the admitted beats; see `_index_beats`."""
    ix = _index_beats(beat_times, downbeat_time)
    return ix.idx, ix.times


@dataclass(frozen=True)
class TempoMapReport:
    """How much of the song the tempo map follows (times are source seconds)."""

    followed_until_s: float | None  # last admitted beat
    beats_used: int
    beats_rejected: int  # detected beats from the downbeat on that were not admitted
    longest_offgrid_run: int  # consecutive beats off the running grid
    longest_gap_bars: float  # largest gap between admitted beats, in bars
    longest_gap_at_s: float | None  # the admitted beat that starts that gap
    stopped_early: bool  # stopped at a long off-grid run > 2 bars before the last beat


def tempo_map_report(
    beat_times: list[float], downbeat_time: float, *, beats_per_bar: int = 4
) -> TempoMapReport:
    """Coverage of the map `build_tempo_map` makes from the same beats."""
    ix = _index_beats(beat_times, downbeat_time)
    if len(ix.idx) == 0:
        return TempoMapReport(None, 0, 0, 0, 0.0, None, False)
    gap_beats, gap_at = 0, None
    if len(ix.idx) > 1:
        gaps = np.diff(ix.idx)
        g = int(np.argmax(gaps))
        gap_beats, gap_at = int(gaps[g]), float(ix.times[g])
    followed = float(ix.times[-1])
    period = (
        float(np.polyfit(ix.idx[-PHASE_FIT_BEATS:], ix.times[-PHASE_FIT_BEATS:], 1)[0])
        if len(ix.idx) > 1 else 0.0
    )
    stopped_early = ix.stopped and ix.last_beat_s - followed > 2 * beats_per_bar * period
    return TempoMapReport(
        followed_until_s=followed,
        beats_used=len(ix.idx),
        beats_rejected=ix.candidates - len(ix.idx),
        longest_offgrid_run=ix.longest_offgrid_run,
        longest_gap_bars=gap_beats / beats_per_bar,
        longest_gap_at_s=gap_at,
        stopped_early=bool(stopped_early),
    )


def _bar_lines(idx: np.ndarray, times: np.ndarray, beats_per_bar: int) -> dict[int, float]:
    """Detected bar-line times {bar k: time} (beats whose index is a multiple of the bar)."""
    return {int(i) // beats_per_bar: float(t) for i, t in zip(idx, times) if i % beats_per_bar == 0}


def _smoothed_bar_times(
    idx: np.ndarray, times: np.ndarray, n_bars: int, beats_per_bar: int, smooth_bars: int
) -> np.ndarray:
    """Bar-line times 0..n_bars from a centred, tricube-weighted moving linear fit of
    time vs beat index (LOESS). The kernel reaches `smooth_bars` bars each side, which
    gives an effective (half-weight) span of about `smooth_bars` bars. One bisquare
    robustness pass then down-weights outlying beats (a late fill hit, say)."""
    half = smooth_bars * beats_per_bar
    out = np.empty(n_bars + 1)
    for k in range(n_bars + 1):
        x = idx - k * beats_per_bar
        # Inside a gap of more than a bar between admitted beats (e.g. a drumless
        # breakdown), interpolate between the beats either side: a one-sided fit
        # would extrapolate each edge's tempo and meet in a spike.
        i1 = int(np.searchsorted(x, 0))  # first admitted beat at or after the bar line
        if 0 < i1 < len(x) and x[i1] != 0 and x[i1] - x[i1 - 1] > beats_per_bar:
            x0, x1 = x[i1 - 1], x[i1]
            out[k] = times[i1 - 1] + (times[i1] - times[i1 - 1]) * (-x0) / (x1 - x0)
            continue
        u = np.abs(x) / half
        sel = u < 1
        if sel.sum() < 3:  # too sparse (an edge): extrapolate the nearest beats
            sel = np.argsort(np.abs(x))[:3]
            w = np.ones(3)
        else:
            w = (1 - u[sel] ** 3) ** 3
        xs, ts = x[sel], times[sel]
        slope, intercept = np.polyfit(xs, ts, 1, w=np.sqrt(w))
        resid = np.abs(ts - (slope * xs + intercept))
        scale = 6.0 * float(np.median(resid))
        if scale > 1e-9:  # bisquare reweighting (Cleveland's robust LOESS step)
            robust = np.clip(1 - (resid / scale) ** 2, 0, None) ** 2
            if np.count_nonzero(w * robust) >= 3:
                slope, intercept = np.polyfit(xs, ts, 1, w=np.sqrt(w * robust))
        out[k] = intercept
    return out


def build_tempo_map(
    beat_times: list[float],
    downbeat_time: float,
    offset_seconds: float,
    *,
    beats_per_bar: int = 4,
    smooth_bars: int = 4,
    bpm: float | None = None,
) -> tuple[TempoMap, Placement]:
    """Tempo map and region placement that put every detected bar line on a Logic bar.

    `beat_times` and `downbeat_time` are source-time seconds; `offset_seconds` is the
    trim applied to the audio/MIDI. The detected beat nearest `downbeat_time` is bar 1
    of the song, and its smoothed time lands exactly on bar `intro_bars + 1`. Falls back to a constant `bpm` map (and
    `compute_placement`) with fewer than `MIN_BARS` bars of beats; `bpm` defaults to
    the median beat period's tempo.
    """
    idx, times = _indexed_beats(beat_times, downbeat_time)
    n_bars = int(idx[-1]) // beats_per_bar if len(idx) else 0
    if n_bars < MIN_BARS:
        if bpm is None:
            if len(times) < 2:
                raise ValueError("no BPM given and too few beats to estimate one")
            bpm = 60.0 / float(np.median(np.diff(times)))
        return TempoMap.constant(bpm), compute_placement(downbeat_time, offset_seconds, bpm)

    smoothed = _smoothed_bar_times(idx, times, n_bars, beats_per_bar, smooth_bars)
    # Bar k on the grid should sit at the smoothed bar-k time; `targets` are those
    # times relative to the smoothed downbeat (bar 0).
    targets = smoothed - smoothed[0]
    bar_bpm = [round(240.0 / (targets[k + 1] - targets[k]), 2) for k in range(n_bars)]

    # Merge runs of bars within MERGE_BPM of the run's first bar. Each run's tempo is
    # chosen from where the grid actually is, so rounding and merging never accumulate.
    runs: list[tuple[int, float]] = []  # (first bar, bpm)
    grid = 0.0
    k = 0
    while k < n_bars:
        end = k + 1
        while end < n_bars and abs(bar_bpm[end] - bar_bpm[k]) < MERGE_BPM:
            end += 1
        run_bpm = round(240.0 * (end - k) / (targets[end] - grid), 2)
        if runs and abs(run_bpm - runs[-1][1]) < MERGE_BPM:
            run_bpm = runs[-1][1]  # rounding put it back on the previous tempo
        else:
            runs.append((k, run_bpm))
        grid += 240.0 * (end - k) / run_bpm
        k = end

    first_bpm = runs[0][1]
    # Anchor on the smoothed downbeat, not the raw one, so that beat's own tracker
    # jitter (or a --beat-offset shift between detected beats) isn't a constant
    # offset on every bar line.
    placement = compute_placement(round(float(smoothed[0]), 6), offset_seconds, first_bpm)
    points = [(0, first_bpm)] + [
        ((placement.intro_bars + bar) * BAR_TICKS, b) for bar, b in runs[1:]
    ]
    return TempoMap(points), placement


def grid_error_ms(
    tempo_map: TempoMap,
    placement: Placement,
    beat_times: list[float],
    downbeat_time: float,
    offset_seconds: float,
    *,
    beats_per_bar: int = 4,
) -> float | None:
    """Max |detected bar line - its grid bar line| in ms over the detected bars,
    or None when there are no detected bar lines."""
    idx, times = _indexed_beats(beat_times, downbeat_time)
    bars = _bar_lines(idx, times, beats_per_bar)
    if not bars:
        return None
    region_s = tempo_map.ticks_to_seconds(placement.region_tick)
    worst = 0.0
    for k, t in bars.items():
        grid_s = tempo_map.ticks_to_seconds((placement.intro_bars + k) * BAR_TICKS)
        audio_s = region_s + (t - offset_seconds)
        worst = max(worst, abs(grid_s - audio_s))
    return round(worst * 1000.0, 2)
