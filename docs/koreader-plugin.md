# TomeSync KOReader Plugin

Syncs reading progress and sessions between KOReader and your Tome library.

---

## Setup

**KOReader version.** Use the current KOReader release; the plugin is developed and tested against the latest stable (v2025.08 at the time of writing) and self-updates alongside Tome. Minimum for all features is **v2024.07** (highlights sync uses KOReader's annotations API). Older releases still load the plugin, but features that need a newer API are disabled: metadata sync needs v2023.10 or newer, and the file browser refreshes ratings only after a restart before v2025.04.

1. Open Tome in your browser at `http://<your-server>:<port>/settings`
2. Scroll to the **KOReader** section
3. Click **Download Plugin**
4. Extract the ZIP to `koreader/plugins/` on your device so you have `koreader/plugins/tomesync.koplugin/main.lua`
5. Restart KOReader

The plugin is pre-configured with your server URL and API key. No manual configuration needed. If the server address ever changes later, it can be edited on the device — see [Moving servers & switching accounts](#moving-servers--switching-accounts).

**Important:** Download the plugin from the same address your e-reader can reach. If your server is at `<your-server-ip>:8080`, open the settings page at that address before downloading.

---

## Features

- **Reading sync** -- position, progress, and reading sessions sync between KOReader and Tome's web reader
- **Rating sync** -- KOReader's native star rating and review sync both ways with Tome
- **Reading status on the device** -- a book you finish on one device, or mark read in Tome, shows as finished in KOReader on your other devices
- **Metadata sync** -- Tome's title, author, series, tags, description and cover are written into KOReader's custom metadata for the books on your device (opt-in; the book files are never modified)
- **Reading-history import** -- backfill Tome's Stats with KOReader's own per-page reading history from before TomeSync (reading time and pages only -- never your read/unread status)
- **Series browser** -- browse your library's series and download entire series to your device in one tap
- **Offline-safe** -- everything works seamlessly when your server is unreachable; sessions queue and flush later
- **Context-aware menu** -- different options when a book is open vs. from the home screen

---

## How It Works

### Book Matching

When you open a book, the plugin tries to match the file to a book in your Tome library:

1. Checks its local cache for a known mapping
2. If not cached, sends the filename to `GET /api/tome-sync/resolve?filename=<name>`
3. The server matches by file path, title, and volume number (e.g. `Vol. 1` in the filename matches `series_index = 1`)
4. Once resolved, the mapping is cached locally so future opens are instant

Books downloaded via OPDS are matched automatically. Books sideloaded from other sources will also match as long as the filename contains the book title.

### Books Tome does not have

A book you copied to the device yourself and never uploaded to Tome has nothing to match. Since build 58 the plugin has Tome add it **without a file**, so its position, reading time, highlights and rating sync like any other book:

- It happens after three page turns in the book, or at once with **Sync now**. A file you only open and close adds nothing.
- The entry is made from the file's own title, author, series and ISBN (the file name when the file names nothing).
- If exactly one book in your library has the same title and the same authors, the file is linked to that book and no second entry is made. If several match, Tome does not choose and the book stays unsynced; link it by hand on the book page, or rename the file so it holds the title.
- The entry shows in your own Library with a **No file** badge. Only you see it. It is the same kind of entry an Xteink or other KOSync reader makes for a sideloaded book, and the same file on both devices lands on the same entry.
- Delete the entry in Tome and it is not made again from that file.
- If you upload the book to Tome later, the reading moves to the uploaded book and the entry without a file goes. With the very same file this happens by itself: at once when you upload it yourself, at the device's next sync when someone else added it. With another edition of the file, open the entry without a file in Tome: it names the book in your library it probably is. **Move my reading there** moves sessions, progress, highlights and rating to that book (one you rated already keeps its rating) and removes the entry; **Choose another book** (or **Choose a book** when Tome suggests none) lets you pick it yourself. Either way the device follows to the uploaded book on its next sync, nothing to do on it.

**Upload it from the reader (build 60+).** While such a book is open, the TomeSync menu has **Upload this book to Tome**. The plugin first asks Tome whether it would take the file, shows the size, and sends it once you confirm; KOReader shows the progress and waits until it is done.

- The entry itself becomes a book in your library, stored in the same folder layout as a web upload. Its position, reading time, highlights and rating stay on it. Title, author, series and anything else you set on the entry are kept; the file only fills in what is missing, such as the cover and the description.
- Who can see it follows the rules of a web upload. A member's upload that is in no library is only visible to that member and to admins, until it is filed into a library others can see. An admin's upload that is in no library is visible to everyone on the server. Comics and manga go into the library of their type, which everyone can see unless you made it private. When everyone will see the book, the question before the upload says so.
- Members and admins can upload, guests cannot. Nothing is ever uploaded without the tap.
- The largest file is set by `TOME_MAX_UPLOAD_MB` on the server (4096 MB by default). A reverse proxy in front of Tome can have a lower limit of its own, for example `client_max_body_size` in nginx or `request_body max_size` in Caddy. The plugin then says that the file is too large for a proxy; when the proxy only cuts the connection, it says that the upload did not finish and names the limit as a possible reason. Raise the limit there; trying again does not help.
- EPUB, PDF, CBZ, CBR and MOBI are accepted, and only the file the entry was made for. An entry that a KOSync client made by file name cannot be checked that way; upload that book in the web app. If your library already holds that very file, nothing is sent and your reading moves to that book.
- If the upload fails, the entry stays as it was and you can try again. The menu item goes once Tome has the file.

It needs a Tome server from the same release or newer; with an older server the plugin says so once and the menu item stays hidden until KOReader restarts.

Switch the entries off under **Settings → Add books Tome does not have**. It needs a Tome server from the same release or newer; on an older server the plugin behaves as before.

If no match is found, the plugin silently skips sync for that book.

### When It Syncs

| Event | What happens |
|---|---|
| **Open a book** | Pulls latest position from server. If the server is ahead, jumps to that position. Also reconciles the book's rating with Tome. |
| **Every 50 page turns** | Pushes current position to server (heartbeat). |
| **Close the lid (suspend)** | Pushes position, records a reading session, and pushes a rating you set this session. |
| **Open the lid (resume)** | Starts a new session, pushes position, and flushes any pending offline sessions. |
| **Close a book** | Pushes final position, records a reading session, and pushes a rating you set this session. |
| **"Sync now" in menu** | Manual push of current position and flushes pending offline sessions. Also applies Tome's reading status to the books on the device (build 54+). |
| **Launch, wake, WiFi connects** | Applies Tome's reading status to the books on the device (build 54+, at most once every two minutes). See [Reading status on the device](#reading-status-on-the-device). |

### Web Reader → KOReader Sync

Progress saved in Tome's built-in web reader is written to `TomeSyncPosition` on the server. When you next open the same book in KOReader, the plugin detects the server is ahead and jumps to the position you left off at in the browser. This makes the web reader and KOReader fully bidirectional — you can switch between them without losing your place.

### Reading Sessions

Every time you close the lid or close a book, the plugin records a session with:

- Start and end timestamps
- Duration in seconds
- Progress at start and end (percentage)
- Number of page turns
- Device name

Sessions shorter than 10 seconds are filtered out. Each session has a unique ID to prevent duplicates.

These sessions power the **Stats** page in Tome, showing reading time, streaks, and charts.

### Reading-History Import

KOReader keeps its own per-page reading log in `statistics.sqlite3` — often going back
years, long before you installed TomeSync. The plugin can import that log into Tome so
your **Stats** page reflects reading from before TomeSync existed.

- Enable **TomeSync > Auto-sync reading history on launch**, or run it once from
  **TomeSync > Sync reading history** (also assignable to a gesture).
- The first sync pushes your **entire** history; it is **chunked and resumable** — the
  server tracks a per-device watermark and ignores duplicates, so it survives the device
  sleeping or Wi-Fi dropping mid-sync. Later syncs send only new reading.
- It imports **reading time and pages only** — it never changes your read/unread status.
  That stays yours to set (only the live progress sync above moves status).
- Books are matched to your library by title/series/volume; anything the matcher can't
  place confidently is left out rather than guessed at, so nothing wrong appears in your
  stats. Multiple devices each sync their own history without double-counting the same
  reading.

### Reading Status

The server automatically updates the book's reading status based on progress:

- **unread** to **reading** when progress > 0%
- **reading** to **read** when progress >= 99%

From build 54 the status also travels the other way, see
[Reading status on the device](#reading-status-on-the-device).

### Series Download

The plugin can browse and download entire series directly to your device.

**From the home screen (no book open):**

1. Open the wrench menu, find **TomeSync > Browse series**
2. A list shows all series in your Tome library with book counts and authors
3. Tap a series to download all books in it

**From inside a book:**

- **Download full series** -- downloads every book in the current book's series
- **Download rest of series** -- downloads only books after your current volume (based on series_index)

**How downloads work:**

- Books are organized by book type and series: `<home_dir>/<book_type>/<Series Name>/` (e.g. `books/manga/One Piece/`, `books/light_novel/Black Summoner/`). The base directory is KOReader's home folder if set, falling back to `download_dir` then `lastdir`.
- The book type (manga, light_novel, book, comic) comes from Tome's metadata
- Filenames mirror Tome's OPDS naming: `Vol. N — Title.ext` for volumes in a series, plain `Title.ext` otherwise. This keeps light-novel volumes that share a title from clobbering each other.
- Format preference: epub > kepub.epub > cbz > pdf > mobi > azw3
- Books already on the device are skipped (matched by book ID, not filename)
- A live progress popup shows "Downloading N of M — Title" as each book is fetched
- Downloaded books are automatically registered in the book map, so sync works immediately when you open them
- A summary shows downloaded/skipped/failed counts when finished

### Download location & naming

By default downloads are filed as described above (`<book_type>/<Series Name>/Vol. N — Title.ext`, standalones under their author). **Settings → Download location & naming** changes this. The setting applies to *every* way books reach the device — the series browser, the in-book series downloads, and the Send-to-KOReader inbox all share one downloader. It is per-device and stored in KOReader's own settings, so your phone can use a different layout than your e-reader, and it survives plugin updates.

Three options:

- **Default (type and series folders)** — the layout above. This is also what runs when no template is set, on exactly the same code path as before the setting existed.
- **Flat in home folder** — every book lands directly in the home folder, named `Series - NN - Title.ext`. Series and volume are dropped for books that have none, so a standalone is just `Title.ext`. For people who keep everything unsorted in one place.
- **Custom template** — build the path yourself, Sonarr/Radarr-style.

#### Custom templates

A template is a **free-form string**: tokens, literal text, and `/` folder separators in any combination. The dialog pre-fills a suggestion (`{book_type}/{series}/{volume:00} - {title}`) purely as a starting point — delete it and write anything. Tokens can repeat, literals can appear anywhere, folders can nest as deep as you like.

**Token reference** (the complete set — anything else is rejected):

| Token | Renders as | Empty when |
|---|---|---|
| `{book_type}` | Tome book-type slug (`manga`, `light_novel`, `novel`, ...) | never (falls back to `book`) |
| `{series}` | series name | book has no series |
| `{volume}` | series index as-is (`3`, `12`, `1.5`) | book has no series index |
| `{volume:00}` | zero-padded series index (`03`); pad width = number of zeros, so `{volume:000}` gives `003`. Fractional volumes (`1.5`) are never padded. | book has no series index |
| `{title}` | book title | never |
| `{author}` | author name | author unknown |

**Case modifiers:** wrap a token *name* in `Lower(...)` or `Upper(...)` — `{Lower(series)}`, `{Upper(book_type)}`. No inner braces: `{Lower({series})}` is not valid syntax.

**Rules:**

- `/` starts a new folder. Everything between slashes becomes one folder (or, for the last part, the filename).
- The file extension (`.epub`, `.cbz`, ...) is **appended automatically** — never write it in the template.
- Anything that isn't a token is literal text and is kept verbatim.

**Examples** (Berserk vol. 3, "The Egg of the King", Kentaro Miura, type `manga`):

| Template | Result |
|---|---|
| `{title}` | `The Egg of the King.epub` |
| `{series} - {volume:00} - {title}` | `Berserk - 03 - The Egg of the King.epub` (this is the flat preset) |
| `Tome/{series}/{title}` | `Tome/Berserk/The Egg of the King.epub` — literal folder name |
| `{author}/{series} {volume:000} {title}` | `Kentaro Miura/Berserk 003 The Egg of the King.epub` |
| `{Upper(series)}/vol{volume} - {Lower(title)}` | `BERSERK/vol3 - the egg of the king.epub` |
| `{book_type}/{series}/{series} v{volume}` | `manga/Berserk/Berserk v3.epub` — tokens may repeat |

**Books without a series (or volume, or author):** empty tokens disappear, *together with orphaned separators around them* — spaces, `-`, `_` and `,` left dangling by a vanished token are tidied up, and a folder segment that renders entirely empty is dropped. So one template serves series books and standalones:

| Template | Series book | Standalone |
|---|---|---|
| `{series} - {volume:00} - {title}` | `Berserk - 03 - The Egg of the King.epub` | `Frankenstein.epub` |
| `{book_type}/{series}/{volume:00} - {title}` | `manga/Berserk/03 - The Egg of the King.epub` | `novel/Frankenstein.epub` (series folder dropped) |

One caveat: the cleanup removes orphaned *separators*, not orphaned *words*. A literal glued to a token — `Vol. {volume}` — leaves `Vol` behind when the book has no volume (`Vol - Title.epub`). If your library mixes series books and standalones, keep bare separators around tokens that can be empty (`{volume:00} - {title}`), the way both presets do. There is no conditional syntax ("include this text only when the token exists") — if you need that, open an issue.

**Validation and safety:**

- Templates are validated when you tap **Save**: an unknown token (or a template that renders to nothing) is rejected on the spot with an error, and a valid template shows a preview of the resulting filename. A typo can't silently misfile your downloads.
- Every path segment is sanitized for the filesystem, and `..` segments are discarded — a template can never place files outside the download base folder.
- A `/` *inside* a metadata value (a title like `Fate/Zero`) becomes `-`; only slashes you write in the template create folders.
- If a saved template somehow renders empty for a particular book (e.g. it only uses `{series}` and the book has none), that book falls back to the default layout rather than failing.
- Leave the dialog's input empty and save to clear the template and restore the default layout.

**Changing the setting later** only affects *future* downloads: books already on the device are remembered by book ID and stay skipped regardless of where they live, and previously downloaded files are not moved.

---

## Offline and Unreachable Server

The plugin is designed to work seamlessly when your server is not reachable -- whether you are on a plane, commuting without VPN access, or your server is simply down.

### What happens when you are offline

- **No WiFi at all:** Every sync request is skipped instantly. There is zero delay or freezing. You will not notice anything different while reading.
- **WiFi connected but server unreachable** (e.g. public WiFi without VPN, or the server is down): a request times out after 5 seconds, and KOReader holds the screen while it waits. Since build 49 the plugin backs off after the first miss and skips requests for 1 minute, then 2, 4, 8 and at most 15 minutes between tries, so a dead server costs one short pause rather than one on every sync. A request that gets through, WiFi reconnecting, or any TomeSync action you start (Sync now, Test connection, a download) resets it. Opening a book never waits on the network: the book appears first and the position pull runs after. If the server is only reachable at a different address on some networks, set a **Fallback server URL** (see [Moving servers & switching accounts](#moving-servers--switching-accounts)).
- **Reading sessions are saved locally:** If a session cannot be sent to the server (because you are offline when you close the lid or the book), it is saved to disk and retried automatically the next time you open the lid with a working connection.
- **Positions are remembered too:** a position that could not be sent is kept per book so a sync code (below) can carry it. Positions are not re-sent on reconnect on purpose: the server keeps the latest write, and a stale device position must not overwrite what your phone did meanwhile. The next time you open or wake the book with WiFi, its current position is pushed as usual.

### Typical commute flow

1. You start reading on the train (no server access)
2. All sync silently skips -- reading is completely uninterrupted
3. You close the lid -- the session is saved locally on your device
4. You get home, open a book -- within the first 50 page turns, the plugin flushes all saved sessions to the server
5. Your Stats page and reading progress are up to date

Sessions also flush when you tap "Sync now" in the menu, or when WiFi reconnects and you resume reading.

### Sync code: hand offline reading to your phone

Travelling, hotel WiFi with a captive portal, a device that never sees the home network: when the e-reader is offline but your phone is not, the plugin can hand its queue over through the screen.

1. On the device: **TomeSync → Show sync code** (or the gesture *TomeSync: Show sync code*). Everything that could not be sent since the last scan - sessions, positions, ratings - is rendered as a QR code. The book you are reading is included too: showing the code ends the sitting so far, like closing the lid, and starts a new one. A long offline stretch spreads over several pages; tap to turn.
2. On the phone: scan it with the **Tome app** (Home, the viewfinder button beside your avatar, or Settings → KOReader) or the **web UI** (Settings → KOReader → *Scan a sync code*; live camera on HTTPS, or take a photo of the screen and pick it). The phone reads page after page and posts the set to Tome.
3. Tome shows what landed: which books, cover, sessions and time, pages turned, progress before and after, whether a position was applied or kept because the server already had a newer one.
4. Back on the device, answer **Scanned** and the next code only carries newer reading. **Later** keeps everything in the code.

Nothing is removed from the device by scanning. The queue still flushes over WiFi later; Tome ignores what it already has (sessions carry the same dedup key as the normal sync, positions never overwrite a newer server position). Highlights and notes are not part of the code - they sync on the next real connection. The code carries the device's clock, so a device whose time is clearly wrong (ahead of the server, or days behind) gets its timestamps corrected; a code scanned a while after it was shown is not mistaken for a wrong clock.

### Limits

- Up to 200 sessions can be saved locally. If you go offline for an extremely long time, the oldest sessions are dropped to prevent unbounded storage use.
- Sessions saved locally survive KOReader restarts -- they are stored in KOReader's settings file.
- The backoff counter (3 failures before giving up) resets automatically on the next successful request. You can also reset it manually via **Settings → Test connection** in the plugin menu.

---

## Menu

The plugin menu is context-aware. It self-registers in the **wrench menu** (after Calibre) under **TomeSync** and shows different options depending on whether a book is open.

### Always visible

| Option | Description |
|---|---|
| **Browse series** | Opens the series browser. Lists all series with book count and author. Tap to download. |
| **Sync reading history** | Imports KOReader's per-page reading log into Tome's Stats (time and pages only). First run backfills everything; chunked and resumable. See [Reading-History Import](#reading-history-import). |
| **Sync closed books** | Library sweep: adopts status, rating and progress from books on the device TomeSync has never synced (read before Tome, sideloaded). Only fills what Tome doesn't already have. |
| **Apply Tome metadata now** | Writes Tome's title, author, series, tags, description and cover for the books on this device into KOReader's custom metadata, then shows a summary. Runs regardless of the automatic setting. See [Metadata sync](#metadata-sync-tome---koreader). |
| **Show sync code (N)** | Renders the unsent sessions, positions and ratings as a QR code for a phone to scan. N is how many unsent items are waiting (sessions, positions and ratings that could not be sent). See [Sync code](#sync-code-hand-offline-reading-to-your-phone). |
| **Bedtime** | Submenu for the card at a chapter end (build 61+): the time, whether **Good night** puts the reader to sleep, and **Stop after this chapter**. See [Bedtime and the card at a chapter end](#bedtime-and-the-card-at-a-chapter-end). |
| **Settings** | Submenu with persistent options and diagnostics (see below). |
| **About** | Version info (semver + build). |

### Only when a book is open

| Option | Description |
|---|---|
| **Download full series** | Downloads all books in the current book's series. |
| **Download rest of series** | Downloads books after the current volume only. |
| **Sync now** | Pushes current position, highlights/notes, and flushes any pending offline sessions. |
| **Upload this book to Tome** | Only while the open book is one Tome has no file for (build 60+). Sends the file, and the entry becomes a book in your library. See [Books Tome does not have](#books-tome-does-not-have). |
| **Tracking: on / paused** | Pauses automatic session tracking and syncing for the current KOReader run. Resets to on at the next start — it is not a permanent setting. Manual actions (Sync now, downloads) still work while paused. |
| **Pending sessions (N)** | Shows how many sessions are queued for sync. Tap for details. |

### Settings submenu

| Option | Description |
|---|---|
| **Auto-connect WiFi when needed** | Opt-in toggle, off by default. When a TomeSync action needs the server and WiFi is down, KOReader re-establishes the connection first (honouring your KOReader WiFi prompt/auto-enable setting), then runs the action. Helps devices that aggressively sleep WiFi, e.g. PocketBook. Only user-initiated actions reconnect — background tracking never turns the radio on. |
| **Download location & naming** | Where downloads (series, inbox) are filed: the default type/series layout, flat in the home folder, or a custom token template. Per-device. See [Download location & naming](#download-location--naming). |
| **Test connection** | Verifies the server is reachable. Also resets the backoff counter if the server was previously unreachable. |
| **Re-resolve all books** | Wipes the local filename-to-book-ID cache. Use if a book matched incorrectly. |
| **Add books Tome does not have** | On by default (build 58+). A book on the device that is not in your Tome library gets an entry in Tome without the file, so its reading syncs. See [Books Tome does not have](#books-tome-does-not-have). |
| **Check for updates** | Fetches the latest plugin build from your server and installs it if newer (then prompts to restart). |
| **Auto-check for updates on launch** | Opt-in toggle. When on, TomeSync checks for updates shortly after startup and prompts only when one is available. |
| **Auto-sync reading history on launch** | Opt-in toggle, off by default. When on, TomeSync pushes new KOReader reading history to Tome shortly after startup (the first run backfills your whole history; chunked and resumable). Reading time and pages only — never your read/unread status. See [Reading-History Import](#reading-history-import). |
| **Sync on suspend** | Opt-in toggle. When the device goes to sleep, catches up anything still pending (sessions, ratings, reading history if enabled) so your stats are current without waking the device. Only syncs when WiFi is already connected. |
| **Apply Tome metadata to this device** | Opt-in toggle, off by default. Keeps the metadata KOReader shows for Tome books in step with the Tome library via KOReader's custom metadata (the book files are never modified). Tome is the source of truth: metadata edited on the device is overridden. Runs after launch and when WiFi connects. See [Metadata sync](#metadata-sync-tome---koreader). |
| **Apply Tome reading status to this device** | On by default (build 54+). Marks the books on this device as finished or reading in KOReader when their status changes in Tome. Only a change in Tome is applied, so a status you set on the device by hand stays until then. See [Reading status on the device](#reading-status-on-the-device). |
| **Aggressive sync (turn WiFi on at suspend)** | Opt-in, requires Sync on suspend. Turns WiFi on at suspend to sync, then lets the device power it back down. Uses more battery. |
| **Idle time cap** | Longest gap between page turns that still counts as reading (default 10 minutes). Time beyond the cap — you fell asleep, the cover did not sleep the device — is not booked to the session. |
| **Device name** | The label Tome shows for this device in the reading log and stats. Defaults to the device model; set a name if you use several devices of the same kind. |
| **Server URL** | The Tome server this device talks to. Baked in at download time; edit it here if the server has moved (marked "(custom)" when overridden). Clear the field to restore the baked-in default. See [Moving servers & switching accounts](#moving-servers--switching-accounts). |
| **Fallback server URL** | Optional second address for the same server, tried when the server URL does not answer (build 49+). Typical use: the LAN address at home when the main URL only works from outside. The address that answered last is tried first and marked "(in use)". Clear the field to turn it off. |
| **Account** | The Tome account this device syncs as. Display-only — it is decided by the API key, so switching accounts goes through **Sign in with code**. |
| **Sign in with code** | Connects the device to a Tome account without typing any credentials: the plugin shows a short code, you enter it in the Tome web UI (Settings → Security → Quick Connect), and the device receives its own API key. |
| **Reset connection to baked-in defaults** | Forgets the server URL, API key and account set on the device and returns to what the plugin download baked in. Only enabled when something is overridden. |

### Gestures

TomeSync registers bindable gesture actions (KOReader **Settings → Taps and gestures → Gesture manager**, listed under *General* — available in both the reader and the file manager):

| Action | Does |
|---|---|
| **TomeSync: Open menu** | Pops the full context-aware TomeSync menu as a standalone popup. |
| **TomeSync: Browse series** | Jumps straight to the series browser/downloader. |
| **TomeSync: Sync highlights** | Pushes the current book's highlights and notes to Tome immediately. |
| **TomeSync: Sync reading history** | Imports KOReader's per-page reading history into Tome's Stats (time and pages only). |
| **TomeSync: Show sync code** | Shows the sync code (offline hand-off to a phone). |
| **TomeSync: Stop after this chapter** | Arms or disarms the one-time stop at the end of the current chapter (listed under *Reader*). |

---

## Bedtime and the card at a chapter end

Set a bedtime under **TomeSync > Bedtime** (off by default). From that time until 4 in the morning, turning past the last page of a chapter shows a card at the foot of the page with the time, the chapter you finished and how long this sitting has lasted. After ten pages it also estimates how long the next chapter will take you:

- **Good night** puts the reader to sleep. Switch off **Sleep the reader after Good night** to only close the card.
- **One more chapter** closes the card and asks again at the next chapter end. The card then also says how often you chose it tonight.

**Stop after this chapter** shows the card once at the end of the chapter you are in, at any time of day and without a bedtime.

The card comes only when you turn the page yourself, not after a jump from the table of contents, a search or a link. Books without a table of contents have no card.

The bedtime is the same one as in Tome: a change on either side reaches the other the next time the plugin syncs. If you changed it on both, the one set on the reader wins. What you answered is kept on the reader until it is online and then sent to Tome; the card never turns Wi-Fi on. It needs a Tome server from the same release or newer to sync; the card itself also works without one.

---

## Highlights & notes sync

Highlights and notes you make in KOReader sync to Tome — and **to your other
KOReader devices**. They also appear in a **Highlights & Notes** section on the
book's detail page (the highlighted text, your note, and the chapter). Sync happens
automatically alongside position sync — when you open a book (pulls others'
highlights), on suspend, on closing the book, and via **Sync now** — and can be
triggered manually with the **TomeSync: Sync highlights** gesture.

**How conflicts resolve.** Identity is the highlight's position, so the same
passage highlighted on two devices is one highlight. Edits to the same highlight's
note resolve last-write-wins (newest edit). Deletes propagate via tombstones — a
highlight you remove on one device is removed on the others and won't reappear.
Device→device sync needs both devices to have the **Tome-served copy** of the book
(identical file → matching positions); a sideloaded different copy won't line up.

Rendering highlights *inside the web reader* is a separate, later step — for now
the web side shows them as a list on the detail page.

---

## Metadata sync (Tome -> KOReader)

Opt-in, off by default: **Settings > Apply Tome metadata to this device**.

When it is on, the plugin keeps the metadata KOReader shows for the books on
your device in step with your Tome library: title, author, series and series
index, language, tags (as keywords), description and cover. Tome is the
source of truth - if you edit a field in Tome, the device follows on its next
sync, and a field you edit or reset on the device is put back to Tome's
value.

**What it writes.** KOReader has its own override layer for book metadata: the
`custom_metadata.lua` file and custom cover in the book's `.sdr` folder, the
same thing Book information > Edit fills in when you correct a title by hand.
The plugin writes exactly that. The book file itself is never modified, so
its identity (the hash Tome and KOReader match on), your reading position,
highlights and every other sidecar setting stay untouched. KOReader's own
"reset" on a field still restores the file's embedded value, and deleting the
sidecar file puts everything back the way the file came.

**What it does not do.** It does not rename files on the device: a book
downloaded as `Vol. 1 — Old Title.epub` keeps that filename (the file browser
shows the new title, the classic filename view does not). It does not clear
a field Tome has no value for - those fall back to whatever the file itself
carries. It does not touch the files in the Tome library on the server.

**Which books.** Only books the plugin already knows (downloaded through
TomeSync, opened and resolved, or matched by a library sweep) **and** that
Tome can verify by file hash: the server answers only for files whose hash
it recorded when it scanned or served them. A file that never passed through
Tome, or a different edition of the same book, is reported as "Not matched
by Tome" and left alone, so one book's metadata can never land on another
file. Books that are invisible to your account are treated the same way.

**When it runs.** Shortly after KOReader starts, when WiFi connects, and
after a library sweep finds new matches (automatic runs are debounced to one
per two minutes). **Apply Tome metadata now** in the TomeSync menu runs it on
demand, whether or not the automatic setting is on, and shows a summary:
updated / unchanged / not matched by Tome / failed. The book currently open
in the reader is skipped and picked up on the next run. Steady-state runs
are cheap: the plugin sends a fingerprint per book and the server answers
"unchanged" - no descriptions or covers move until something actually
changed in Tome or on the device.

Requires plugin build 42 (1.15.0) and a Tome server that ships it; on an
older server the action reports that metadata sync is not supported.

---

## Reading status on the device

From build 54 (1.20.0) the plugin writes your Tome reading status into
KOReader's own book status for the books on the device. Finish a book on one
device, or mark it read in the web UI or the app, and your other devices show
it as **Finished** in the file browser and on the Book status screen (issue
#296).

It is on by default: **Settings -> Apply Tome reading status to this device**.
It runs about 25 seconds after KOReader starts, when the device wakes, when
WiFi connects and with **Sync now**; automatic runs happen at most once every
two minutes. It does not depend on the metadata sync setting.

**What gets written.** The plugin remembers, per file, the status Tome had the
last time it looked, and only acts when Tome's status has changed since then:

| In Tome | On the device |
|---|---|
| Status did not change since the last run | Nothing. A status you set by hand in KOReader stays as it is. |
| Changed to **Read** | Marked **Finished**. |
| Changed to **Reading** | Marked **Reading**, also when the device had it as finished (you started a re-read somewhere else). |
| Changed to **Unread** (or Want to Read) | A finished book goes back to **Reading**. KOReader has no "unread" for a book that was opened before; a book never opened on the device already shows as new and is not touched. |

The first time the plugin sees a file it only fills things in: **Read** marks
the book finished, **Reading** marks a book that was never opened on this
device as reading, and nothing else is changed. A finished mark you set on the
device is never removed on that first run.

**Left alone:**

- Books you put **On hold** in KOReader. Tome has no such status. A change made
  in Tome meanwhile is applied once the book is off hold.
- The book that is open in the reader. It is updated on the next run after you
  close it.
- Files Tome cannot verify by file hash (the same check the
  [metadata sync](#metadata-sync-tome---koreader) uses): a file that never
  passed through Tome, or a different edition.

**One direction.** This only brings Tome's status to the device. The other way
works as before: reading to 99% marks a book read in Tome, the series browser's
hold menu sets a status directly, and **Sync closed books** adopts the status
of books Tome has none for. Marking a book finished by hand in KOReader below
99% does not change Tome.

The server needs to be on the same release or newer. Against an older server
the plugin asks once per launch and otherwise stays quiet.

## Books on the device

From build 50 (1.19.0) the plugin tells Tome which of its books are on the
device, so the web and the app can show an **On Kindle** pill and filter the
library by device (named after **Settings → Device name**).

- **What is sent:** the Tome ids of the books the plugin knows on this
  device whose files still exist: everything downloaded through TomeSync or
  the inbox, every book opened while connected, and every match from
  **Library sweep**. Ids only, never file names or paths. A book copied to
  the device another way shows up once it is opened or swept.
- **When:** shortly after launch, on wake, when WiFi comes up, on **Sync
  now**, and a few seconds after a download. An unchanged list is re-sent at
  most every 6 hours, so Tome knows the list is still current.
- **Deletes:** KOReader has no event for a deleted file, so each upload
  replaces the device's list on the server. A book you delete (in KOReader,
  over USB, with Calibre) drops out on the next sync.
- **Stale lists:** a device that has not synced for 3 days is shown muted,
  with when it last synced. **Settings → KOReader → Books on your devices**
  in the web UI lists your devices and can forget one you no longer use.
- **Renaming** the device moves its list to the new name.

---

## Ratings & reviews sync

KOReader has its own **Book status** screen with a 1–5 star rating and a review
(long-press a book → *Book status*, or the end-of-book screen). The plugin keeps
that in step with the rating and review on Tome's book detail page, **both ways**:

- Rate a book **on the web** and the next time you open it in KOReader (for a book
  that came from Tome), the stars and review are written into the book.
- Rate a book **in KOReader** and it flows up to Tome when you close or suspend.

Ratings are **per user** and private to you. Reading status (reading / finished)
is left untouched here; see [Reading status on the device](#reading-status-on-the-device).

**How conflicts resolve.** The plugin remembers the last value it synced for each
book, so normally only the side that actually changed is sent. If a book's rating
changed on **both** the web and the device since the last sync, **Tome wins** — it
is the single source of truth. As with highlights, this needs the **Tome-served
copy** of the book so the plugin can match it to the right library entry; a
sideloaded different copy won't sync its rating.

---

## API Keys

The plugin authenticates with an API key (`Authorization: Bearer tk_...`), not your login password. Keys are managed in Tome's settings page:

- A key is auto-created when you first download the plugin
- Pairing a device via **Sign in with code** mints a key of its own (labelled with the device name)
- You can create additional keys or revoke existing ones
- Revoking a key immediately disables any plugin using it

---

## Moving servers & switching accounts

The plugin download bakes in your server URL, API key and username, so a fresh
install needs no configuration. Since plugin build 41 all three can also be
changed on the device — no re-download or file editing needed.

**The server moved** (new LAN IP, new domain, switched to HTTPS): open
**TomeSync → Settings → Server URL** and enter the new address. This is the
only recovery path that works after the fact — self-update can't help, because
the device would be fetching updates from the old, dead address. If the new
server does not accept the old API key (a different Tome instance, or the key
was revoked), follow up with **Sign in with code**.

**Two addresses for one server** (build 49+): if the server URL does not
work on every network you use - a router without hairpin NAT, so the public
or VPN address fails at home - put the other address under **TomeSync →
Settings → Fallback server URL**. The plugin tries the address that answered
last first and switches when it gets no answer, so it costs one 5 second
attempt per network change and nothing after that. The cleaner fix, when your
network allows it, is split DNS: one hostname that your home DNS resolves to
the LAN address and public DNS to the outside one. Note that Android's
Private DNS bypasses your home DNS.

**Switching accounts** (or signing in after a server change): use
**Sign in with code**. The plugin shows a short pairing code; enter it in the
Tome web UI on any signed-in browser under **Settings → Security → Quick
Connect**. The device then receives its own API key and shows the account it
now syncs as. Codes expire after 5 minutes; nothing on the device changes
until pairing completes, so a failed attempt never breaks a working setup.

**Back to square one**: **Reset connection to baked-in defaults** forgets all
of the above and returns to what the download baked in.

---

## Updating the Plugin

Once the plugin is installed, it updates itself — open the **TomeSync** menu and tap **Settings → Check for updates** (or enable **Auto-check for updates on launch**). It downloads the latest build from your server, swaps it in atomically, and asks you to restart. Your server URL, API key, and reading history carry over automatically.

The plugin version is shown on the Settings page next to "TomeSync Plugin" (`v<semver> (build N)`); the build integer is what drives update comparisons.

### How self-update can't brick the plugin

The plugin is split into a frozen **shim** (`main.lua`, never replaced) and a replaceable **implementation** (`main_impl.lua`). On every load the shim runs a rollback state machine backed by `main_impl.lua.bak`:

- A **download that fails validation** (too small, doesn't compile, missing sentinels) is rejected before anything is swapped — files untouched.
- A **syntax-broken** update fails to load and is rolled back on the **same launch**.
- An **init-crashing** update doesn't confirm itself, so the shim rolls it back on the **next launch**.
- If even the backup is unusable, the shim loads a valid inert stub ("TomeSync failed to load — reinstall"); KOReader itself is never affected.

### Manual install (first deploy / recovery)

The **first** build carrying the shim+impl must be installed by hand once (every update after that is in-app). This is also the fallback if you ever need to force a clean reinstall.

#### Via SSH (recommended for Kindle)

```bash
# 1. Download plugin ZIP from Tome Settings page, unzip it
# 2. Deploy in one command:
ssh root@<kindle-ip> "rm -rf /mnt/us/koreader/plugins/tomesync.koplugin" && \
scp -r tomesync.koplugin root@<kindle-ip>:/mnt/us/koreader/plugins/
# 3. Restart KOReader from its menu: Settings > Device > Restart KOReader
```

No cable or USB mode needed. Requires SSH enabled on KOReader (Settings > Network > SSH server).

#### Via USB

1. Exit KOReader
2. Connect via USB cable
3. Replace `koreader/plugins/tomesync.koplugin/` with the new version
4. Eject and restart KOReader

The downloaded plugin has your server URL and API key baked in, so there is nothing to configure after extracting.

---

## Troubleshooting

**Plugin does not appear in the menu:**
- Make sure the folder structure is `koreader/plugins/tomesync.koplugin/main.lua` (not double-nested)
- Restart KOReader after installing
- Check `koreader/crash.log` for errors

**"Connection failed" on test:**
- Verify your server is running and reachable from the e-reader's network
- If you are on a VPN (e.g. Tailscale), make sure it is connected on the e-reader
- If your server address changed, fix it under **Settings → Server URL** — see [Moving servers & switching accounts](#moving-servers--switching-accounts)
- If the server is reachable at one address at home and another outside, set the second one as **Settings → Fallback server URL**

**Wrong book matched:**
- Use "Re-resolve all books" in the plugin menu, then re-open the book
- The resolve endpoint matches by title and volume number; ambiguous titles may match incorrectly

**Progress shows 0% on the web after syncing:**
- The plugin only syncs when the book is matched to a Tome book ID
- Check the plugin menu: if "Sync now" is greyed out, the book is not matched

**"Book not resolved (position not synced)" after Sync now:**
- Tome has no book for this file and could not add one. Either several library books have the same title and author (link the file by hand on the book page), or you deleted the entry Tome made for this file before.
- "This book is not in Tome" instead means **Add books Tome does not have** is off, or the server is older than plugin build 58.

**Stats page is empty:**
- Sessions are recorded when you close the lid or close a book. If you just started using the plugin, read for a while and close the lid to generate your first session.
- If you were previously using an older version of the plugin that only recorded sessions on book close, re-download the latest version. The new version records a session every time you close the lid.

**KOReader froze or became unresponsive:**
- Older versions of the plugin could freeze KOReader for up to 60 seconds per request when the server was unreachable. Re-download the latest version, which has a 5-second timeout and automatic backoff.

---

## Files

The plugin consists of three files (plus a backup created on first update):

| File | Purpose |
|---|---|
| `_meta.lua` | Plugin metadata (name, description) |
| `main.lua` | Frozen stable shim — loads the implementation and runs the anti-brick rollback state machine. No config; never replaced by self-update. |
| `main_impl.lua` | All plugin logic, HTTP client, and config (server URL, API key baked in at download time; overridable on-device since build 41). The only file self-update replaces. |
| `main_impl.lua.bak` | Last confirmed-good implementation, written automatically before each update so the shim can roll back. |
