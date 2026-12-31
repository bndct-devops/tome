<p align="center">
  <img src="docs/screenshots/hero.gif" alt="Tome — browsing the library, reading stats, and KOReader sync in action" />
</p>

# Tome

[![Build](https://github.com/bndct-devops/tome/actions/workflows/docker.yml/badge.svg)](https://github.com/bndct-devops/tome/actions/workflows/docker.yml)
[![Release](https://img.shields.io/github/v/release/bndct-devops/tome?include_prereleases&sort=semver)](https://github.com/bndct-devops/tome/releases)
[![License](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Container](https://img.shields.io/badge/ghcr.io-bndct--devops%2Ftome-blue?logo=docker)](https://github.com/bndct-devops/tome/pkgs/container/tome)

A self-hosted ebook library server that knows how you read -- not just what you own.

Most library servers stop at file management. Tome connects to your e-reader via a custom [KOReader](https://koreader.rocks) plugin, records every reading session with page-level granularity, syncs positions bidirectionally between device and browser, and turns all of it into stats that get sharper the more you read.

Built with FastAPI, React, and SQLite. Ships as a single Docker image.

> **[Documentation](https://tome.bndct.sh/docs)** · **[Why Tome?](https://tome.bndct.sh/why)** · **[Blog](https://tome.bndct.sh/blog)**

## Highlights

- **TomeSync** -- custom KOReader plugin records reading sessions, syncs positions bidirectionally (device to web, web to device), and works fully offline. This is what makes Tome different. Use a current KOReader release (v2024.07 or newer for all features). [Details](docs/koreader-plugin.md)
- **Reading stats** -- session tracking, streaks, time-of-day heatmaps, reading pace, completion estimates, genre trends, monthly comparisons, and per-book breakdowns -- all powered by real session data from your e-reader
- **Reading goals** -- books a year or a month, minutes or pages a day or a week, reading days a week, or finishing a book or series by a date. Each goal shows how far ahead or behind pace you are, on Home and in Stats. [Details](https://tome.bndct.sh/docs/stats#goals)
- **Calendar** -- every month of your reading as a calendar: the books you had open each day as chips, a card for any day with what you read, how far you got, your pace, and when you read. [Details](https://tome.bndct.sh/docs/calendar)
- **One more chapter and deep reading** -- the chapter ends you read past after your usual lights-out, counted for every night you have page turns for, and a card on the reader that asks "Good night" or "One more chapter" at the end of a chapter once your bedtime has passed. Next to it, how much of your reading was in unbroken stretches of 20 minutes or more, and a picture of any sitting: a dot for every chapter end, with its deep reading and its breaks. [Details](https://tome.bndct.sh/docs/one-more-chapter)
- **Yearbook** -- your year in books as pages to click through: hours, the books read to the end, series by series, binges, late nights and pace, for any year with reading. It is seasonal: open from 1 December to 31 January (and for two weeks after the update), from Stats, Home and the bell, and not reachable the rest of the year; share links you already made keep working all year. `TOME_YEARBOOK_ALWAYS=true` keeps it open all year. Save the pages as images, keep a series private, or share a read-only link served by your own server. [Details](https://tome.bndct.sh/docs/yearbook)
- **Hardcover sync** -- push your ratings (half-stars included), progress, and finish dates to your [Hardcover](https://hardcover.app) profile. One-way, opt-in, per-user; nothing is ever deleted on Hardcover. If you don't know Hardcover yet: it's the indie, ad-free Goodreads alternative with a public API -- well worth a look even without Tome. [Details](https://tome.bndct.sh/docs/hardcover)
- **Metadata from 3 sources** -- fetch and compare metadata from [Hardcover](https://hardcover.app), Google Books, and OpenLibrary with a side-by-side diff UI
- **Built-in reader** -- EPUBs, manga (CBZ/CBR), and PDFs render directly in the browser. Two-page spread, RTL mode, webtoon scroll, pinch-to-zoom on mobile. [Details](docs/reader.md)
- **Calibre import** -- check a Calibre library, then copy its books with their metadata and covers into Tome, or use the files in place without a copy. The Calibre folder is only read, and running it again picks up only what is new. [Details](https://tome.bndct.sh/docs/calibre)
- **Bindery** -- an inbox for incoming books. Drop files in a folder, review pre-filled metadata, accept into your library. Optional auto-import on a schedule. [Details](docs/bindery-deployment.md)
- **Scribe** -- a Claude Code Skill for conversational batch ingest, metadata refresh, series-wide audits, and series-level annotation (arc breakdowns, publication status). Uses API tokens for auth and talks to Tome over HTTP. [Details](docs/scribe.md)
- **Xteink readers (experimental)** -- readers on CrossPoint or CrossInk firmware send their reading sessions to Tome: through a plugin that sends by itself when the reader sleeps, or through CrossInk's built-in sync, which also brings pages and clippings. [Which one to use](https://tome.bndct.sh/docs/xteink)
- **OPDS feed** -- browse and download from KOReader, Panels, Chunky, or any OPDS client
- **SSO (OIDC)** -- optional single sign-on against any OpenID Connect provider (Pocket ID, Authelia, Authentik, Keycloak, …) with group-to-role mapping and account linking. Local login stays unless you turn it off (`TOME_OIDC_ONLY`), and `TOME_OIDC_AUTO_CONNECT` skips the sign-in page. [Details](docs/sso.md)
- **Themes** -- 3 built-in (light, dark, amber) plus fully custom themes via 10-value hex palette

Plus: series browsing with story arcs and publication status, bulk operations, libraries with icons, shelves (saved filters), Quick Connect (6-char code sign-in), OPDS PINs (e-ink-friendly passwords), role-based access control, per-user book visibility, user-level API tokens, audit logging, and a bulk import script. [Full feature list](docs/features.md)

## Who is Tome for?

Tome is for people who read on an e-reader with KOReader and want their library to keep track of it: every sitting, every position, every highlight. It runs as one small container with SQLite, and your books can stay on the NAS where they already are.

**Not for you if** you need audiobooks, Kobo sync (in the works), or want Tome to work on your Calibre database (Tome imports a Calibre library, as a copy or using the files in place, but does not keep its metadata in step with Calibre).

[How Tome compares](https://tome.bndct.sh/why) with Calibre-Web, Kavita, Komga, Grimmory (the BookLore continuation) and BookOrbit.

![Home](docs/screenshots/home.png)
*Home is built around the book you are reading: progress, Resume, the other books in progress, what comes next in the series, and four bare numbers.*

![Library](docs/screenshots/dashboard.png)
*Filter, sort, group by series and browse your library. Bulk select for metadata edits, library assignment, or export.*

![Quick look](docs/screenshots/quick-look.png)
*A quick look opens from any cover: description, progress, reading time, Read and Open page, without leaving where you are.*

![Series Detail](docs/screenshots/series-detail.png)
*Drill into a series to see every volume, track progress per book, and pick up where you stopped.*

![Book Detail](docs/screenshots/book-detail.png)
*Full metadata view with cover, description, reading stats per book and one-click reading.*

![Series](docs/screenshots/series.png)
*All your series at a glance with volume counts and descriptions.*

![Stats](docs/screenshots/stats.png)
*Seven Stats pages: Overview, Goals, Habits, Library, Taste, Timeline and Sessions, built from real reading sessions.*

![Calendar](docs/screenshots/calendar.png)
*A month of reading as a calendar, with a card for any day you pick.*

![Highlighting in KOReader](docs/screenshots/tomesync-koreader-highlight.png)
*Highlight and annotate on your e-reader…*

![Highlights in Tome](docs/screenshots/koreader-highlights.png)
*…and they sync to Tome via the TomeSync plugin, collected per book with the text, your note, and the chapter.*

### Mobile

Tome works as a PWA on mobile. Pin it to your home screen for a native app feel.

| | | | | |
|---|---|---|---|---|
| ![Home](docs/screenshots/mobile-home.png) | ![Stats](docs/screenshots/mobile-stats.png) | ![Sidebar](docs/screenshots/mobile-sidebar.png) | ![Series](docs/screenshots/mobile-series.png) | ![Reader](docs/screenshots/mobile-reader.png) |

### iPhone

Tome Reader is a native iPhone app for your Tome: pair with a QR code from
Settings → Quick Connect, browse the library and series, read EPUB and comics
offline, and keep progress and stats in sync. It is in **free beta until
31 December 2026** — [join it on TestFlight](https://testflight.apple.com/join/JrHyntNU).

The app is closed source and entirely optional. Tome never requires it, and
everything it does goes through the same public API any other client can use.
Feedback on the app goes to [Discussions > Tome Reader (iOS)](https://github.com/bndct-devops/tome/discussions/categories/tome-reader-ios).

| | | | | |
|---|---|---|---|---|
| ![Home](docs/screenshots/ios-home.png) | ![Library](docs/screenshots/ios-library.png) | ![Book](docs/screenshots/ios-book.png) | ![Reader](docs/screenshots/ios-reader.png) | ![Stats](docs/screenshots/ios-stats.png) |

## Quick Start

```bash
docker run -d \
  --name tome \
  --restart unless-stopped \
  -p 8080:8080 \
  -v ./data:/data \
  -v ./books:/books \
  -v ./bindery:/bindery \
  ghcr.io/bndct-devops/tome:latest
```

Open `http://localhost:8080` and follow the setup wizard to create your admin account.

Or with Docker Compose -- the canonical `docker-compose.yml` in this repo is portable; clone and `docker compose up -d`. See `docs/examples/` for setups specific to Unraid and similar.

### Try it in 60 seconds

Want to kick the tires before committing it to your homelab? This installer spins Tome up in a fresh `~/Tome` folder on a free port and prints the URL -- all it needs is Docker installed and running:

```bash
curl -fsSL https://tome.bndct.sh/install.sh | bash
```

Upload a book, click around, decide if it's for you. It uses a **fresh, empty** `~/Tome/books`, so nothing in your real library is touched. (It's a plain shell script -- read it first with `... | less` if you like.)

Didn't click? Remove every trace -- container, image, and folder:

```bash
cd ~/Tome && docker compose down             # stop + remove the container
docker rmi ghcr.io/bndct-devops/tome:latest  # drop the image
rm -rf ~/Tome                                 # delete data + the test books folder
```

Did click? **Don't run it on your laptop long-term.** Move `~/Tome` to an always-on box (NAS, mini-PC, that spare Pi) and point the `books` volume at your real library. A sleeping laptop is a poor host for KOReader sync and OPDS -- a box that's always up is where Tome belongs.

### Volumes

| Mount | Purpose |
|-------|---------|
| `/data` | SQLite database and cover cache |
| `/books` | Ebook library (read-only is fine) |
| `/bindery` | Incoming folder for new books |

### Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `PUID` / `PGID` | No | `1000` / `1000` | Host UID/GID the container runs as. Set to the owner of your mounts (Synology/QNAP/TrueNAS: your docker user; Unraid: `99`/`100`) |
| `TOME_SECRET_KEY` | No | generated on first start | JWT signing secret. Left unset, Tome creates one and keeps it in `/data/secret.key` |
| `TOME_DATA_DIR` | No | `/data` | DB and cover cache |
| `TOME_LIBRARY_DIR` | No | `/books` | Library root |
| `TOME_INCOMING_DIR` | No | `/bindery` | Bindery folder |
| `TOME_PORT` | No | `8080` | HTTP port |
| `TOME_PUBLIC_URL` | No | -- | Canonical public origin (e.g. `https://tome.example.org`). Pin this behind a reverse proxy so the KOReader plugin is baked with the correct `https://` URL |
| `TOME_HARDCOVER_TOKEN` | No | -- | [Hardcover](https://hardcover.app) API token for metadata |
| `TOME_AUTO_IMPORT` | No | `false` | Auto-import files from the bindery on a schedule |
| `TOME_AUTO_IMPORT_INTERVAL` | No | `300` | Seconds between auto-import scans |
| `TOME_YEARBOOK_ALWAYS` | No | `false` | Keep the Yearbook open all year instead of 1 December to 31 January. The Home card and bell notice still come only in their season |
| `TOME_CALIBRE_DIR` | No | `/calibre` | Folder the admin Calibre import suggests. Only ever read; mount it read-only |
| `TOME_SCAN_WORKERS` | No | `1` | Parallel scan workers (>1 = multi-process; ~60–80 MB each) |
| `TOME_LOG_LEVEL` | No | `INFO` | Level of Tome's own log lines: `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `TOME_KOSYNC_POSITION_BRIDGE` | No | `false` | Experimental: let TomeSync plugin devices pick up progress pushed by third-party KOSync clients for library books (read-only bridge). Books Tome only knows from a reader, without a file, always do |
| `TOME_MAX_UPLOAD_MB` | No | `4096` | Largest upload the server accepts, in MB; a bigger book upload is refused with 413 before it is written to disk. `0` = no limit. Backup restores are not limited |
| `TOME_WEBHOOK_ALLOWED_HOSTS` | No | -- | Comma-separated host names or IPs (e.g. `ntfy.lan,192.168.1.20`) that members' notification channels may reach. Admins' channels may point anywhere; everyone else's must resolve to public internet addresses unless the host is listed here |
| `TOME_CONTENT_SECURITY_POLICY` | No | `on` | Send a Content-Security-Policy with the web interface, which stops script inside a book from running in the reader. `off` drops the header (only if a proxy or setup of yours breaks with it) |

Secrets can also be read from a file (Docker/Kubernetes secrets): `TOME_SECRET_KEY`, `TOME_HARDCOVER_TOKEN`, `TOME_GOOGLE_BOOKS_KEY`, `TOME_SMTP_USER`, `TOME_SMTP_PASSWORD` and `TOME_OIDC_CLIENT_SECRET` each accept a `_FILE` variant, e.g. `TOME_SECRET_KEY_FILE=/run/secrets/tome_secret_key`. Set one or the other, not both.

### Supported Formats

| Format | Reader | Notes |
|--------|--------|-------|
| EPUB | Text reader | CFI position tracking |
| CBZ | Comic reader | Streaming page delivery |
| CBR | Comic reader | Auto-repacked to ZIP |
| PDF | Browser viewer | Served directly |

## Development

Requirements: Python 3.12+, Node.js 22.19+

```bash
./dev.sh   # starts backend :8080 + frontend :5173
```

| Layer | Technology |
|-------|------------|
| Backend | Python 3.12+ / FastAPI |
| Database | SQLite (WAL) / SQLAlchemy 2.0 |
| Frontend | React 19 / Vite / TypeScript |
| Styling | Tailwind CSS 4 |
| Auth | JWT (python-jose) |

See [CONTRIBUTING.md](CONTRIBUTING.md) for project conventions and PR guidelines.

## Translating

The web UI is translatable. English is the source and lives in the code;
every other language is a community-maintained catalog under
`frontend/src/locales/<code>/messages.po`, editable with any text editor or
[Poedit](https://poedit.net/). Anything not yet translated falls back to
English, so partial catalogs are fine to ship. To improve a language, fill in
the empty `msgstr` entries and open a pull request; to add one, see
[docs/translating.md](docs/translating.md) for the two-line setup. The
KOReader plugin and this website stay English for now.

## Documentation

- [Reader](docs/reader.md) -- EPUB, comic/manga reader, keyboard shortcuts, ComicInfo.xml
- [KOReader Plugin](docs/koreader-plugin.md) -- TomeSync setup, sync behavior, offline support
- [Xteink readers](https://tome.bndct.sh/docs/xteink) -- CrossPoint plugin and CrossInk sync: which one to use, setup, what arrives
- [Bindery](docs/bindery-deployment.md) -- setting up the incoming book inbox
- [Scribe](docs/scribe.md) -- Claude Code Skill for batch ingest, metadata refresh, and series audits
- [Import Script](docs/import.md) -- bulk importing an existing collection from filenames
- [Features](docs/features.md) -- Quick Connect, OPDS PINs, permissions, themes, API tokens, and more
- [Translating](docs/translating.md) -- improving or adding a UI language

## Telemetry

Off by default. Admins are asked once whether Tome may send one small anonymous report a month, and the question shows the exact report before you can say yes. Never a title, a name or a hostname. `TOME_TELEMETRY=false` hides the question entirely. What is in the report, how consent works and where it goes: [tome.bndct.sh/docs/telemetry](https://tome.bndct.sh/docs/telemetry). The numbers it produces are public at [tome.bndct.sh/stats](https://tome.bndct.sh/stats).

Separately from telemetry, Tome checks upgrades.bndct.dev once a day for a newer version. Only the version number is sent. `TOME_UPDATE_CHECK=false` turns it off.

## Questions and feedback

Bugs and concrete feature requests go to [Issues](https://github.com/bndct-devops/tome/issues).
Setup questions, rough ideas and anything else go to [Discussions](https://github.com/bndct-devops/tome/discussions).

## Supporters

Tome is free and stays free. If it is useful to you, you can say thanks on
[GitHub Sponsors](https://github.com/sponsors/bndct-devops). Nothing in Tome
is locked behind a sponsorship.

Thank you to everyone who supports Tome:

<!-- supporters:start -->
<!-- supporters:end -->

## Acknowledgements

- [KOReader](https://koreader.rocks) -- the open source e-reader app that Tome's sync plugin and OPDS integration are built for
- [Hardcover](https://hardcover.app) -- the community-run, ad-free book-tracking platform. Its open GraphQL API powers Tome's metadata fetch, series catalogue, release detection, and profile sync -- go give them your shelf
- [foliate-js](https://github.com/johnfactotum/foliate-js) -- the EPUB rendering engine powering Tome's built-in reader
- Substantial portions of Tome were developed in collaboration with [Claude Code](https://claude.ai/code)

## License

AGPL-3.0 — see [LICENSE](LICENSE)
