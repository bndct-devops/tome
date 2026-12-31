"""The "One more chapter" card of the KOReader plugin (build 59), under luajit.

The whole block between BEDTIME_CARD_BEGIN and BEDTIME_CARD_END runs as it is
served, against fakes for the KOReader modules it requires: a fake book with
chapters, a window stack, a settings store, a Tome that answers what the test
says. The clock is set by the test (TZ=UTC).
"""
import os
import re
import shutil
import subprocess

import pytest

from backend.api.tome_sync import TOMESYNC_PLUGIN_BUILD, _BEDTIME_CARD_LUA, _main_impl_lua

LUAJIT = shutil.which("luajit")
needs_luajit = pytest.mark.skipif(LUAJIT is None, reason="luajit not installed")


def _impl() -> str:
    return _main_impl_lua("http://localhost:8080", "tk_test", "tester")


# 2026-03-10 23:40:00 UTC, a bedtime of 23:30 has passed.
_HARNESS = r"""
local clock = 1773186000
os.time = (function(real) return function(t) if t then return real(t) end return clock end end)(os.time)
local settings, flushed = {}, 0
G_reader_settings = {
    readSetting = function(_, k) return settings[k] end,
    saveSetting = function(_, k, v) settings[k] = v end,
    delSetting  = function(_, k) settings[k] = nil end,
    isTrue      = function(_, k) return settings[k] == true end,
    nilOrTrue   = function(_, k) return settings[k] == nil or settings[k] == true end,
    makeTrue    = function(_, k) settings[k] = true end,
    flush       = function() flushed = flushed + 1 end,
}
local stack, shown, suspended = {}, {}, 0
local UIManager = {
    show = function(_, w) stack[#stack + 1] = w; if not w.toast then shown[#shown + 1] = w end end,
    close = function(_, w) for i = #stack, 1, -1 do if stack[i] == w then table.remove(stack, i) end end end,
    getNthTopWidget = function(_, n) return stack[#stack - n + 1] end,
    scheduleIn = function(_, _, fn) fn() end,
    suspend = function() suspended = suspended + 1 end,
}
local function widget() return { new = function(_, t) return t end } end
local can_suspend = true
package.loaded["ui/uimanager"] = UIManager
package.loaded["device"] = {
    screen = {
        scaleBySize = function(_, n) return n end, getSize = function() return {} end,
        getDPI = function() return 300 end,
        getWidth = function() return 1236 end, getHeight = function() return 1648 end,
    }, input = {},
    canSuspend = function() return can_suspend end, hasKeys = function() return false end,
    isTouchDevice = function() return true end,
}
package.loaded["ui/font"] = { getFace = function() return {} end }
package.loaded["ui/widget/textwidget"] = widget()
package.loaded["ui/geometry"] = widget()
package.loaded["ui/gesturerange"] = widget()
package.loaded["ui/rendertext"] = {}
package.loaded["ui/widget/container/inputcontainer"] = { new = function(_, t)
    t.ges_events, t.key_events = {}, {}
    return t
end }
package.loaded["ui/widget/textboxwidget"] = { new = function(_, t)
    t.getSize = function() return { h = 52 } end
    return t
end }
package.loaded["ffi/blitbuffer"] = { Color8 = function(v) return v end }
package.loaded["ui/widget/notification"] = { new = function(_, t) t.toast = true; return t end }
package.loaded["datetime"] = { secondsToHour = function(s) return os.date("%H:%M", s) end }
package.loaded["logger"] = { info = function() end, warn = function(...)
    io.stderr:write(table.concat({...}, " ")); os.exit(1)
end }
local NULL = setmetatable({}, { __tostring = function() return "null" end })
package.loaded["rapidjson"] = { null = NULL }
local made = 0
package.loaded["random"] = { uuid = function() made = made + 1; return "uuid-" .. made end }

local calls, answers = {}, {}
local function request(method, path, body)
    calls[#calls + 1] = { method = method, path = path, body = body }
    local a = answers[method] or { nil, "offline" }
    return a[1], a[2]
end
"""

_BOOK = r"""
BedtimeCard.host = {
    request = request, bookId = function(p) return p.book_id end,
    tracking = function(p) return p.enabled end, deviceName = function() return "Lamp" end,
}
-- 100 pages; chapters begin on 11, 21, 31 (a part title of one page) and 32.
local toc_entries = {
    { page = 11, title = "The Gate" }, { page = 21, title = "The Orchard" },
    { page = 31, title = "Part Two" }, { page = 32, title = "The Frost" },
}
local function open(file, entries)
    entries = entries or toc_entries
    local p = { enabled = true, book_id = 7 }
    p.ui = {
        document = {
            file = file or "/books/glass.epub", pages = 100, columns = 1,
            getPageCount = function(self) return self.pages end,
            getVisiblePageNumberCount = function(self) return self.columns end,
        },
        link = { location_stack = {} },
        toc = {
            toc = entries, fillToc = function() end,
            isChapterEnd = function(_, page)
                for _, e in ipairs(entries) do if e.page - 1 == page then return true end end
                return false
            end,
            getChapterPageCount = function(self, page) return (self:getNextChapter(page) or 101) - page end,
            getNextChapter = function(_, page)
                for _, e in ipairs(entries) do if e.page > page then return e.page end end
            end,
        },
    }
    stack = { p.ui }
    return p
end
local function turn(p, ...)
    for _, page in ipairs({...}) do
        clock = clock + 60
        p.ui.toc.pageno = page
        BedtimeCard.onTurn(p, page)
    end
end
-- What each card said, next to what it drew.
BedtimeCard.sheet = (function(real) return function(words, pick)
    local card = real(words, pick)
    card.words = words
    return card
end end)(BedtimeCard.sheet)
local function press(n) shown[#shown].pick(n) end
local function lines(card)
    local w = card.words
    local out = { w.time, w.label, w.title }
    for _, cell in ipairs(w.cells) do
        local figure = ""
        for _, part in ipairs(cell[1]) do figure = figure .. part[1] end
        out[#out + 1] = figure .. " " .. cell[2]
    end
    return table.concat(out, " / ")
end
local function tap(card, x, y) card:onTap(nil, { pos = { x = x, y = y } }) end
local function eq(got, want, label)
    if got ~= want then
        error(string.format("%s: got %s, want %s", label, tostring(got), tostring(want)), 2)
    end
end
"""


def _run(scenario: str, tz: str = "UTC") -> None:
    proc = subprocess.run(
        [LUAJIT, "-"], input=_HARNESS + _BEDTIME_CARD_LUA + _BOOK + scenario + '\nprint("ALL OK")',
        capture_output=True, text=True, env={**os.environ, "TZ": tz}, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "ALL OK" in proc.stdout


# ── When it asks ─────────────────────────────────────────────────────────────

@needs_luajit
def test_off_shows_nothing_and_sends_nothing():
    _run(r"""
        local p = open()
        turn(p, 9, 10, 11, 12)
        BedtimeCard.flush(p)
        eq(#shown, 0, "cards"); eq(#calls, 0, "requests"); eq(next(settings), nil, "settings")
    """)


@needs_luajit
def test_asks_at_the_chapter_end_after_bedtime():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        turn(p, 19, 20)
        eq(#shown, 0, "inside the chapter")
        turn(p, 21)
        eq(#shown, 1, "chapter end")
        eq(lines(shown[1]), "23:43 / BEDTIME 23:30 / The Gate / 2 min this sitting", "text")
        eq(shown[1].words.yes, "One more chapter", "button")
        press(2)
        turn(p, 20, 21)
        eq(#shown, 1, "the same chapter end again")
    """)


@needs_luajit
def test_what_the_card_leaves_out():
    _run(r"""
        settings.tomesync_bedtime = 30
        local function said(ask) return lines({ words = BedtimeCard.words(ask) }) end
        eq(said({ now = clock, sitting = 5160, chapter = " " }), "23:40 / BEDTIME 00:30 / 1 h 26 m this sitting", "no title")
        eq(said({ now = clock, sitting = 7200, chapter = " A \n B " }), "23:40 / BEDTIME 00:30 / A B / 2 h this sitting", "full hours")
        eq(said({ now = clock, sitting = 59, chapter = "A", next_minutes = 61 }), "23:40 / BEDTIME 00:30 / A / 1 h 1 m next chapter", "under a minute")
    """)


@needs_luajit
def test_the_next_chapter_is_estimated_at_the_pace_of_this_sitting():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        turn(p, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11)       -- nothing ended before page 11
        turn(p, 60, 19)                                   -- jumps are no pages read
        clock = clock + 1200                              -- a pause counts as five minutes
        turn(p, 20, 21)
        -- 12 pages: 11 at a minute, one at five; ten pages to come
        assert(lines(shown[1]):find("13 min next chapter", 1, true), lines(shown[1]))
        press(2); turn(p, 30, 31)
        assert(not lines(shown[2]):find("next chapter", 1, true), "a part title is no chapter")
        press(2)
        local short = open("/books/second.epub")
        turn(short, 19, 20, 21)
        assert(not lines(shown[3]):find("next chapter", 1, true), "too few pages")
    """)


@needs_luajit
def test_taps_count_only_on_the_buttons():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        turn(p, 20, 21)
        local card = shown[1]
        eq(card.region.y + card.region.h, 1648, "stands on the bottom edge"); eq(card.region.w, 1236, "full width")
        tap(card, 300, 300); tap(card, 300, card.region.y + 60); tap(card, 1230, 1560)
        eq(#stack, 2, "still open"); eq(settings.tomesync_chapter_stops, nil, "no answer")
        tap(card, 900, 1560)
        eq(#stack, 1, "closed"); eq(settings.tomesync_chapter_stops[1].choice, "more", "the right button")
        turn(p, 9, 30, 31); tap(shown[2], 300, 1560)
        eq(settings.tomesync_chapter_stops[2].choice, "night", "the left button")
    """)


@needs_luajit
def test_only_between_bedtime_and_four():
    _run(r"""
        local function late(h, m, bedtime)
            settings.tomesync_bedtime = bedtime
            return BedtimeCard.isLate(os.time{ year = 2026, month = 3, day = 10, hour = h, min = m, isdst = false })
        end
        local half_eleven, half_past_midnight = 23 * 60 + 30, 30
        eq(late(23, 29, half_eleven), false, "23:29"); eq(late(23, 30, half_eleven), true, "23:30")
        eq(late(3, 59, half_eleven), true, "03:59"); eq(late(4, 0, half_eleven), false, "04:00")
        eq(late(23, 59, half_past_midnight), false, "before a bedtime after midnight")
        eq(late(0, 30, half_past_midnight), true, "00:30"); eq(late(12, 0, half_past_midnight), false, "noon")
        eq(late(23, 59, nil), false, "off")
    """)


@needs_luajit
def test_not_on_jumps():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        turn(p, 10, 21)                                   -- more than a page
        turn(p, 20)                                       -- backwards
        table.insert(p.ui.link.location_stack, {})        -- contents, search, link: one page on
        turn(p, 21)
        p.ui.document.pages = 140                         -- another font size renumbers
        turn(p, 20); p.ui.document.pages = 100; turn(p, 21)
        eq(#shown, 0, "cards")
        turn(p, 20, 21)
        eq(#shown, 1, "a real turn afterwards")
    """)


@needs_luajit
def test_not_over_a_dialog_but_over_a_toast():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        stack[2] = { name = "menu" }
        turn(p, 10, 11, 20, 21)
        eq(#shown, 0, "a dialog is open")
        stack[2] = { toast = true }
        turn(p, 20, 21)
        eq(#shown, 1, "a toast is not a dialog")
    """)


@needs_luajit
def test_not_without_contents_and_not_after_a_cover():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        turn(open("/books/plain.epub", {}), 10, 11, 12)
        turn(open("/books/cover.epub", { { page = 2, title = "One" }, { page = 9, title = "Two" } }), 1, 2)
        eq(#shown, 0, "cards")
    """)


@needs_luajit
def test_a_part_title_right_after_an_answer_does_not_ask_again():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        turn(p, 30, 31); press(2)
        turn(p, 32)
        eq(#shown, 1, "one page further on")
    """)


@needs_luajit
def test_two_pages_side_by_side():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        p.ui.document.columns = 2
        turn(p, 9, 11); eq(#shown, 0, "nothing ended before the first chapter")
        turn(p, 19, 21); eq(#shown, 1, "chapter ended on the right page"); press(2)
        turn(p, 25, 29); eq(#shown, 1, "two spreads are a jump")
    """)


@needs_luajit
def test_scrolling_past_a_short_page():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        p.ui.view = { view_mode = "scroll" }
        turn(p, 15, 19); eq(#shown, 0, "nothing ended")
        turn(p, 22); eq(#shown, 1, "three pages on one screen"); press(2)
        turn(p, 27, 32); eq(#shown, 1, "a jump")
    """)


# ── The one-shot stop ────────────────────────────────────────────────────────

@needs_luajit
def test_stop_after_this_chapter_fires_once_at_any_time():
    _run(r"""
        local p = open()
        turn(p, 12)
        BedtimeCard.toggleStop(p)
        eq(BedtimeCard.isArmed(p), true, "armed")
        turn(p, 13, 20, 21)
        eq(#shown, 1, "card")
        eq(lines(shown[1]), "23:44 / STOP AFTER THIS CHAPTER / The Gate / 3 min this sitting", "text")
        eq(shown[1].words.yes, "Keep reading", "button")
        eq(BedtimeCard.isArmed(p), false, "disarmed")
        press(2)
        eq(settings.tomesync_chapter_stops, nil, "Keep reading is not recorded")
        turn(p, 30, 31)
        eq(#shown, 1, "only once")
        BedtimeCard.toggleStop(p); turn(p, 31, 32); press(1)
        eq(settings.tomesync_chapter_stops[1].choice, "stop", "Good night")
        eq(suspended, 1, "sleeps")
    """)


@needs_luajit
def test_stop_ends_with_the_book_and_the_sitting():
    _run(r"""
        local p = open()
        turn(p, 12); BedtimeCard.toggleStop(p); BedtimeCard.onLeave(p, true)
        eq(BedtimeCard.isArmed(p), false, "closed")
        turn(p, 12); BedtimeCard.toggleStop(p); BedtimeCard.onLeave(p)
        eq(BedtimeCard.isArmed(p), true, "a short sleep keeps it")
        clock = clock + 3600; turn(p, 20, 21)
        eq(#shown, 0, "a new sitting starts without it")
        turn(p, 40); BedtimeCard.toggleStop(p)
        eq(BedtimeCard.isArmed(p), false, "nothing to stop at in the last chapter")
    """)


# ── Answers ──────────────────────────────────────────────────────────────────

@needs_luajit
def test_answers_are_kept_and_the_count_is_shown():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        turn(p, 20, 21); press(2)
        turn(p, 30, 31)
        assert(lines(shown[2]):find("1 more tonight", 1, true), lines(shown[2]))
        press(2)
        turn(p, 10, 11, 20, 21)
        local other = open("/books/second.epub")
        turn(other, 20, 21)
        assert(lines(shown[3]):find("2 more tonight", 1, true), lines(shown[3]))
        press(1)
        local q = settings.tomesync_chapter_stops
        eq(#q, 3, "queue"); eq(q[1].choice, "more", "first"); eq(q[3].choice, "night", "last")
        eq(q[1].book_id, 7, "book"); eq(q[1].fraction, 0.2, "fraction"); eq(q[1].chapter, "The Gate", "chapter")
        eq(q[1].at, clock - 60 * 8, "time"); eq(q[1].device, "Lamp", "device")
        eq(suspended, 1, "sleeps after Good night"); assert(flushed >= 3)
        clock = clock + 86400
        eq(BedtimeCard.moreTonight(clock), 0, "next night starts at none")
    """)


@needs_luajit
def test_good_night_without_sleep():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        settings.tomesync_bedtime_sleep = false
        local p = open()
        turn(p, 20, 21); press(1)
        eq(suspended, 0, "switched off")
        settings.tomesync_bedtime_sleep, can_suspend = nil, false
        BedtimeCard.sleep()
        eq(suspended, 0, "a device that cannot")
    """)


@needs_luajit
def test_sleep_takes_the_card_away_without_an_answer():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open()
        turn(p, 20, 21)
        eq(#stack, 2, "card on screen")
        BedtimeCard.onLeave(p)
        eq(#stack, 1, "gone"); eq(settings.tomesync_chapter_stops, nil, "no answer")
    """)


@needs_luajit
def test_paused_tracking_records_and_sends_nothing():
    _run(r"""
        settings.tomesync_bedtime = 23 * 60 + 30
        local p = open(); p.enabled = false
        turn(p, 20, 21); press(2)
        eq(settings.tomesync_chapter_stops, nil, "queue")
        settings.tomesync_chapter_stops = { { uuid = "x" } }
        BedtimeCard.flush(p); BedtimeCard.sync(p, true)
        eq(#calls, 0, "requests")
    """)


@needs_luajit
def test_queue_waits_for_an_answer_and_is_capped():
    _run(r"""
        local p = open()
        for _ = 1, 230 do BedtimeCard.record(p, {}, "more") end
        eq(#settings.tomesync_chapter_stops, 200, "cap")
        eq(settings.tomesync_chapter_stops[1].uuid, "uuid-31", "the oldest go first")
        BedtimeCard.flush(p)
        eq(#settings.tomesync_chapter_stops, 200, "offline keeps them")
        answers.POST = { nil, 500 }; BedtimeCard.flush(p)
        answers.POST = { nil, 401 }; BedtimeCard.flush(p)
        eq(#settings.tomesync_chapter_stops, 200, "errors that may pass keep them")
        answers.POST = { { stored = 200, known = 0 }, 200 }; BedtimeCard.flush(p)
        eq(settings.tomesync_chapter_stops, nil, "sent"); eq(#calls, 4, "calls")
        eq(#calls[4].body.events, 200, "all in one request")
        BedtimeCard.flush(p)
        eq(#calls, 4, "nothing owed, no request")
        BedtimeCard.record(p, {}, "more")
        answers.POST = { nil, 422 }; BedtimeCard.flush(p)
        eq(settings.tomesync_chapter_stops, nil, "refused for good")
    """)


@needs_luajit
@pytest.mark.parametrize("answer", ["{ nil, 404 }", "{ nil, 405 }", "{ nil, 200 }", "{ {}, 200 }"])
def test_an_older_tome_is_left_alone(answer):
    _run(r"""
        local p = open()
        answers.GET, answers.POST = ANSWER, ANSWER
        BedtimeCard.sync(p)
        eq(#calls, 1, "one look")
        BedtimeCard.record(p, {}, "more")
        BedtimeCard.sync(p); BedtimeCard.flush(p)
        eq(#calls, 1, "then none"); eq(#settings.tomesync_chapter_stops, 1, "still owed")
        eq(settings.tomesync_bedtime_no_routes, clock, "kept in the settings, so a restart does not ask")
        clock = clock + 24 * 3600 - 1
        BedtimeCard.sync(p); BedtimeCard.flush(p)
        eq(#calls, 1, "not within a day")
        clock = clock + 1
        answers.POST = { { stored = 1 }, 200 }
        BedtimeCard.flush(p)
        eq(#calls, 2, "asked again later"); eq(settings.tomesync_chapter_stops, nil, "sent")
    """.replace("ANSWER", answer))


@needs_luajit
def test_sync_now_asks_an_older_tome_again():
    _run(r"""
        local p = open()
        answers.GET = { nil, 404 }
        BedtimeCard.sync(p)
        answers.GET = { { bedtime = "23:00" }, 200 }
        BedtimeCard.sync(p); eq(#calls, 1, "left alone")
        BedtimeCard.sync(p, true)
        eq(settings.tomesync_bedtime, 23 * 60, "asked"); eq(settings.tomesync_bedtime_no_routes, nil, "cleared")
    """)


# ── Bedtime on both sides ────────────────────────────────────────────────────

@needs_luajit
def test_bedtime_set_here_goes_to_tome_before_tomes_is_taken():
    _run(r"""
        local p = open()
        BedtimeCard.changeBedtime(30)
        BedtimeCard.sync(p)
        eq(calls[1].method, "PUT", "sent"); eq(#calls, 1, "offline: Tome's value is not asked for")
        eq(settings.tomesync_bedtime, 30, "kept")
        answers.PUT = { { bedtime = "00:30" }, 200 }
        BedtimeCard.sync(p)
        eq(calls[2].path, "/tome-sync/bedtime?tz_offset=0", "path"); eq(calls[2].body.bedtime, "00:30", "body")
        eq(settings.tomesync_bedtime_owed, nil, "no longer owed")
        BedtimeCard.changeBedtime(nil)
        answers.PUT = { { bedtime = NULL }, 200 }
        BedtimeCard.sync(p)
        eq(calls[3].body.bedtime, NULL, "off is sent as null"); eq(settings.tomesync_bedtime_owed, nil, "told")
    """)


@needs_luajit
def test_bedtime_changed_on_the_web_arrives():
    _run(r"""
        local p = open()
        answers.GET = { { bedtime = "22:45" }, 200 }
        BedtimeCard.sync(p)
        eq(settings.tomesync_bedtime, 22 * 60 + 45, "set")
        BedtimeCard.sync(p); eq(#calls, 1, "not again within ten minutes")
        answers.GET = { { bedtime = NULL }, 200 }
        BedtimeCard.sync(p, true)
        eq(settings.tomesync_bedtime, nil, "off"); eq(BedtimeCard.clockLabel(), "Off", "label")
        answers.GET = { nil, "offline" }
        settings.tomesync_bedtime = 60
        BedtimeCard.sync(p, true); eq(settings.tomesync_bedtime, 60, "offline changes nothing")
    """)


@needs_luajit
@pytest.mark.parametrize("tz,offset", [("UTC", 0), ("Europe/Vienna", -60), ("America/New_York", 240)])
def test_offset_is_the_one_javascript_reports(tz, offset):
    # 10 March 2026: still winter time in Europe, already summer time in New York.
    _run(f'eq(BedtimeCard.tzOffset(), {offset}, "offset")', tz=tz)


# ── The served plugin around it ──────────────────────────────────────────────

def test_block_is_plain_lua_and_served_as_it_is():
    assert TOMESYNC_PLUGIN_BUILD >= 59
    lua = _impl()
    assert _BEDTIME_CARD_LUA in lua
    assert _BEDTIME_CARD_LUA.count("-- BEDTIME_CARD_BEGIN") == 1
    assert _BEDTIME_CARD_LUA.count("-- BEDTIME_CARD_END") == 1
    assert lua.index("-- BEDTIME_CARD_END") < lua.index("BedtimeCard.host = {") < lua.index(
        "local TomeSync = WidgetContainer:extend{")


def test_block_never_brings_wifi_up():
    assert "NetworkMgr" not in _BEDTIME_CARD_LUA
    assert "whenConnected" not in _BEDTIME_CARD_LUA


def test_hooked_in_where_the_plugin_talks_to_tome():
    lua = _impl()

    def body(header: str) -> str:
        return re.search(re.escape(header) + r".*?\nend\n", lua, re.S).group(0)

    for header in ("function TomeSync:_heartbeatNow()", "function TomeSync:onSuspend()",
                   "function TomeSync:_suspendSync()", "function TomeSync:onCloseDocument()"):
        assert "BedtimeCard.flush(self)" in body(header), header
    for header in ("function TomeSync:init()", "function TomeSync:onResume()",
                   "function TomeSync:onNetworkConnected()"):
        assert "pcall(BedtimeCard.sync, self)" in body(header), header
    turn = body("function TomeSync:onPageUpdate(pageno)")
    assert turn.index("BedtimeCard.onTurn") < turn.index("if not self.enabled")


@needs_luajit
def test_served_plugin_parses(tmp_path):
    script = tmp_path / "main_impl.lua"
    script.write_text(_impl())
    proc = subprocess.run([LUAJIT, "-bl", str(script)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
