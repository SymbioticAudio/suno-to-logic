"""Unit tests for the song-following tempo map (synthetic beats only)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from suno_to_logic.logic_timeline import BAR_TICKS, PPQ, compute_placement
from suno_to_logic.tempo_map import (
    MAX_OFFGRID_RUN_BEATS,
    TempoMap,
    build_tempo_map,
    grid_error_ms,
    tempo_map_report,
)


def _ramp_beats(bpm0: float, bpm1: float, duration: float, start: float = 0.0) -> np.ndarray:
    """Beat times for a tempo that ramps linearly in time from bpm0 to bpm1."""
    beats, t = [], start
    while t < start + duration:
        beats.append(t)
        frac = (t - start) / duration
        t += 60.0 / (bpm0 + (bpm1 - bpm0) * frac)
    return np.array(beats)


# --- TempoMap ---

def test_constant_map_matches_constant_formula():
    m = TempoMap.constant(120)
    assert m.points == [(0, 120.0)]
    assert m.seconds_to_ticks(1.0) == 1920
    assert m.ticks_to_seconds(1920) == pytest.approx(1.0)
    assert m.first_bpm == 120.0


def test_piecewise_conversion():
    # 4 beats at 120 (2 s), then 140 BPM.
    m = TempoMap([(0, 120.0), (4 * PPQ, 140.0)])
    assert m.ticks_to_seconds(4 * PPQ) == pytest.approx(2.0)
    assert m.ticks_to_seconds(4 * PPQ + PPQ) == pytest.approx(2.0 + 60 / 140)
    assert m.seconds_to_ticks(2.0 + 60 / 140) == 5 * PPQ
    assert m.seconds_to_ticks(1.0) == 2 * PPQ
    # Before tick 0 the first tempo is extrapolated.
    assert m.seconds_to_ticks(-0.5) == -PPQ


def test_round_trip_within_one_tick():
    m = TempoMap([(0, 132.7), (BAR_TICKS * 5, 133.1), (BAR_TICKS * 9, 134.62), (BAR_TICKS * 30, 131.0)])
    for tick in range(0, BAR_TICKS * 40, 997):
        assert abs(m.seconds_to_ticks(m.ticks_to_seconds(tick)) - tick) <= 1
    for s in np.linspace(0, 80, 413):
        assert abs(m.ticks_to_seconds(m.seconds_to_ticks(s)) - s) <= 60 / 131 / PPQ


def test_map_validates_points():
    with pytest.raises(ValueError):
        TempoMap([])
    with pytest.raises(ValueError):
        TempoMap([(10, 120.0)])
    with pytest.raises(ValueError):
        TempoMap([(0, 120.0), (0, 121.0)])


# --- build_tempo_map ---

def test_ramp_with_jitter_stays_on_the_grid():
    rng = np.random.default_rng(7)
    downbeat, offset = 7.5, 0.25
    true = _ramp_beats(132.0, 135.0, 180.0, start=downbeat)
    # Some pre-downbeat beats the tracker found in the intro too.
    intro = downbeat - np.arange(1, 9) * 60 / 132.0
    detected = np.sort(np.concatenate([intro, true]) + rng.uniform(-0.008, 0.008, len(intro) + len(true)))

    tm, placement = build_tempo_map(list(detected), downbeat, offset)

    assert tm.points[0][0] == 0
    assert len(tm.points) > 3
    # Intro keeps the existing placement rule: the first downbeat on a bar line. The
    # anchor is the smoothed bar-0 time, so the TRUE downbeat lands within a few ms.
    d = downbeat - offset
    first_bar_s = 240 / tm.first_bpm
    assert placement.intro_bars == math.ceil(d / first_bar_s)
    assert placement.downbeat_bar == placement.intro_bars + 1
    region_s = tm.ticks_to_seconds(placement.region_tick)
    bar_s = tm.ticks_to_seconds(placement.intro_bars * BAR_TICKS)
    assert abs(region_s + d - bar_s) < 0.005

    # Every true bar line maps to within 15 ms of its bar's grid time.
    bar_lines = true[::4]
    for k, t in enumerate(bar_lines):
        grid_s = tm.ticks_to_seconds((placement.intro_bars + k) * BAR_TICKS) - region_s + offset
        assert abs(grid_s - t) < 0.015, f"bar {k}: {abs(grid_s - t) * 1000:.1f} ms"

    # Per-bar BPM is monotone within noise and spans the ramp.
    per_bar = _per_bar_bpm(tm, placement.intro_bars, len(bar_lines) - 1)
    assert per_bar[0] == pytest.approx(132.0, abs=0.3)
    assert per_bar[-1] == pytest.approx(135.0, abs=0.3)
    running_max = np.maximum.accumulate(per_bar)
    assert float(np.max(running_max - per_bar)) < 0.3

    # The detected (jittered) bar lines are within jitter of the grid.
    assert grid_error_ms(tm, placement, list(detected), downbeat, offset) < 15.0


def _per_bar_bpm(tm: TempoMap, intro_bars: int, n_bars: int) -> np.ndarray:
    return np.array([
        240 / (tm.ticks_to_seconds((intro_bars + k + 1) * BAR_TICKS)
               - tm.ticks_to_seconds((intro_bars + k) * BAR_TICKS))
        for k in range(n_bars)
    ])


def test_constant_tempo_collapses_to_one_point():
    beats = list(np.arange(200) * 60 / 128.0 + 3.0)
    tm, placement = build_tempo_map(beats, 3.0, 0.5)
    assert tm.points == [(0, 128.0)]
    assert placement == compute_placement(3.0, 0.5, 128.0)
    assert grid_error_ms(tm, placement, beats, 3.0, 0.5) < 1.0


def test_tempo_rounded_and_held_after_last_bar():
    beats = list(_ramp_beats(120.0, 126.0, 60.0, start=0.0))
    tm, placement = build_tempo_map(beats, 0.0, 0.0)
    for _tick, bpm in tm.points:
        assert bpm == round(bpm, 2)
    last_tick, last_bpm = tm.points[-1]
    far = BAR_TICKS * 1000
    assert tm.ticks_to_seconds(far) - tm.ticks_to_seconds(far - PPQ) == pytest.approx(60 / last_bpm)
    # Consecutive points differ by at least the merge threshold.
    for (_, a), (_, b) in zip(tm.points, tm.points[1:]):
        assert abs(a - b) >= 0.05 - 1e-9


def test_dropped_and_extra_beats_keep_bar_phase():
    true = _ramp_beats(130.0, 134.0, 120.0, start=2.0)
    detected = list(np.delete(true, [41, 90, 91]))  # tracker missed some beats
    detected.append(float(true[60] + 0.5 * (true[61] - true[60])))  # and found an off-beat
    tm, placement = build_tempo_map(sorted(detected), 2.0, 0.0)
    region_s = tm.ticks_to_seconds(placement.region_tick)
    for k, t in enumerate(true[::4]):
        grid_s = tm.ticks_to_seconds((placement.intro_bars + k) * BAR_TICKS) - region_s
        assert abs(grid_s - t) < 0.015


def test_downbeat_is_nearest_beat_and_anchors_placement():
    beats = list(np.arange(100) * 0.5)  # 120 BPM
    # e.g. a --beat-offset shift that doesn't land exactly on a detected beat
    tm, placement = build_tempo_map(beats, 2.07, 0.0)
    assert tm.points == [(0, 120.0)]
    assert placement == compute_placement(2.0, 0.0, 120.0)


def test_jittered_downbeat_does_not_offset_the_grid():
    beats = np.arange(200) * 60 / 128.0 + 3.0
    jittered = beats.copy()
    jittered[0] += 0.008  # the tracker put the downbeat beat itself 8 ms late
    tm, placement = build_tempo_map(list(jittered), float(jittered[0]), 0.0)
    region_s = tm.ticks_to_seconds(placement.region_tick)
    for k, t in enumerate(beats[::4]):
        grid_s = tm.ticks_to_seconds((placement.intro_bars + k) * BAR_TICKS) - region_s
        assert abs(grid_s - t) < 0.002


def test_offbeat_excursion_does_not_shift_later_bars():
    bpm = 133.0
    period = 60 / bpm
    true = np.arange(320) * period + 4.0
    det = np.concatenate([true[:100], true[100:108] + period / 2, true[108:]])
    tm, placement = build_tempo_map(list(det), 4.0, 0.0)

    region_s = tm.ticks_to_seconds(placement.region_tick)
    errors = [
        abs(tm.ticks_to_seconds((placement.intro_bars + k) * BAR_TICKS) - region_s - t)
        for k, t in enumerate(true[::4])
    ]
    assert max(errors) < 0.015
    assert all(abs(b - bpm) <= 0.5 for _, b in tm.points), tm.points
    reported = grid_error_ms(tm, placement, list(det), 4.0, 0.0)
    assert reported == pytest.approx(max(errors) * 1000, abs=1.0)


def test_offbeat_excursion_reported_honestly_with_a_constant_map():
    # The error metric uses the same indexing; it must not hide a one-beat shift.
    period = 60 / 133.0
    true = np.arange(320) * period + 4.0
    det = np.concatenate([true[:100], true[100:108] + period / 2, true[108:]])
    wrong = TempoMap.constant(133.0 * 1.01)  # drifts ~1 % -> > 100 ms by the end
    p = compute_placement(4.0, 0.0, 133.0 * 1.01)
    region_s = wrong.ticks_to_seconds(p.region_tick)
    own = max(
        abs(wrong.ticks_to_seconds((p.intro_bars + k) * BAR_TICKS) - region_s - t)
        for k, t in enumerate(true[::4])
    )
    assert grid_error_ms(wrong, p, list(det), 4.0, 0.0) == pytest.approx(own * 1000, abs=1.0)


def test_single_outlier_beat_does_not_spike_a_bar():
    bpm = 128.0
    beats = np.arange(200) * 60 / bpm + 3.0
    beats[50] += 0.040  # one drum-fill hit 40 ms late
    tm, placement = build_tempo_map(list(beats), 3.0, 0.0)
    per_bar = _per_bar_bpm(tm, placement.intro_bars, 49)
    assert np.all(np.abs(per_bar - bpm) < 0.1), per_bar[8:18]
    assert tm.points == [(0, bpm)]  # the outlier is weighted out entirely


def test_falls_back_to_constant_with_too_few_bars():
    beats = [1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5]  # 2 bars
    tm, placement = build_tempo_map(beats, 1.0, 0.0, bpm=121.0)
    assert tm.points == [(0, 121.0)]
    assert placement == compute_placement(1.0, 0.0, 121.0)
    tm, placement = build_tempo_map([], 1.0, 0.0, bpm=121.0)
    assert tm.points == [(0, 121.0)]


def test_fallback_without_bpm_raises():
    with pytest.raises(ValueError):
        build_tempo_map([], 1.0, 0.0)


def test_grid_error_without_beats_is_none():
    tm = TempoMap.constant(120)
    assert grid_error_ms(tm, compute_placement(0, 0, 120), [], 0.0, 0.0) is None


def test_constant_map_shows_drift_on_ramp():
    beats = list(_ramp_beats(132.0, 135.0, 120.0, start=1.0))
    tm = TempoMap.constant(133.5)
    placement = compute_placement(1.0, 0.0, 133.5)
    assert grid_error_ms(tm, placement, beats, 1.0, 0.0) > 50.0


# --- Coverage: long off-beat runs and gaps ---

def _linspace_ramp(b0: float, b1: float, n: int, start: float) -> np.ndarray:
    bpms = np.linspace(b0, b1, n)
    return start + np.concatenate([[0], np.cumsum(60 / bpms[:-1])])


def _permanent_offbeat_song():
    period = 60 / 133
    steady = np.arange(200) * period + 4.0
    ramp = _linspace_ramp(133, 136, 200, steady[-1] + period)
    true = np.concatenate([steady, ramp])
    per = np.diff(true, append=true[-1] + 60 / 136)
    det = np.concatenate([steady, true[200:] + per[200:] / 2])  # tracker locks onto off-beats
    return true, det


def test_long_offbeat_run_stops_following():
    true, det = _permanent_offbeat_song()
    tm, placement = build_tempo_map(list(det), 4.0, 0.0)
    assert all(133 - 0.5 <= b <= 136 + 0.5 for _, b in tm.points), tm.points
    # The map holds the last tempo after following stops: the true first 200 beats fit.
    region_s = tm.ticks_to_seconds(placement.region_tick)
    for k, t in enumerate(true[:200:4]):
        grid_s = tm.ticks_to_seconds((placement.intro_bars + k) * BAR_TICKS) - region_s
        assert abs(grid_s - t) < 0.015

    report = tempo_map_report(list(det), 4.0)
    assert report.followed_until_s == pytest.approx(true[199])
    assert report.stopped_early
    assert report.beats_used == 200
    assert report.beats_rejected == 200
    assert report.longest_offgrid_run == MAX_OFFGRID_RUN_BEATS + 1
    # The grid error covers admitted bars only, and they are on the grid.
    assert grid_error_ms(tm, placement, list(det), 4.0, 0.0) < 1.0


def test_short_offbeat_run_relocks():
    period = 60 / 133.0
    true = np.arange(320) * period + 4.0
    det = np.concatenate([true[:100], true[100:108] + period / 2, true[108:]])
    report = tempo_map_report(list(det), 4.0)
    assert MAX_OFFGRID_RUN_BEATS == 8
    assert not report.stopped_early
    assert report.followed_until_s == pytest.approx(true[-1])
    assert report.beats_used == 312
    assert report.beats_rejected == 8
    assert report.longest_offgrid_run == 8
    assert report.longest_gap_bars == pytest.approx(9 / 4)


def test_gap_is_reported_and_interpolated():
    period = 60 / 133.0
    true = np.arange(300) * period + 4.0
    det = np.concatenate([true[:86], true[150:]])  # a 64-beat drumless breakdown
    report = tempo_map_report(list(det), 4.0)
    assert report.longest_gap_bars == pytest.approx(65 / 4)  # beat 85 to beat 150
    assert report.longest_gap_at_s == pytest.approx(true[85])
    assert not report.stopped_early
    # Across the gap the tempo is interpolated, not extrapolated into a spike.
    tm, _ = build_tempo_map(list(det), 4.0, 0.0)
    assert tm.points == [(0, 133.0)]


def test_report_without_beats():
    report = tempo_map_report([], 0.0)
    assert report.followed_until_s is None
    assert report.beats_used == 0
    assert not report.stopped_early
