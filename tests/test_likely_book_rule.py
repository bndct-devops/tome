"""Which library book a book without a file probably is: the title rule alone.

A title is taken apart into its volume, its other numbers (with the word they
count), its bracketed parts and the words that are left, and each is compared
on its own. No database; the same rule through the API is in
``test_move_reading_to_library_book.py``.
"""
from dataclasses import replace

import pytest

from backend.services.kosync_books import (
    LONGER, RESPELLED, SAME_WORDS, TitleParts, _fold, read_title, title_match, volume_in_title,
)


def _match(a, b, a_volume=None, b_volume=None):
    """How the titles match, and that it is the same the other way round."""
    one, two = read_title(_fold(a), a_volume), read_title(_fold(b), b_volume)
    found = title_match(one, two)
    assert title_match(two, one) == found
    return found


def _likely(*args) -> bool:
    return _match(*args) is not None


@pytest.mark.parametrize("title, words, expected", [
    ("Harbour Lights", "harbour lights", {}),
    ("The Harbour", "harbour", {"article": "the"}),
    ("The", "the", {}),
    ("Keeper's Row: \u6e2f\u306e\u706f\u308a", "keeper s row \u6e2f\u306e\u706f\u308a", {}),
    ("\u0915\u093f \u0915\u0940", "\u0915\u093f \u0915\u0940", {}),     # vowel signs stay
    # a number after a volume word, in brackets or not, is the volume
    ("Harbour Lights, Vol. 10", "harbour lights", {"volume": 10}),
    ("Harbour Lights, Volume 3: Tidewater", "harbour lights tidewater", {"volume": 3}),
    ("Harbour Lights (Vol. 3)", "harbour lights", {"volume": 3}),
    ("Harbour Lights (Vol. 3, Print)", "harbour lights", {"volume": 3, "brackets": {"print"}}),
    ("Harbour Lights v03", "harbour lights", {"volume": 3}),
    ("Harbour Lights Vol. 10.5", "harbour lights", {"volume": 10.5}),
    ("Harbour Lights Volume Ten", "harbour lights", {"volume": 10}),
    ("Harbour Lights, Part II", "harbour lights", {"volume": 2}),
    ("Harbour Lights, Book V", "harbour lights", {"volume": 5}),
    ("Harbour Lights Volume \u2162", "harbour lights", {"volume": 3}),
    ("Hafenlichter, Band 4", "hafenlichter", {"volume": 4}),
    # "volume" goes before "part", wherever they stand; the other pair stays with its word
    ("Harbour Lights Part 2 Volume 3", "harbour lights", {"volume": 3, "pairs": {("part", 2)}}),
    ("Harbour Lights Volume 3, Part 2", "harbour lights", {"volume": 3, "pairs": {("part", 2)}}),
    ("Harbour Lights Part 2 V. 3", "harbour lights", {"volume": 3, "pairs": {("part", 2)}}),
    ("Harbour Lights Chapter 5", "harbour lights", {"pairs": {("chapter", 5)}}),
    ("Harbour Lights Ch. X", "harbour lights", {"pairs": {("chapter", 10)}}),
    ("Harbour Lights Year 2 (Season Two)", "harbour lights", {"pairs": {("year", 2), ("season", 2)}}),
    # a bare number at the very end
    ("Harbour Lights 2", "harbour lights", {"tail": 2, "tail_may_be_volume": True}),
    ("Harbour Lights III (Print)", "harbour lights", {"tail": 3, "tail_may_be_volume": True, "brackets": {"print"}}),
    ("Harbour Lights 2, Volume 3", "harbour lights", {"volume": 3, "tail": 2}),
    ("Harbour Lights 1-3", "harbour lights 1 3", {"numbers": {1, 3}}),
    ("1312", "1312", {"numbers": {1312}}),
    # a number word there is seen, but it is no volume
    ("Squad Seven", "squad", {"tail": 7, "tail_may_be_volume": False}),
    # a single letter needs a volume word; what is not a known number is a word
    ("Harbour Lights X", "harbour lights x", {}),
    ("Harbour Lights Act I", "harbour lights act i", {}),
    ("Harbour Lights Volume XXI", "harbour lights volume xxi", {}),
    ("Harbour Lights Vol. 3a", "harbour lights vol 3a", {}),
    ("Harbour Lights 3rd Tide", "harbour lights 3rd tide", {}),
    ("Harbour Lights (2019)", "harbour lights", {"numbers": {2019}, "brackets": {"2019"}}),
    # nothing but a bracket keeps its words
    ("(Untitled)", "untitled", {"brackets": {"untitled"}}),
    ("Volume 3", "", {"volume": 3}),
])
def test_a_title_is_taken_apart(title, words, expected):
    empty = {"article": None, "volume": None, "pairs": set(), "numbers": set(), "tail": None, "brackets": set()}
    # The mark and the cuts have tests of their own.
    parts = replace(read_title(_fold(title)), mark=None, subtitle_cuts=())
    assert parts == TitleParts(**{
        **empty, "mark": None, "subtitle_cuts": (), "words": tuple(words.split()), "volume_from_title": "volume" in expected,
        "tail_may_be_volume": "volume" not in expected and expected.get("tail") is None, **expected})


def test_the_stated_volume_goes_before_the_one_in_the_title():
    same = read_title("harbour lights, vol. 3", 3.0)
    assert (same.words, same.volume, same.volume_from_title, same.pairs) == (("harbour", "lights"), 3, False, set())
    # The mark that agrees is the volume, a "volume" before a "part".
    part = read_title("harbour lights part 2 volume 3", 2.0)
    assert (part.volume, part.pairs) == (2, {("volume", 3)})
    both = read_title("harbour lights part 3 volume 3", 3.0)
    assert (both.volume, both.pairs) == (3, {("part", 3)})
    # One that contradicts it still tells the book apart.
    other = read_title("harbour lights, vol. 3", 7.0)
    assert (other.volume, other.pairs) == (7, {("volume", 3)})
    assert not read_title("harbour lights 3", 7.0).tail_may_be_volume
    assert (same.mark, part.mark, both.mark, other.mark) == (("volume", 3), ("part", 2), ("volume", 3), None)


@pytest.mark.parametrize("title, stated, cuts", [
    ("Harbour Lights", None, []),
    ("Harbour Lights, Volume 3", None, [2]),
    ("Harbour Lights, Volume 3 Tidewater", None, [2]),
    ("The Harbour Lights (Vol. 3) Tidewater", None, [2]),
    ("Harbour Lights: Tidewater", None, [2]),
    ("Harbour Lights\uff1aTidewater", None, [2]),
    ("Harbour Lights - Tidewater", None, [2]),
    ("Harbour Lights \u2013 Tidewater \u2014 Low", None, [2, 3]),
    ("Harbour Lights (Serial) -- Tidewater", None, [2]),
    ("Harbour-Lights Tidewater\u2014Low", None, []),
    ("Harbour Lights -Tidewater", None, []),
    ("Harbour Lights, Tidewater", None, []),
    ("Harbour Lights (Low: Tide)", None, []),
    # the volume, a counted number or a bare one behind it: what comes before is no run to the end
    ("Harbour Lights: Tidewater, Vol. 3", None, [3]),
    ("Harbour Lights: Tidewater (Vol. 3)", None, [3]),
    ("Harbour Lights: Tidewater, Season 2", None, []),
    ("Harbour Lights: Tidewater 3", None, []),
])
def test_where_a_subtitle_may_begin(title, stated, cuts):
    parts = read_title(_fold(title), stated)
    assert sorted(set(parts.subtitle_cuts)) == cuts


@pytest.mark.parametrize("a, b, how", [
    ("Harbour Lights (Webnovel), Volume 3: Tidewater", "Harbour Lights, Volume 3: Tidewater", SAME_WORDS),
    ("The Glass Ferry", "Glass Ferry", SAME_WORDS),
    ("Harbor Lights, Vol. 3: Tidewater", "Harbour Lights, Volume 3: Tidewater", RESPELLED),
    ("The Colour of Harbour Fog", "The Color of Harbor Fog", RESPELLED),
    ("The Travelling Honour Guard", "The Traveling Honor Guard", RESPELLED),
    ("Harbour Lights, Volume 3", "Harbour Lights, Volume 3: Tidewater", LONGER),
    ("Harbour Lights, Volume 3", "Harbour Lights Vol. 3 - Tidewater", LONGER),
    ("Harbour Lights, Volume 3", "Harbour Lights (Vol. 3) Tidewater: Low Water", LONGER),
    ("Harbour Lights: Tidewater, Volume 3", "Harbour Lights: Tidewater, Volume 3: Low Water", LONGER),
    ("Harbor Lights, Volume 3", "The Harbour Lights, Volume 3: Tidewater", LONGER),
])
def test_how_two_titles_match(a, b, how):
    assert _match(a, b) == how


@pytest.mark.parametrize("a, b, likely", [
    ("Lantern Quay, Volume 3: Undertow", "Lantern Quay (Webserial), Volume 3: Undertow", True),
    ("Harbour Lights, Volume Three", "Harbour Lights, Volume 3", True),
    ("Harbour Lights III", "Harbour Lights, Vol. 3", True),
    ("Harbour Lights 03", "Harbour Lights 3", True),
    ("Harbour Lights (Vol. 3)", "Harbour Lights (Volume 3)", True),
    ("Harbour Lights (Light Novel)", "Harbour Lights [light novel]", True),
    ("Harbour Lights (Print)", "Harbour Lights", True),
    ("Harbour Lights Act II", "Harbour Lights Act 2", True),
    ("1312", "1312", True),
    ("(Untitled)", "Untitled", True),
    # another volume
    ("Harbour Lights (Vol. 3)", "Harbour Lights (Vol. 4)", False),
    ("Harbour Lights, Volume Three", "Harbour Lights, Volume Four", False),
    ("Harbour Lights Part II", "Harbour Lights Part III", False),
    ("Harbour Lights Part I", "Harbour Lights Part V", False),
    ("Harbour Lights Vol. 3 Part 1", "Harbour Lights Vol. 3 Part 2", False),
    ("Harbour Lights Part 2 Volume 3", "Harbour Lights Part 3 Volume 2", False),
    ("Harbour Lights Season 2 Chapter 3", "Harbour Lights Season 3 Chapter 2", False),
    ("Harbour Lights Chapter Three", "Harbour Lights Chapter Four", False),
    ("Harbour Lights 1-3", "Harbour Lights 4-6", False),
    ("Harbour Lights 1-3", "Harbour Lights 3", False),
    ("Harbour Lights 2", "Harbour Lights", False),
    ("Harbour Lights, Vol. 1", "Harbour Lights", False),
    ("Harbour Lights [3]", "Harbour Lights", False),
    # a volume Tome cannot read is a word, and must be the same one
    ("Keeper, Volume XXI", "Keeper, Volume XXII", False),
    ("Keeper Volume Thirty", "Keeper Volume Forty", False),
    ("Keeper Volume Sixty", "Keeper Volume Sixth", False),
    ("Keeper Volume XXXVII", "Keeper Volume XXXVIII", False),
    ("Keeper Thirteenth Year", "Keeper Thirtieth Year", False),
    ("Keeper, Volume XXI", "Keeper, Volume XXI", True),
    ("\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u7b2c\u4e09\u5dfb", "\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u7b2c\u56db\u5dfb", False),
    ("\u6e2f\u306e\u706f\u308a\u7269\u8a9e\u7b2c\u4e09\u5dfb", "\u6e2f\u306e\u706f\u308a\u7269\u8a9e\u7b2c\u56db\u5dfb", False),
    ("\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u4e0a", "\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u4e0b", False),
    ("\u6e2f\u306e\u706f\u308a\u7269\u8a9e \u4e0a", "\u6e2f\u306e\u706f\u308a\u7269\u8a9e  \u4e0a", True),
    ("Harbour Lights Vol. 3a", "Harbour Lights Vol. 3b", False),
    ("Harbour Lights Vol. 3, Part A", "Harbour Lights Vol. 3, Part B", False),
    ("Harbour Lights Act I", "Harbour Lights Act V", False),
    # another edition, or another book beside the series
    ("Harbour Lights (Light Novel)", "Harbour Lights (Manga)", False),
    ("Harbour Lights (Digital)", "Harbour Lights (Print)", False),
    ("Harbour Lights 3 (Light Novel)", "Harbour Lights 3 (Manga)", False),
    ("Keeper, Vol. 3", "Keeper Manga, Vol. 3", False),
    ("Keeper, Vol. 3", "Keeper Side Story, Vol. 3", False),
    ("Keeper Second Season", "Keeper Third Season", False),
    ("Keeper, First Year Vol. 3", "Keeper, Third Year Vol. 3", False),
    ("Keeper, First Year Vol. 3", "Keeper, Vol. 3", False),
    # another word
    ("The Harbour Light Letters: Dawn", "The Harbour Light Letters: Dusk", False),
    ("The Lantern Row", "The Lantern Road", False),
    ("Harbour Lights", "Labour Lights", False),
    # one letter more is another spelling only inside a long word, and never another letter
    ("The Light Keeper", "The Night Keeper", False),
    ("Eastern Harbour", "Western Harbour", False),
    ("The Knights of the Pier", "The Nights of the Pier", False),
    ("Harbour Light", "Harbour Lights", False),
    ("The Sixty Lamps", "The Sixth Lamps", False),
    ("The Silver Pier", "The Sliver Pier", False),
    ("The Pier Boat", "The Pier Boast", False),
    ("The Coat Pier", "The Colat Pier", False),
    ("The Travelling Light", "The Traveling Night", False),
    ("Harbour Lights", "The Long Way Down", False),
    ("Harbour Lights, Vol. 3: Dawn", "Harbour Lights, Vol. 3: Dusk", False),
    # a longer title only counts under the same volume, on one side, with no word in the article's place
    ("Harbour Lights", "Harbour Lights: Tidewater", False),
    ("Harbour Lights, Vol. 3: Tidewater", "The Low Harbour Lights, Vol. 3", False),
    ("Old Harbour Lights, Vol. 3", "The Harbour Lights, Vol. 3", False),
    ("The Harbour Lights, Vol. 3", "Harbour Lights, Vol. 3: Tidewater", False),
    # a book beside the series is no subtitle: nothing sets the word off, or the volume counts it
    ("Keeper Chronicles 2", "Keeper, Vol. 2", False),
    ("Keeper Chronicles 2", "Keeper 2", False),
    ("Keeper Progressive, Vol. 3", "Keeper, Vol. 3", False),
    ("Keeper: Progressive, Vol. 3", "Keeper, Vol. 3", False),
    ("Keeper: Progressive 3", "Keeper, Vol. 3", False),
    ("Keeper, Vol. 3: Chronicles Manga", "Keeper, Vol. 3", False),
    ("Low Keeper: Tidewater, Vol. 3", "Keeper, Vol. 3", False),
    ("Volume 3", "Volume 3", False),        # a volume alone names no book
    ("Volume 3", "Harbour Lights, Volume 3", False),
    ("", "", False),
])
def test_two_titles(a, b, likely):
    assert _likely(a, b) is likely


@pytest.mark.parametrize("a, a_volume, b, b_volume, likely", [
    ("Harbour Lights", 3, "Harbour Lights", 3, True),
    ("Harbour Lights", 3, "Harbour Lights", 4, False),
    ("Harbour Lights", 3, "Harbour Lights", None, True),
    ("Harbour Lights", 10, "Harbour Lights, Vol. 10", None, True),
    ("Harbour Lights", 10, "Harbour Lights, Vol. 1", None, False),
    ("Harbour Lights", 10, "Harbour Lights, Vol. 1", 10, False),
    ("Harbour Lights", 0, "Harbour Lights", 1, False),
    ("Harbour Lights", 5, "Harbour Lights Chapter 5", None, False),
    ("Harbour Lights", 2, "Harbour Lights Year 2", None, False),
    ("Harbour Lights", 3, "Harbour Lights: Tidewater", 3, True),
    ("Harbour Lights: Tidewater", 3, "Harbour Lights, Volume 3", None, True),
    ("Harbour Lights, Volume 3: Tidewater", 3, "Harbour Lights, Volume 3", None, True),
    ("Harbour Lights Vol. 3 - Tidewater", 3, "Harbour Lights, Volume 3", None, True),
    ("Keeper Chronicles", 2, "Keeper", 2, False),
    ("Keeper Chronicles", 2, "Keeper, Vol. 2", None, False),
    ("Keeper", 2, "Keeper Chronicles 2", None, False),
    ("Keeper", 3, "Keeper Progressive, Vol. 3", None, False),
    # a number word at the end is no volume
    ("The Chosen", 1, "The Chosen One", None, False),
    ("The Chosen", 1, "The Chosen One", 1, False),
    ("The Chosen", 1, "The Chosen, Volume One", None, True),
    ("Harbour Lights", 3, "Harbour Lights III", None, True),
    ("Squad Seven", 7, "Squad Seven (Digital)", None, True),
    ("Squad Seven", 2, "Squad Seven (Digital)", None, True),
    ("Harbour Lights", 3, "Harbour Lights: Tidewater", None, False),
    # a part is the volume in many series
    ("Keeper", 2, "Keeper, Part 2", None, True),
    ("Keeper", 3, "Keeper, Part 2", None, False),
    ("Keeper", 2, "Keeper 2", None, True),
    ("Keeper", 2, "Keeper Omnibus 2", None, False),
    ("Keeper", 2, "Keeper Box Set 2", None, False),
    ("Keeper", 2, "Keeper EX 2", None, False),
    # a number both titles end in belongs to the title
    ("Unit No. 8", 8, "Unit No. 8 (Digital)", None, True),
    ("Unit No. 8", 3, "Unit No. 8 (Digital)", None, True),
    ("Unit No. 8", 3, "Unit No. 8 (Digital)", 3, True),
    ("Unit No. 8", 8, "Unit No. 8 (Digital)", 3, False),
    ("Unit No. 8", 3, "Unit No. 8, Vol. 3", None, True),
    ("Unit No. 8", 8, "Unit No. 8, Vol. 3", None, False),
    ("Unit No. 8", 8, "Unit No. 8, Vol. 8", None, True),
    ("Squad Seven", 7, "Squad Seven, Vol. 2", None, False),
    ("Squad Seven", 2, "Squad 7, Vol. 2", None, True),
])
def test_a_stated_volume(a, a_volume, b, b_volume, likely):
    assert _likely(a, b, a_volume, b_volume) is likely


@pytest.mark.parametrize("entry, stated, book, index, likely", [
    # The library counts "Part 2" as a part of the title, not as the volume.
    ("Keeper Part 2 (Digital)", None, "Keeper Part 2", 1, True),
    ("Keeper Part 2 (Digital)", None, "Keeper Part 2", 2, True),
    ("Keeper Part 2 (Digital)", None, "Keeper Part 2", 3, True),
    ("Keeper Part 2 (Digital)", None, "Keeper Part 2", None, True),
    ("Keeper Part 2 (Digital)", 3, "Keeper Part 2", 1, False),
    ("Keeper Part 2 (Digital)", 3, "Keeper Part 2", 2, False),
    ("Keeper Part 2 (Digital)", 3, "Keeper Part 2", 3, True),
    ("Keeper Part 2 (Digital)", 3, "Keeper Part 2", None, False),
    ("Keeper Part 2", None, "Keeper Part 2, Volume 2", 2, True),
    ("Keeper Part 2", None, "Keeper Part 2, Volume 5", 5, True),
    ("Keeper Part 2", None, "Keeper Part 3", 1, False),
    ("Keeper Part 2", None, "Keeper Book 2", 1, False),
    # Then the entry names no volume, and a subtitle needs one.
    ("Keeper Part 2: Tidewater", None, "Keeper Part 2", 2, True),
    ("Keeper Part 2: Tidewater", None, "Keeper Part 2", None, True),
    ("Keeper Part 2: Tidewater", None, "Keeper Part 2", 3, False),
    ("Harbour Lights, Volume 3", None, "Harbour Lights, Volume 3: Tidewater", 3, True),
    ("Harbour Lights, Volume 3", None, "Harbour Lights, Volume 3: Tidewater", None, True),
    ("Harbour Lights, Volume 3", None, "Harbour Lights, Volume 3: Tidewater", 7, False),
])
def test_a_number_both_titles_name_may_belong_to_the_title(entry, stated, book, index, likely):
    found = title_match(read_title(_fold(entry), stated), read_title(_fold(book), index))
    assert (found is not None) is likely


@pytest.mark.parametrize("title, volume, says", [
    ("Harbour Lights, Vol. 3", 3, True),
    ("Lantern Row, Volume Ten", 10, True),
    ("Harbour Lights (Part III)", 3, True),
    ("Harbour Lights Part 2 Volume 3", 2, True),
    ("Harbour Lights, Vol. 3", 7, False),
    ("Harbour Lights, Season 3", 3, False),
    ("Harbour Lights 3", 3, False),
    ("Unit No. 8", 3, False),
    ("Unit No. 8", 8, False),
    ("Harbour Lights", 3, False),
])
def test_whether_a_title_says_its_volume(title, volume, says):
    assert volume_in_title(title, volume) is says


def test_a_long_odd_title_is_read_quickly():
    """Titles come from a reader's sync, at most 500 characters of anything."""
    import time
    began = time.perf_counter()
    for text in ("(" * 500, "[({" * 166, "1 " * 250, "v " * 250, "v" + "." * 499, ("v" + "." * 9) * 50,
                 "1" * 499 + "x", " -" * 249, ": " * 250, "a: " * 166, "part 2 " * 71, "vol. 1 " * 71, "1" + " -" * 249, "part part " * 50):
        parts = read_title(_fold(text))
        title_match(parts, parts)
    words = [" ".join(f"{stem}{a}{b}s" for a in "abcdefgh" for b in "abcdefgh") for stem in ("lant", "lanmt")]
    title_match(read_title(words[0]), read_title(words[1]))
    assert time.perf_counter() - began < 2
