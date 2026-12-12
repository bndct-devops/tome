"""The annotation baseline must never be ahead of the highlights on disk.

The plugin tells "deleted here" from "new from another device" with a
baseline: the highlights this copy of the book had after the last sync. The
baseline used to be written to the plugin's state file at once, while KOReader
writes the highlights to the book's sidecar later. A crash in between left a
baseline listing highlights the sidecar never got, and the next sync sent them
to Tome as deletes (reported on #360: 14 highlights tombstoned, twice).

These tests run the generated plugin under LuaJIT with a small model of the
two files on disk, restart "KOReader" from that disk, and read what the plugin
sends.
"""
import shutil
import subprocess

import pytest

from backend.api.tome_sync import _main_impl_lua


def _cut(lua, header):
    start = lua.index(header)
    return lua[start:lua.index("\nend\n", start) + 5]


HARNESS = '''
rapidjson = {null = newproxy()}
logger = {info = function() end, warn = function() end, dbg = function() end}
UIManager = {setDirty = function() end}
Event = {new = function(_, ...) return {...} end}
TomeSync = {}

local function copy(v)
    if type(v) ~= "table" then return v end
    local out = {}
    for k, x in pairs(v) do out[k] = copy(x) end
    return out
end

-- What is on disk: the book's sidecar and the plugin's own state file.
disk = {sidecar = {}, state = {}}
-- What Tome holds and what the plugin sent to it.
server = {annotations = {}, tombstones = {}, down = false}
sent = {}
-- false = KOReader dies before the sidecar is written.
sidecar_writes = true

function apiRequest(method, path, body)
    if server.down then return nil end
    table.insert(sent, copy(body))
    return {annotations = copy(server.annotations), tombstones = copy(server.tombstones)}
end

function TomeSync:_saveState(key, value) disk.state[key] = copy(value) end

-- Start KOReader and open the book: everything in memory comes from disk.
function boot()
    local data = copy(disk.sidecar)
    data.annotations = data.annotations or {}
    local ui = {
        rolling = true, handleEvent = function() end,
        annotation = {annotations = data.annotations,
                      addItem = function(a, item) table.insert(a.annotations, item) end},
        doc_settings = {data = data,
                        readSetting = function(s, k) return s.data[k] end,
                        saveSetting = function(s, k, v) s.data[k] = v end},
        document = {getTextFromXPointers = function() return "words" end},
    }
    -- ReaderUI:saveSettings(): the annotations and every other sidecar key
    -- go to disk in one file.
    ui.saveSettings = function()
        if sidecar_writes then disk.sidecar = copy(data) end
    end
    sent = {}
    return setmetatable({
        book_id = 7, ui = ui, repair_map = {}, adopt_pending = {},
        annot_baseline = copy(disk.state.tomesync_annot_baseline or {}),
    }, {__index = TomeSync})
end

function highlight(n, stamp)
    return {page = "/body/p[" .. n .. "]/text().0", pos0 = "/body/p[" .. n .. "]/text().0",
            pos1 = "/body/p[" .. n .. "]/text().5", text = "words", drawer = "lighten",
            datetime = stamp or "2026-12-01 10:00:00"}
end

function foreign(n)
    return {anchor = "/body/p[" .. n .. "]/text().0", anchor_end = "/body/p[" .. n .. "]/text().5",
            highlighted_text = "words", datetime = "2026-12-02 09:00:00"}
end

function deletes()
    local out = {}
    for _, body in ipairs(sent) do
        for _, d in ipairs(body.deletes or {}) do table.insert(out, d.anchor) end
    end
    table.sort(out)
    return out
end

function upserts()
    local n = 0
    for _, body in ipairs(sent) do n = n + #(body.upserts or {}) end
    return n
end

-- One highlight made on this device, synced, book closed normally.
function settled_book()
    disk.sidecar = {annotations = {highlight(1)}}
    local self = boot()
    assert(self:_syncAnnotations())
    self.ui.saveSettings()
    assert(#disk.sidecar.annotations == 1)
    server.annotations = {foreign(1)}
end
'''

FUNCTIONS = (
    "local function jval(", "local function cleanAnnotation(",
    "local function annotMtime(", "local function annotAnchor(", "local function isWebAnchor(",
    "function TomeSync:_annotItem(", "function TomeSync:_localAnnotationMap(",
    "function TomeSync:_applyServerState(", "function TomeSync:_applyForeign(",
    "function TomeSync:_syncAnnotations(",
)


def _run(scenario):
    luajit = shutil.which("luajit")
    if luajit is None:
        pytest.skip("luajit not installed")
    lua = _main_impl_lua("http://example.invalid", "test-key", "tester")
    functions = "".join(_cut(lua, header) for header in FUNCTIONS)
    result = subprocess.run([luajit, "-"], input=HARNESS + functions + scenario,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_crash_after_import_does_not_delete_the_imported_highlights():
    """The reported case: highlights arrive from another device, KOReader
    crashes before it writes the sidecar, the book is opened again."""
    _run('''
settled_book()
server.annotations = {foreign(1), foreign(2), foreign(3)}

local self = boot()
sidecar_writes = false                    -- the crash: nothing reaches the sidecar
assert(self:_syncAnnotations())
assert(#self.ui.annotation.annotations == 3, "both highlights were imported")

sidecar_writes = true
self = boot()                             -- restart: the sidecar has one highlight
assert(#self.ui.annotation.annotations == 1)
assert(self:_syncAnnotations())
assert(#deletes() == 0, "sent deletes: " .. table.concat(deletes(), ", "))
assert(#self.ui.annotation.annotations == 3, "the highlights are imported again")
''')


def test_sync_that_imports_writes_highlights_and_baseline_together():
    _run('''
settled_book()
server.annotations = {foreign(1), foreign(2), foreign(3)}

local self = boot()
assert(self:_syncAnnotations())
assert(#disk.sidecar.annotations == 3, "the sidecar was written by the sync itself")
local n = 0
for anchor in pairs(disk.sidecar.tomesync_annot_baseline) do n = n + 1 end
assert(n == 3)

self = boot()
assert(self:_syncAnnotations())
assert(#deletes() == 0 and upserts() == 0, "nothing left to send after a restart")
''')


def test_highlight_deleted_on_the_device_is_still_sent_as_a_delete():
    _run('''
settled_book()
server.annotations = {foreign(1), foreign(2)}
local self = boot()
assert(self:_syncAnnotations())

self = boot()
table.remove(self.ui.annotation.annotations, 2)
assert(self:_syncAnnotations())
local d = deletes()
assert(#d == 1 and d[1] == "/body/p[2]/text().0", "sent deletes: " .. table.concat(d, ", "))
''')


def test_baseline_from_an_older_build_is_not_taken_over():
    """Before build 57 the baseline was in the plugin's state file and could
    already list highlights the sidecar never got. The first sync after the
    update sends no deletes and drops the old copy."""
    _run('''
disk.sidecar = {annotations = {highlight(1)}, tomesync_annot_bound = true}
disk.state.tomesync_annot_baseline = {["7"] = {
    ["/body/p[1]/text().0"] = "2026-12-01 10:00:00",
    ["/body/p[2]/text().0"] = "2026-12-02 09:00:00",
    ["/body/p[3]/text().0"] = "2026-12-02 09:00:00",
}, ["8"] = {["/body/p[1]/text().0"] = "2026-11-01 10:00:00"}}
server.annotations = {foreign(1), foreign(2), foreign(3)}

local self = boot()
assert(self:_syncAnnotations())
assert(#deletes() == 0, "sent deletes: " .. table.concat(deletes(), ", "))
assert(#self.ui.annotation.annotations == 3)
assert(disk.state.tomesync_annot_baseline["7"] == nil, "old copy dropped for this book")
assert(disk.state.tomesync_annot_baseline["8"] ~= nil, "other books keep theirs until they sync")
''')


def test_book_downloaded_again_does_not_delete_its_highlights():
    _run('''
settled_book()
server.annotations = {foreign(1), foreign(2)}
local self = boot()
assert(self:_syncAnnotations())

disk.sidecar = {}                         -- new copy of the book: empty sidecar
self = boot()
assert(self:_syncAnnotations())
assert(#deletes() == 0, "sent deletes: " .. table.concat(deletes(), ", "))
assert(#self.ui.annotation.annotations == 2)
''')


def test_failed_request_keeps_the_baseline():
    _run('''
settled_book()
server.annotations = {foreign(1), foreign(2)}
local self = boot()
assert(self:_syncAnnotations())

self = boot()
table.remove(self.ui.annotation.annotations, 2)
server.down = true
assert(self:_syncAnnotations() == nil)
server.down = false
assert(self:_syncAnnotations())
local d = deletes()
assert(#d == 1 and d[1] == "/body/p[2]/text().0", "the delete is sent once Tome answers")
''')
