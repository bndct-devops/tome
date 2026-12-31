"""The definitions behind deep reading and "One more chapter", on small rows
whose answers can be worked out by hand (no database)."""
from datetime import date, datetime, timedelta, timezone

import pytest

from backend.services.reading_day import DayCtx
from backend.services.reading_depth import (
    KOREADER, ChapterMap, LightsOut, Sitting, chapter_ends, night_clock, night_instant, segments,
    split_sittings, stops_at_chapter_end, turn_row,
)

T0 = 1_780_000_000


def _rows(durations, *, start=T0, page=1, total=1000, pauses=None, source=KOREADER):
    """One row per duration, one page each; ``pauses[i]`` seconds before row i."""
    out, at = [], start
    for i, dur in enumerate(durations):
        at += (pauses or {}).get(i, 0)
        out.append((at, dur, page + i, total, source))
        at += dur
    return out


def _states(sitting):
    return [(state, end - start) for state, start, end in segments(sitting)]


# ── Sittings ─────────────────────────────────────────────────────────────────

def test_a_sitting_ends_after_a_pause_of_more_than_half_an_hour():
    assert [len(s) for s in split_sittings(_rows([60] * 12, pauses={6: 1800}))] == [12]
    assert [len(s) for s in split_sittings(_rows([60] * 12, pauses={6: 1801}))] == [6, 6]


def test_a_real_sitting_has_five_minutes_of_reading():
    assert split_sittings(_rows([60, 60, 60, 60, 59])) == []
    assert len(split_sittings(_rows([60, 60, 60, 60, 60]))) == 1


# ── Stretches and breaks ─────────────────────────────────────────────────────

@pytest.mark.parametrize("pause, stretches", [(45, [600]), (46, [300, 300])])
def test_a_pause_of_more_than_45_seconds_is_a_break(pause, stretches):
    s = Sitting(1, _rows([60] * 10, pauses={5: pause}), usual={KOREADER: 60})
    assert [st.seconds for st in s.stretches] == stretches


def test_a_held_page_is_one_usual_page_and_the_rest_is_break():
    # Held from 3 x 30 = 90 s on. 200 s held: 30 s reading, 170 s break, and
    # the 10 s pause after it belongs to the same break.
    s = Sitting(1, _rows([30] * 5 + [200] + [30] * 5, pauses={6: 10}), usual={KOREADER: 30})
    assert [st.seconds for st in s.stretches] == [180, 150]
    assert _states(s) == [("settling", 180), ("break", 180), ("settling", 150)]


@pytest.mark.parametrize("held, stretches", [(74, 1), (75, 2)])
def test_a_page_is_never_held_below_75_seconds(held, stretches):
    s = Sitting(1, _rows([20] * 5 + [held] + [20] * 5), usual={KOREADER: 20})
    assert len(s.stretches) == stretches


def test_a_held_last_page_causes_no_break():
    s = Sitting(1, _rows([30] * 10 + [200]), usual={KOREADER: 30})
    assert [st.seconds for st in s.stretches] == [500]


def test_deep_starts_at_twenty_minutes():
    assert _states(Sitting(1, _rows([60] * 19 + [59]), usual={KOREADER: 60})) == [("settling", 180), ("reading", 1019)]
    assert _states(Sitting(1, _rows([60] * 20), usual={KOREADER: 60})) == [("settling", 180), ("deep", 1020)]


def test_a_stretch_shorter_than_three_minutes_is_all_settling():
    s = Sitting(1, _rows([60, 60, 60, 60, 60, 50, 50], pauses={5: 100}), usual={KOREADER: 60})
    assert _states(s) == [("settling", 180), ("reading", 120), ("break", 100), ("settling", 100)]


# ── Flipping ─────────────────────────────────────────────────────────────────

def test_four_quick_pages_in_a_row_are_flipping():
    s = Sitting(1, _rows([60] * 4 + [10] * 4 + [60] * 4), usual={KOREADER: 60})
    assert _states(s) == [("settling", 180), ("reading", 60), ("flipping", 40), ("reading", 240)]


def test_three_quick_pages_are_not_flipping():
    s = Sitting(1, _rows([60] * 4 + [10] * 3 + [60] * 4), usual={KOREADER: 60})
    assert _states(s) == [("settling", 180), ("reading", 330)]


def test_a_quick_page_is_shorter_than_045_of_the_usual():
    # 0.45 x 60 = 27: a page of 27 s is not quick, one of 26 s is.
    assert "flipping" not in dict(_states(Sitting(1, _rows([60] * 4 + [27] * 4 + [60]), usual={KOREADER: 60})))
    assert dict(_states(Sitting(1, _rows([60] * 4 + [26] * 4 + [60]), usual={KOREADER: 60})))["flipping"] == 104


def test_settling_wins_over_flipping():
    # The quick pages run from 160 s to 200 s; settling keeps its first 180 s.
    s = Sitting(1, _rows([80, 80] + [10] * 4 + [60] * 5), usual={KOREADER: 60})
    assert _states(s) == [("settling", 180), ("flipping", 20), ("reading", 300)]


def test_segments_cover_the_sitting_when_rows_overlap():
    # The same book open on two devices: equal starts and pages inside pages.
    rows = [(at, secs, page, 1000, KOREADER) for page, (at, secs) in enumerate(
        [(T0, 100), (T0, 50), (T0 + 60, 5), (T0 + 70, 400), (T0 + 200, 60), (T0 + 400, 20)], start=1)]
    s = Sitting(1, rows, usual={KOREADER: 55})
    segs = segments(s)
    assert segs[0][1] == s.start == T0
    assert segs[-1][2] == s.end == T0 + 470
    assert all(a[2] == b[1] for a, b in zip(segs, segs[1:]))
    assert all(end > start for _, start, end in segs)


# ── Chapter ends ─────────────────────────────────────────────────────────────

# Ten chapters of a tenth of the book each: they start at pages 100, 200, ...
TEN = ChapterMap([(i / 10, (i + 1) / 10, f"Chapter {i + 1}") for i in range(10)])


@pytest.mark.parametrize("last, found", [(59, 0), (60, 1)])
def test_a_chapter_end_counts_with_three_minutes_of_reading_after_it(last, found):
    # Page 100 is the third row; from it on 60 + 60 + last seconds follow.
    s = Sitting(1, _rows([60, 60, 60, 60, last], page=98), usual={KOREADER: 60})
    ends = chapter_ends(s, TEN)
    assert [(e.at, e.title) for e in ends] == [(T0 + 120, "Chapter 1")] * found


@pytest.mark.parametrize("page_after, found", [(102, 1), (103, 0)])
def test_a_jump_of_more_than_three_pages_is_no_chapter_end(page_after, found):
    before = _rows([60, 60], page=98)                                  # pages 98, 99
    after = _rows([60] * 5, start=T0 + 120, page=page_after)
    assert len(chapter_ends(Sitting(1, before + after, usual={KOREADER: 60}), TEN)) == found


def test_going_back_or_changing_the_font_is_no_chapter_end():
    back = _rows([60] * 2, page=100) + _rows([60] * 5, start=T0 + 120, page=90)
    assert chapter_ends(Sitting(1, back, usual={KOREADER: 60}), TEN) == []
    repaged = _rows([60] * 2, page=98) + _rows([60] * 5, start=T0 + 120, page=100, total=900)
    assert chapter_ends(Sitting(1, repaged, usual={KOREADER: 60}), TEN) == []


def test_unknown_page_count_has_no_chapter_ends():
    s = Sitting(1, _rows([60] * 6, total=0), usual={KOREADER: 60})
    assert chapter_ends(s, TEN) == []
    assert stops_at_chapter_end(s, TEN) is False


def test_a_book_needs_five_real_chapters():
    assert len(ChapterMap([(i / 6, (i + 1) / 6, "x") for i in range(6)]).starts) == 5
    assert ChapterMap([(i / 5, (i + 1) / 5, "x") for i in range(5)]).starts == []
    assert ChapterMap().starts == []


def test_a_divider_page_is_no_chapter_and_takes_no_title():
    chapters = [(0.0, 0.2, "One"), (0.2, 0.202, "Part Two"), (0.202, 0.4, "Two"), (0.4, 0.5, "Three"),
                (0.5, 0.6, "Four"), (0.6, 0.7, "Five"), (0.7, 1.0, "Six")]
    m = ChapterMap(chapters)
    assert m.starts == [0.202, 0.4, 0.5, 0.6, 0.7]
    assert m.titles == ["One", "Two", "Three", "Four", "Five"]


@pytest.mark.parametrize("last_page, stops", [(97, False), (98, False), (99, True), (100, True), (101, True), (102, False)])
def test_stopping_at_a_chapter_end(last_page, stops):
    s = Sitting(1, _rows([60] * 6, page=last_page - 5), usual={KOREADER: 60})
    assert stops_at_chapter_end(s, TEN) is stops


@pytest.mark.parametrize("last_page, stops", [(947, False), (949, True), (951, True), (952, False),
                                              (998, False), (999, True), (1000, True)])
def test_finishing_the_book_is_a_stop_at_a_chapter_end(last_page, stops):
    # The last real chapter ends at page 950; what follows is too short to be one.
    chapters = [(i / 10, (i + 1) / 10, "x") for i in range(9)] + [(0.9, 0.95, "x"), (0.95, 0.952, "Notes")]
    s = Sitting(1, _rows([60] * 6, page=last_page - 5), usual={KOREADER: 60})
    assert stops_at_chapter_end(s, ChapterMap(chapters)) is stops


# ── Turns of Tome's own readers ──────────────────────────────────────────────

@pytest.mark.parametrize("fraction, screen, page, total", [
    (0.4012, 0.0021, 191, 476), (0.0, 0.01, 0, 100), (1.0, 0.01, 100, 100),
    (0.3, 1.0, 0, 1), (0.3, 0.0, 0, 1),
])
def test_a_turn_is_a_page_row(fraction, screen, page, total):
    assert turn_row(T0, 23, fraction, screen, "web") == (T0, 23, page, total, "web")


def _turns(places, *, secs=60):
    return [turn_row(T0 + i * secs, secs, fraction, screen, "web") for i, (fraction, screen) in enumerate(places)]


def test_each_source_has_its_own_usual_page():
    # 80 s is a held page on the web reader (3 x 20 s, at least 75 s) and an
    # ordinary one on the e-reader; 20 s is quick there and ordinary on the web.
    usual = {KOREADER: 60, "web": 20}
    reader = Sitting(1, _rows([60] * 5 + [80] + [60] * 5), usual=usual)
    web = Sitting(1, _rows([20] * 5 + [80] + [20] * 5, source="web"), usual=usual)
    assert (len(reader.stretches), len(web.stretches)) == (1, 2)
    assert web.read[5] == 20
    pages = [60] * 4 + [20] * 4
    assert "flipping" in dict(_states(Sitting(1, _rows(pages), usual=usual)))
    assert "flipping" not in dict(_states(Sitting(1, _rows(pages, source="web"), usual=usual)))


def test_a_chapter_end_where_the_screen_size_changes():
    # The next chapter is another file with other line lengths: 1/200 of the
    # book a screen before the end of chapter 1, 1/250 after it.
    s = Sitting(1, _turns([(0.09, 1 / 200), (0.095, 1 / 200)] + [(0.1 + i / 250, 1 / 250) for i in range(5)]),
                usual={"web": 60})
    assert [(e.at, e.title) for e in chapter_ends(s, TEN)] == [(T0 + 120, "Chapter 1")]


def test_a_jump_between_screen_sizes_is_no_chapter_end():
    s = Sitting(1, _turns([(0.05, 1 / 200)] * 2 + [(0.1 + i / 250, 1 / 250) for i in range(5)]), usual={"web": 60})
    assert chapter_ends(s, TEN) == []


def test_a_turn_without_a_screen_size_has_no_place():
    # Its page is 0 up to the middle of the book and 1 after it.
    s = Sitting(1, _turns([(0.45 + i / 100, 0.0) for i in range(12)]), usual={"web": 60})
    assert len(s.stretches) == 1
    assert chapter_ends(s, TEN) == []
    assert stops_at_chapter_end(s, TEN) is False


# ── Nights ───────────────────────────────────────────────────────────────────

def _epoch(*args):
    return int(datetime(*args, tzinfo=timezone.utc).timestamp())


def test_night_clock_runs_on_after_midnight():
    day, night = DayCtx(0), date(2026, 5, 12)
    assert night_clock(day, _epoch(2026, 5, 12, 4, 0), night) == 240
    assert night_clock(day, _epoch(2026, 5, 12, 23, 59), night) == 1439
    assert night_clock(day, _epoch(2026, 5, 13, 0, 30), night) == 1470
    assert night_clock(day, _epoch(2026, 5, 13, 3, 59), night) == 1679
    assert night_clock(day, _epoch(2026, 5, 13, 4, 5), night) == 1685


def test_night_clock_follows_the_zone_through_dst():
    vienna = DayCtx(-60, "Europe/Vienna")
    for night, minutes, at in [
        (date(2026, 1, 10), 1470, _epoch(2026, 1, 10, 23, 30)),            # UTC+1
        (date(2026, 7, 10), 1470, _epoch(2026, 7, 10, 22, 30)),            # UTC+2
        # The clocks go forward at 02:00 on 29 March: 03:30 is an hour nearer.
        (date(2026, 3, 28), 1440 + 210, _epoch(2026, 3, 29, 1, 30)),
    ]:
        assert night_clock(vienna, at, night) == minutes
        assert night_instant(vienna, night, minutes) == at


def test_night_instant_undoes_the_clock_without_a_zone():
    day, night, at = DayCtx(-120), date(2026, 5, 12), _epoch(2026, 5, 12, 22, 45)
    assert night_instant(day, night, night_clock(day, at, night)) == at


def test_usual_lights_out_needs_seven_nights_before():
    first = date(2026, 5, 1)
    nights = {first + timedelta(days=i): 1380.0 + i for i in range(7)}
    lights = LightsOut(nights)
    assert lights.usual(first + timedelta(days=6)) is None              # six before it
    assert lights.usual(first + timedelta(days=7)) == 1383


def test_usual_lights_out_takes_the_thirty_nights_before_and_no_afternoons():
    first = date(2026, 5, 1)
    nights = {first + timedelta(days=i): (1200.0 if i < 10 else 1400.0) for i in range(40)}
    assert LightsOut(nights).usual(first + timedelta(days=40)) == 1400
    assert LightsOut({d: 1199.0 for d in nights}).usual(first + timedelta(days=40)) is None


# ── The history kept between requests ────────────────────────────────────────

def test_requests_that_arrive_together_wait_for_one_build(monkeypatch):
    import threading
    import time

    from backend.services import reading_depth
    from backend.services.reading_day import DayCtx

    builds = []

    def slow_build(db, user_id, day):
        builds.append(user_id)
        time.sleep(0.2)
        return reading_depth._History(frozenset(), (), {}, reading_depth.LightsOut({}))

    monkeypatch.setattr(reading_depth, "_build_history", slow_build)
    monkeypatch.setattr(reading_depth, "_signature", lambda db, user_id: ("rows", 1))
    day = DayCtx(0, None)
    got = []
    threads = [threading.Thread(target=lambda: got.append(reading_depth._history(None, 7, day))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert builds == [7]
    assert len(got) == 8 and all(h is got[0] for h in got)


def test_the_kept_histories_are_capped(monkeypatch):
    from backend.services import reading_depth
    from backend.services.reading_day import DayCtx

    monkeypatch.setattr(reading_depth, "_build_history",
                        lambda db, user_id, day: reading_depth._History(frozenset(), (), {}, reading_depth.LightsOut({})))
    monkeypatch.setattr(reading_depth, "_signature", lambda db, user_id: ("rows", 1))
    for user_id in range(reading_depth.HISTORY_CACHE_MAX + 5):
        reading_depth._history(None, user_id, DayCtx(0, None))

    assert len(reading_depth._history_cache) == reading_depth.HISTORY_CACHE_MAX
