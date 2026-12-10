"""JSON null must not enter KOReader's annotation UI or timestamp comparisons.

rapidjson decodes null as truthy userdata. An absent note copied verbatim into
an annotation is treated as a note by ReaderBookmark.getBookmarkType, then
crashes getBookmarkItemText when it concatenates that userdata. A null
datetime_updated similarly outranks the valid creation-date fallback in Lua.
Run the generated plugin methods under LuaJIT, with a userdata null sentinel.
"""
import shutil
import subprocess

import pytest

from backend.api.tome_sync import _main_impl_lua
from backend.models.tome_sync import Annotation, ApiKey


def test_annotation_responses_omit_nulls_for_older_plugins(client, db, admin_user, make_book):
    user, _ = admin_user
    book = make_book()
    key = ApiKey.generate()
    db.add(ApiKey(user_id=user.id, key_hash=ApiKey.hash_key(key), key_prefix=key[:11], label="test"))
    db.add(Annotation(
        user_id=user.id, book_id=book.id, anchor="/body/p[1]/text().0",
        highlighted_text="A highlight without a note",
        koreader_datetime="2026-12-01 10:00:00",
    ))
    db.commit()
    headers = {"Authorization": f"Bearer {key}"}
    url = f"/api/tome-sync/annotations/{book.id}"
    for response in (client.get(url, headers=headers),
                     client.post(url + "/sync", headers=headers, json={"upserts": [], "deletes": []})):
        assert response.status_code == 200, response.text
        item, = response.json()["annotations"]
        assert item["highlighted_text"] == "A highlight without a note"
        assert item["datetime"] == "2026-12-01 10:00:00"
        assert all(value is not None for value in item.values())
        assert "note" not in item
        assert "datetime_updated" not in item


def _cut(lua, header):
    start = lua.index(header)
    return lua[start:lua.index("\nend\n", start) + 5]


def _run(scenario):
    luajit = shutil.which("luajit")
    if luajit is None:
        pytest.skip("luajit not installed")
    lua = _main_impl_lua("http://example.invalid", "test-key", "tester")
    functions = "".join(_cut(lua, header) for header in (
        "local function jval(", "local function cleanAnnotation(",
        "local function annotMtime(", "local function annotAnchor(", "local function isWebAnchor(",
        "function TomeSync:_localAnnotationMap(", "function TomeSync:_applyServerState(",
        "function TomeSync:_applyForeign(",
    ) if header != "local function cleanAnnotation(" or header in lua)
    harness = '''
NULL = newproxy()
rapidjson = {null = NULL}
TomeSync = {}
logger = {info = function() end}
UIManager = {setDirty = function() end}
Event = {new = function(_, ...) return {...} end}
local ann = {annotations = {}, addItem = function(a, item)
    table.insert(a.annotations, item)
end}
local self = setmetatable({book_id = 1, ui = {
    rolling = true, annotation = ann, handleEvent = function() end,
    document = {getTextFromXPointers = function() return "test text" end}
}}, {__index = TomeSync})
local function remote(note)
    return {anchor = "/body/p[1]/text().0", anchor_end = "/body/p[1]/text().9",
            highlighted_text = "test text", note = note, chapter = NULL, color = NULL,
            datetime = "2026-12-01 10:00:00", datetime_updated = NULL}
end
'''
    result = subprocess.run([luajit, "-"], input=harness + functions + scenario,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_foreign_highlight_without_note_is_safe_to_display():
    _run('''
assert(self:_applyForeign(ann, remote(NULL)))
local item = ann.annotations[1]
assert(item.note == nil and item.chapter == nil and item.color == nil)
assert(item.datetime_updated == nil)
-- ReaderBookmark uses truthiness to classify notes, then concatenates them.
local text = item.text
if item.note then text = text .. item.note end
assert(text == "test text")
''')


def test_null_modification_date_falls_back_to_creation_date():
    _run('''
ann.annotations[1] = {pos0 = "/body/p[1]/text().0", text = "old text",
                      note = "old note", datetime = "2026-11-01 10:00:00"}
self:_applyServerState({remote(NULL)}, {})
assert(ann.annotations[1].text == "test text")
assert(ann.annotations[1].note == nil)
''')


def test_existing_null_userdata_is_removed_before_baseline_comparisons():
    _run('''
ann.annotations[1] = {pos0 = "/body/p[1]/text().0", text = "test text", note = NULL,
                      datetime = "2026-12-01 10:00:00", datetime_updated = NULL}
local map = self:_localAnnotationMap()
assert(map["/body/p[1]/text().0"].mtime == "2026-12-01 10:00:00")
assert(ann.annotations[1].note == nil and ann.annotations[1].datetime_updated == nil)
''')


def test_real_notes_survive_annotation_import():
    _run('''
assert(self:_applyForeign(ann, remote("a real note")))
assert(ann.annotations[1].note == "a real note")
''')


def test_null_deletion_timestamp_is_safe_to_compare():
    _run('''
ann.annotations[1] = {pos0 = "/body/p[1]/text().0", text = "test text",
                      datetime = "2026-12-01 10:00:00"}
self:_applyServerState({}, {{anchor = "/body/p[1]/text().0", deleted_at = NULL}})
assert(#ann.annotations == 1)
''')
