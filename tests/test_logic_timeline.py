from pathlib import Path

from suno_to_logic.logic_timeline import (
    AUDIO_ORDER,
    Placement,
    audio_track_name,
    compute_placement,
    dedupe_track_names,
    midi_track_name,
    logic_track_layout,
    order_stems,
    output_bundle_name,
    section_markers,
    seconds_to_ticks,
    select_midi_variant,
)
from suno_to_logic.models import ProcessedFile, Section, StemType


def test_seconds_to_ticks():
    assert seconds_to_ticks(1.0, 120) == 1920
    assert seconds_to_ticks(0.25, 128) == 512


def test_placement_with_intro():
    p = compute_placement(downbeat_time=7.0, offset_seconds=1.0, bpm=120)
    assert (p.intro_bars, p.region_tick, p.downbeat_bar) == (3, 0, 4)
    p = compute_placement(5.5, 0.5, 120)
    assert (p.intro_bars, p.region_tick, p.downbeat_bar) == (3, 1920, 4)


def test_placement_zero_intro():
    for args in [(2.0, 2.0, 120), (1.0, 2.0, 120)]:
        p = compute_placement(*args)
        assert (p.intro_bars, p.region_tick, p.downbeat_bar) == (0, 0, 1)


def _sec(label, start):
    return Section(label=label, start_time=start, end_time=start + 1)


def test_section_markers_offset_and_snap():
    p = Placement(downbeat_offset_s=0.0, intro_bars=0, region_tick=1920, downbeat_bar=1)
    out = section_markers([_sec("intro", 0.0), _sec("verse", 6.6)], 0.5, p, 120)
    assert out == [(0, "Intro"), (15360, "Verse")]


def test_markers_round_half_up_dedupe_sorted():
    p = Placement(0.0, 0, 0, 1)
    # 1920 ticks is exactly half a bar -> rounds up to 3840
    out = section_markers([_sec("b", 1.0), _sec("a", 1.0), _sec("z", 0.0)], 0.0, p, 120)
    assert out == [(0, "Z"), (3840, "B")]


def test_markers_empty():
    p = Placement(0.0, 0, 0, 1)
    assert section_markers([], 0.0, p, 120) == []


def test_select_midi_variant(tmp_path):
    cleaned = tmp_path / "song.mid"
    requantized = tmp_path / "song.requantized.mid"
    repaired = tmp_path / "song.repaired.mid"
    for p in (cleaned, requantized, repaired):
        p.write_bytes(b"")
    assert select_midi_variant(cleaned, set()) == cleaned
    assert select_midi_variant(cleaned, {requantized}) == requantized
    assert select_midi_variant(cleaned, {requantized, repaired}) == repaired


def test_select_midi_variant_ignores_stale_files(tmp_path):
    # Variants left on disk by an earlier run are not this run's output.
    cleaned = tmp_path / "song.mid"
    for name in ("song.mid", "song.repaired.mid", "song.requantized.mid"):
        (tmp_path / name).write_bytes(b"")
    assert select_midi_variant(cleaned, set()) == cleaned
    other = tmp_path / "other.repaired.mid"
    assert select_midi_variant(cleaned, {other}) == cleaned


def test_order_stems():
    def pf(t):
        return ProcessedFile(output_path=Path(f"{t.value}.wav"), stem_type=t)

    files = [pf(StemType.DRUMS), pf(StemType.FX), pf(StemType.VOCALS), pf(StemType.BASS)]
    assert [f.stem_type for f in order_stems(files)] == [
        StemType.VOCALS, StemType.DRUMS, StemType.BASS, StemType.FX,
    ]


def test_order_stems_stable_within_type():
    a = ProcessedFile(output_path=Path("a.wav"), stem_type=StemType.DRUMS)
    b = ProcessedFile(output_path=Path("b.wav"), stem_type=StemType.DRUMS)
    assert order_stems([a, b]) == [a, b]


def _pf(t, name=""):
    return ProcessedFile(output_path=Path(f"{t.value}{name}.mid"), stem_type=t, source_name=name)


def _types(files):
    return [f.stem_type for f in files]


def test_layout_pairs_first_type_with_both_then_midi_then_audio():
    S = StemType
    audio = [_pf(S.FULL_MIX), _pf(S.BASS), _pf(S.VOCALS), _pf(S.DRUMS)]
    midi = [_pf(S.GUITAR), _pf(S.BASS), _pf(S.PIANO), _pf(S.DRUMS)]
    midi_order, audio_order = logic_track_layout(audio, midi)
    # Drums is the first canonical type with both a MIDI part and an audio stem.
    assert _types(midi_order) == [S.DRUMS, S.BASS, S.GUITAR, S.PIANO]
    assert _types(audio_order) == [S.DRUMS, S.VOCALS, S.BASS, S.FULL_MIX]


def test_layout_without_a_matching_type_uses_canonical_firsts():
    S = StemType
    midi_order, audio_order = logic_track_layout(
        [_pf(S.FULL_MIX), _pf(S.BASS)], [_pf(S.PIANO), _pf(S.GUITAR)]
    )
    assert _types(midi_order) == [S.GUITAR, S.PIANO]
    assert _types(audio_order) == [S.BASS, S.FULL_MIX]


def test_layout_never_pairs_other_parts():
    # An OTHER MIDI part ("MIDI (Song)") and an OTHER audio stem ("Choir") aren't a pair.
    S = StemType
    midi_order, audio_order = logic_track_layout(
        [_pf(S.OTHER, "3 Choir"), _pf(S.VOCALS)], [_pf(S.OTHER), _pf(S.BASS)]
    )
    assert _types(midi_order) == [S.BASS, S.OTHER]
    assert _types(audio_order) == [S.VOCALS, S.OTHER]


def test_layout_one_kind_missing():
    S = StemType
    assert logic_track_layout([], [_pf(S.BASS), _pf(S.DRUMS)]) == ([_pf(S.DRUMS), _pf(S.BASS)], [])
    assert logic_track_layout([_pf(S.BASS)], []) == ([], [_pf(S.BASS)])


def test_layout_stable_within_type():
    a, b = _pf(StemType.DRUMS, "a"), _pf(StemType.DRUMS, "b")
    assert logic_track_layout([b, a], [a, b]) == ([a, b], [b, a])


def test_audio_order_covers_all_types():
    assert set(AUDIO_ORDER) == set(StemType)
    assert len(AUDIO_ORDER) == len(set(AUDIO_ORDER))
    assert AUDIO_ORDER[-1] == StemType.FULL_MIX


def test_track_names():
    assert audio_track_name(StemType.BACKING_VOCALS) == "Backing Vocals"
    assert audio_track_name(StemType.FULL_MIX) == "Reference Mix"
    assert audio_track_name(StemType.OTHER) == "Other"
    assert midi_track_name(StemType.BASS) == "MIDI Bass"
    assert midi_track_name(StemType.OTHER) == "MIDI (Song)"


def test_other_track_names_come_from_source_file():
    assert audio_track_name(StemType.OTHER, "3 Choir") == "Choir"
    assert audio_track_name(StemType.OTHER, "Song (Whistle)") == "Whistle"
    assert audio_track_name(StemType.OTHER, "Whistle") == "Whistle"
    assert audio_track_name(StemType.OTHER, "") == "Other"
    # Known types keep their canonical names whatever the source file is called.
    assert audio_track_name(StemType.DRUMS, "1 Drums") == "Drums"
    assert midi_track_name(StemType.OTHER, "Song (Whistle)") == "MIDI Whistle"
    assert midi_track_name(StemType.OTHER, "3 Choir") == "MIDI Choir"
    # A bare song-titled MIDI file is the whole-song part.
    assert midi_track_name(StemType.OTHER, "Song") == "MIDI (Song)"
    assert midi_track_name(StemType.OTHER, "") == "MIDI (Song)"


def test_dedupe_track_names():
    assert dedupe_track_names(["Choir", "Vocals", "Choir", "Choir"]) == [
        "Choir", "Vocals", "Choir 2", "Choir 3"
    ]
    assert dedupe_track_names(["Other", "Other 2", "Other"]) == ["Other", "Other 2", "Other 3"]
    assert dedupe_track_names([]) == []


def test_output_name_sanitized():
    assert output_bundle_name("a/b: c", ".logicx") == "a-b- c.logicx"
    assert output_bundle_name("..x", ".logicx") == "x.logicx"
    assert output_bundle_name("", ".logicx") == "Suno Import.logicx"


def test_track_names_all_types():
    expected = {
        StemType.DRUMS: "Drums", StemType.BASS: "Bass", StemType.VOCALS: "Vocals",
        StemType.BACKING_VOCALS: "Backing Vocals", StemType.SYNTH: "Synth",
        StemType.FX: "FX", StemType.PERCUSSION: "Percussion", StemType.SAMPLE: "Sample",
        StemType.GUITAR: "Guitar", StemType.STRINGS: "Strings", StemType.BRASS: "Brass",
        StemType.WOODWINDS: "Woodwinds", StemType.KEYBOARD: "Keyboard",
        StemType.PIANO: "Piano", StemType.ORGAN: "Organ", StemType.PAD: "Pad",
        StemType.LEAD: "Lead", StemType.FULL_MIX: "Reference Mix", StemType.OTHER: "Other",
    }
    assert set(expected) == set(StemType)
    for t, name in expected.items():
        assert audio_track_name(t) == name
    assert midi_track_name(StemType.FX) == "MIDI FX"


def test_placement_exact_bar_intro():
    p = compute_placement(2.0, 0.0, 120)
    assert (p.intro_bars, p.region_tick, p.downbeat_bar) == (1, 0, 2)


def test_output_name_control_chars():
    assert output_bundle_name("a\\b\x07c", ".logicx") == "a-b-c.logicx"


def test_markers_keep_similarity_letters():
    p = Placement(0.0, 0, 0, 1)
    out = section_markers([_sec("A", 0.0), _sec("AB", 2.0), _sec("verse", 4.0)], 0.0, p, 120)
    assert out == [(0, "A"), (3840, "AB"), (7680, "Verse")]


def test_first_section_marker_never_rounds_past_the_song_start():
    # Bar 1 starts 1.5 s before the region, so the song starts past the middle of bar 1.
    p = Placement(downbeat_offset_s=0.5, intro_bars=1, region_tick=2880, downbeat_bar=2)
    out = section_markers([_sec("A", 0.0), _sec("B", 2.5)], 0.0, p, 120)
    assert out == [(0, "A"), (7680, "B")]
