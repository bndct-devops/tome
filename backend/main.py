import asyncio
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from backend import __version__

from backend.core.database import engine, Base, init_fts, backfill_fts
from backend.core.config import settings
from backend.core.logging_setup import configure_logging

configure_logging(settings.log_level)
from backend.services.safe_fetch import fetch_safe_image, UnsafeURLError

logger = logging.getLogger(__name__)

from backend.api import health, auth, books, libraries, book_types
from backend.api import devices as devices_api
from backend.api import telemetry as telemetry_api
from backend.api import users  # noqa: F401
from backend.api import downloads
from backend.api import opds
from backend.api import opds_pins
from backend.api import kosync
from backend.api import kosync_stats
from backend.api import crosspoint
from backend.api import tome_sync
from backend.api import stats
from backend.api import reading_depth as reading_depth_api
from backend.api import chapter_stops as chapter_stops_api
from backend.api import reading_calendar as reading_calendar_api
from backend.api import yearbook as yearbook_api
from backend.api import meta as meta_api
from backend.api import admin_covers
from backend.api import reading_import
from backend.api import admin_backup
from backend.api import share as share_api
from backend.services import outbound_notifications  # noqa: F401  (registers ORM fanout listeners)
from backend.api import quick_connect
from backend.api import admin_duplicates
from backend.api import calibre as calibre_api
from backend.api import word_count as word_count_api
from backend.api import home
from backend.api import bindery
from backend.api import api_tokens
from backend.api import series as series_api
from backend.api import send_to_device
from backend.api import wishlist as wishlist_api
from backend.api import notifications as notifications_api
from backend.api import oidc as oidc_api
from backend.api import goals as goals_api
from backend.api import annotations as annotations_api
from backend.api import sync_code as sync_code_api
from backend.api import device_books as device_books_api
from backend.api import hardcover as hardcover_api
from backend.models.kosync import (  # noqa: F401
    KOSyncUser, KOSyncProgress, OPDSPendingLink, ReadingHistory,
    KOSyncDeviceStats, KOSyncDailyStats, KOSyncSessionReceipt, KOSyncDocumentMeta,
    KOSyncClipping, KOSyncBookStats,
)
from backend.models.opds_pin import OpdsPin  # noqa: F401
from backend.models.tome_sync import ApiKey, ReadingSession, TomeSyncPosition  # noqa: F401
from backend.models.user_book_status import UserBookStatus  # noqa: F401
from backend.models.audit_log import AuditLog  # noqa: F401
from backend.models.quick_connect import QuickConnectCode  # noqa: F401
from backend.models.duplicate_dismissal import DuplicateDismissal  # noqa: F401
from backend.models.api_token import ApiToken  # noqa: F401
from backend.models.series_meta import Arc, SeriesMeta  # noqa: F401
from backend.models.user_device import UserDevice  # noqa: F401
from backend.models.wish import Wish  # noqa: F401
from backend.models.notification import Notification  # noqa: F401
from backend.models.reading_goal import ReadingGoal, ReadingGoalTarget  # noqa: F401
from backend.models.book import BookChapter  # noqa: F401
from backend.models.calibre_import import CalibreImport  # noqa: F401


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)

    # A staged restore was applied before the engine existed (see
    # instance_backup.apply_staged_restore_if_present) — it left a marker
    # because it could not write the audit entry itself. Log it now, into the
    # RESTORED database, so the restore shows up in the audit trail.
    _restore_marker = settings.data_dir / "restore_applied.json"
    if _restore_marker.is_file():
        try:
            import json as _json
            from backend.core.database import SessionLocal as _SL
            from backend.services.audit import audit as _audit
            _info = _json.loads(_restore_marker.read_text())
            _sdb = _SL()
            try:
                _audit(_sdb, "backup.restore_applied", username="system", details=_info)
            finally:
                _sdb.close()
        except Exception:  # noqa: BLE001 — marker cleanup must never block startup
            pass
        _restore_marker.unlink(missing_ok=True)
    # Add columns that create_all can't add to existing tables
    from sqlalchemy import text, inspect
    upgrade_share_links(engine)
    with engine.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(books)")).fetchall()}
        if "content_type" not in cols:
            conn.execute(text("ALTER TABLE books ADD COLUMN content_type VARCHAR(16) DEFAULT 'volume' NOT NULL"))
            conn.commit()
        # Add is_reviewed — default 1 so ALL existing books are considered already reviewed
        if "is_reviewed" not in cols:
            conn.execute(text("ALTER TABLE books ADD COLUMN is_reviewed BOOLEAN NOT NULL DEFAULT 1"))
            conn.commit()
        # Add word_count — NULL for existing books until backfilled (Admin → Word Counts)
        if "word_count" not in cols:
            conn.execute(text("ALTER TABLE books ADD COLUMN word_count INTEGER"))
            conn.commit()
        # Intrinsic PDF/CBZ page count (EPUB stays NULL by design) — filled at
        # ingest, backfilled by the same admin job as word counts.
        if "page_count" not in cols:
            conn.execute(text("ALTER TABLE books ADD COLUMN page_count INTEGER"))
            conn.commit()
        # Chapter-extraction attempt marker (see Book.chapters_extracted_at).
        # Distinguishes "never tried" from "tried, no usable TOC" so TOC-less
        # EPUBs stop re-queuing in the backfill. Books that already have
        # chapter rows are marked done, so upgraded installs don't re-extract
        # their whole library once.
        if "chapters_extracted_at" not in cols:
            conn.execute(text("ALTER TABLE books ADD COLUMN chapters_extracted_at DATETIME"))
            conn.execute(text(
                "UPDATE books SET chapters_extracted_at = CURRENT_TIMESTAMP "
                "WHERE id IN (SELECT DISTINCT book_id FROM book_chapters)"
            ))
            conn.commit()
        # Per-type library folder (#270). Empty keeps the original layout, so
        # an upgrade changes nothing on disk.
        bt_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(book_types)")).fetchall()}
        if bt_cols and "folder" not in bt_cols:
            conn.execute(text("ALTER TABLE book_types ADD COLUMN folder VARCHAR(64) NOT NULL DEFAULT ''"))
            conn.commit()
        # Per-type layout (#276). series_first and no template is the original
        # layout, so an upgrade changes nothing on disk.
        if bt_cols and "layout_preset" not in bt_cols:
            conn.execute(text("ALTER TABLE book_types ADD COLUMN layout_preset VARCHAR(32) NOT NULL DEFAULT 'series_first'"))
            conn.commit()
        if bt_cols and "layout_template" not in bt_cols:
            conn.execute(text("ALTER TABLE book_types ADD COLUMN layout_template VARCHAR(255) NOT NULL DEFAULT ''"))
            conn.commit()
        # Web browsers became device logins too; every existing row is an app.
        cd_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(client_devices)")).fetchall()}
        if cd_cols and "kind" not in cd_cols:
            conn.execute(text("ALTER TABLE client_devices ADD COLUMN kind VARCHAR(16) NOT NULL DEFAULT 'app'"))
            conn.commit()
        user_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(users)")).fetchall()}
        if "role" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN role VARCHAR(16) NOT NULL DEFAULT 'guest'"))
            conn.execute(text("UPDATE users SET role = 'admin' WHERE is_admin = 1"))
            conn.execute(text(
                "UPDATE users SET role = 'member' "
                "WHERE is_admin = 0 AND id IN ("
                "  SELECT user_id FROM user_permissions WHERE can_upload = 1"
                ")"
            ))
            conn.commit()
        # OIDC/SSO provenance columns. auth_source defaults 'local' so every
        # pre-existing account stays a password login; oidc_sub/oidc_issuer are
        # NULL until an account is linked or provisioned via SSO.
        if "auth_source" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN auth_source VARCHAR(16) NOT NULL DEFAULT 'local'"))
            conn.commit()
        if "oidc_sub" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN oidc_sub VARCHAR(255)"))
            conn.commit()
        if "oidc_issuer" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN oidc_issuer VARCHAR(255)"))
            conn.commit()
        # Content restrictions (issue #190). Both nullable, so every existing
        # account stays unrestricted and unlimited. download_events itself is
        # created by create_all.
        if "excluded_tags" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN excluded_tags TEXT"))
            conn.commit()
        if "download_limit" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN download_limit INTEGER"))
            conn.commit()
        # A KOSync document link remembers when it was only a guess.
        dm_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(kosync_document_map)")).fetchall()}
        if dm_cols and "guessed" not in dm_cols:
            conn.execute(text("ALTER TABLE kosync_document_map ADD COLUMN guessed BOOLEAN"))
        # First day of the reader's week for calendar-week goals (Monday as the
        # weekly streak counts; "sunday" is the per-user option).
        if "week_start" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN week_start VARCHAR(8) NOT NULL DEFAULT 'monday'"))
            conn.commit()
        # Migrate api_keys.key (plaintext) → key_hash (sha256) + key_prefix (display)
        # so a DB leak doesn't compromise any KOReader plugin install. One-way: existing
        # installed plugins keep working because they send the plaintext, we hash on lookup.
        #
        # Idempotent: handles partial-prior-attempt states (e.g. container restart mid
        # migration) by re-backfilling any rows that are missing key_hash.
        import hashlib as _hashlib
        ak_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(api_keys)")).fetchall()}
        if "key_hash" not in ak_cols:
            conn.execute(text("ALTER TABLE api_keys ADD COLUMN key_hash VARCHAR(64)"))
            ak_cols.add("key_hash")
        if "key_prefix" not in ak_cols:
            conn.execute(text("ALTER TABLE api_keys ADD COLUMN key_prefix VARCHAR(16)"))
            ak_cols.add("key_prefix")
        # If the old plaintext column still exists, backfill any rows missing key_hash.
        if "key" in ak_cols:
            rows = conn.execute(
                text("SELECT id, key FROM api_keys WHERE key_hash IS NULL OR key_hash = ''")
            ).fetchall()
            for row in rows:
                key_id, plaintext = row[0], row[1]
                if not plaintext:
                    continue
                conn.execute(
                    text("UPDATE api_keys SET key_hash = :h, key_prefix = :p WHERE id = :i"),
                    {
                        "h": _hashlib.sha256(plaintext.encode()).hexdigest(),
                        "p": plaintext[:11],
                        "i": key_id,
                    },
                )
            # Drop the old plaintext column. The legacy model had index=True on
            # `key`, leaving behind ix_api_keys_key that blocks DROP COLUMN unless
            # we kill it first. Same for the UNIQUE constraint's implicit index.
            conn.execute(text("DROP INDEX IF EXISTS ix_api_keys_key"))
            conn.execute(text("DROP INDEX IF EXISTS sqlite_autoindex_api_keys_1"))
            conn.execute(text("ALTER TABLE api_keys DROP COLUMN key"))
        # Safety: any rows still missing key_hash after this point are leftovers from a
        # failed migration attempt (e.g. when the original `key` column was already dropped
        # but the backfill didn't run). They can never authenticate — drop them so users
        # can regenerate fresh keys via Settings → Download Plugin.
        conn.execute(text("DELETE FROM api_keys WHERE key_hash IS NULL OR key_hash = ''"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_api_keys_key_hash ON api_keys (key_hash)"))
        conn.commit()
        # OPDS PIN previews used to keep 3 characters of the PIN in clear;
        # keep 1. The PINs themselves are untouched and keep working.
        _shorten_opds_pin_previews(conn)
        # Add scope column to api_tokens
        at_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(api_tokens)")).fetchall()}
        if "scope" not in at_cols:
            conn.execute(text("ALTER TABLE api_tokens ADD COLUMN scope VARCHAR(16) NOT NULL DEFAULT 'full'"))
            conn.commit()
        # Quick Connect poll capability. Pre-existing rows keep NULL — they can
        # never be polled again, which is fine: codes live for five minutes.
        qc_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(quick_connect_codes)")).fetchall()}
        if qc_cols and "poll_token" not in qc_cols:
            conn.execute(text("ALTER TABLE quick_connect_codes ADD COLUMN poll_token VARCHAR(64)"))
            conn.commit()
        # Enforce one reading-position row per (user, book). Concurrent device
        # and web first-writes could previously both INSERT, leaving duplicate
        # rows that made position reads flap and double-counted stats joins.
        # Dedupe (keep the freshest) before adding the constraint so it can't
        # fail on legacy data.
        tsp_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(tome_sync_positions)")).fetchall()}
        if tsp_cols:
            conn.execute(text("""
                DELETE FROM tome_sync_positions
                WHERE id NOT IN (
                    SELECT keep_id FROM (
                        SELECT id AS keep_id, ROW_NUMBER() OVER (
                            PARTITION BY user_id, book_id
                            ORDER BY updated_at DESC, id DESC
                        ) AS rn
                        FROM tome_sync_positions
                    ) WHERE rn = 1
                )
            """))
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_tspos_user_book "
                "ON tome_sync_positions (user_id, book_id)"
            ))
            conn.commit()
        # Per-user ratings/reviews on user_book_status (nullable — existing rows stay unrated).
        ubs_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(user_book_status)")).fetchall()}
        if ubs_cols and "rating" not in ubs_cols:
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN rating INTEGER"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN review TEXT"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN rated_at DATETIME"))
            conn.commit()
        # Explicit finish date — updated_at also moves on rating/review/CFI writes,
        # so it can't be shown as "Finished". Backfill from updated_at (the best
        # available guess) for rows already marked read.
        if ubs_cols and "finished_at" not in ubs_cols:
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN finished_at DATETIME"))
            conn.execute(text(
                "UPDATE user_book_status SET finished_at = updated_at WHERE status = 'read'"
            ))
            conn.commit()
        # reading_goals from the parked feat/reading-goals WIP (never shipped) lacks
        # book_type_id and carries a stale (user_id, kind) unique constraint that
        # SQLite can't alter away — recreate the table on the current schema.
        rg_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(reading_goals)")).fetchall()}
        if rg_cols and "book_type_id" not in rg_cols:
            conn.execute(text("DROP TABLE reading_goals"))
            conn.commit()
        # Composite index for the re-reads group-by over (user, book, page) —
        # create_all only builds indexes for brand-new tables.
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_ko_page_stats_user_book_page "
            "ON ko_page_stats (user_id, book_id, page)"
        ))
        # Range seek for the per-sitting overlap probe in reconciled_reading.
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_ko_page_stats_user_book_start "
            "ON ko_page_stats (user_id, book_id, start_time)"
        ))
        conn.commit()
        # Indexes for the library's hot paths (book list eager loads, series
        # pages, reading-status filters, home and stats session ranges).
        # create_all only indexes brand-new tables; a column some migration
        # already indexed (leading column) is skipped, so nothing is doubled.
        for ix_table, ix_name, ix_cols in (
            ("book_files", "ix_book_files_book_id", "book_id"),
            ("book_tags", "ix_book_tags_book_id", "book_id"),
            ("books", "ix_books_series_index", "series, series_index"),
            ("books", "ix_books_author", "author"),
            ("books", "ix_books_added_at", "added_at"),
            ("user_book_status", "ix_user_book_status_user_status", "user_id, status, updated_at"),
            ("reading_sessions", "ix_reading_sessions_user_started", "user_id, started_at"),
            ("book_library", "ix_book_library_library_id", "library_id"),
        ):
            existing = conn.execute(text(f"PRAGMA index_list({ix_table})")).fetchall()
            if not existing and not conn.execute(text(f"PRAGMA table_info({ix_table})")).fetchall():
                continue  # table not there (yet)
            lead = ix_cols.split(",")[0].strip()
            leading = {
                conn.execute(text(f"PRAGMA index_info({row[1]})")).fetchone()[2]
                for row in existing
                if conn.execute(text(f"PRAGMA index_info({row[1]})")).fetchone()
            }
            if lead in leading and "," not in ix_cols:
                continue
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {ix_name} ON {ix_table} ({ix_cols})"))
        conn.commit()
        # Web-created annotations carry an EPUB CFI so the web reader can
        # re-paint them without a text search (annotations table pre-exists).
        an_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(annotations)")).fetchall()}
        if an_cols and "cfi" not in an_cols:
            conn.execute(text("ALTER TABLE annotations ADD COLUMN cfi TEXT"))
            conn.commit()
        # Clock-offset guard: marks LWW stamps minted by the server's clock (web
        # create/edit/delete) so plugin syncs can shift them into the device frame.
        # Pre-existing rows default 0 (device-minted) — the safe assumption.
        if an_cols and "server_minted" not in an_cols:
            conn.execute(text("ALTER TABLE annotations ADD COLUMN server_minted BOOLEAN NOT NULL DEFAULT 0"))
            conn.commit()
        at_tomb_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(annotation_tombstones)")).fetchall()}
        if at_tomb_cols and "server_minted" not in at_tomb_cols:
            conn.execute(text("ALTER TABLE annotation_tombstones ADD COLUMN server_minted BOOLEAN NOT NULL DEFAULT 0"))
            conn.commit()
        # Release detection stores the tracker's latest volume title + date on
        # follows (wishes table pre-exists on upgraded installs).
        wi_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(wishes)")).fetchall()}
        if wi_cols and "latest_known_title" not in wi_cols:
            conn.execute(text("ALTER TABLE wishes ADD COLUMN latest_known_title VARCHAR(512)"))
            conn.execute(text("ALTER TABLE wishes ADD COLUMN latest_release_date VARCHAR(10)"))
            conn.commit()
        # Hardcover sync — per-user credentials (users), book-level match
        # identity (books), and per-user-per-book push state (user_book_status).
        # All nullable, so existing rows are untouched. Note ratings themselves
        # need no migration: the rating columns keep their INTEGER declaration
        # and SQLite's NUMERIC affinity stores new half-star values as REAL.
        if "hardcover_token" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN hardcover_token TEXT"))
            conn.execute(text("ALTER TABLE users ADD COLUMN hardcover_user_id INTEGER"))
            conn.execute(text("ALTER TABLE users ADD COLUMN hardcover_username VARCHAR(255)"))
            conn.execute(text("ALTER TABLE users ADD COLUMN hardcover_token_status VARCHAR(16)"))
            conn.execute(text("ALTER TABLE users ADD COLUMN hardcover_linked_at DATETIME"))
            conn.execute(text("ALTER TABLE users ADD COLUMN hardcover_sync_enabled BOOLEAN NOT NULL DEFAULT 0"))
            conn.commit()
        if "hardcover_book_id" not in cols:
            conn.execute(text("ALTER TABLE books ADD COLUMN hardcover_book_id INTEGER"))
            conn.execute(text("ALTER TABLE books ADD COLUMN hardcover_edition_id INTEGER"))
            conn.execute(text("ALTER TABLE books ADD COLUMN hardcover_pages INTEGER"))
            conn.execute(text("ALTER TABLE books ADD COLUMN hardcover_match_method VARCHAR(16)"))
            conn.execute(text("ALTER TABLE books ADD COLUMN hardcover_matched_at DATETIME"))
            conn.commit()
        if "hardcover_slug" not in cols:
            conn.execute(text("ALTER TABLE books ADD COLUMN hardcover_slug VARCHAR(255)"))
            conn.commit()
        ubs_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(user_book_status)")).fetchall()}
        if ubs_cols and "hardcover_user_book_id" not in ubs_cols:
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_user_book_id INTEGER"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_read_id INTEGER"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_synced_rating FLOAT"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_synced_pct FLOAT"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_synced_status VARCHAR(16)"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_synced_at DATETIME"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_error VARCHAR(255)"))
            conn.execute(text("ALTER TABLE user_book_status ADD COLUMN hardcover_fail_count INTEGER NOT NULL DEFAULT 0"))
            conn.commit()
        # Ownership of the Hardcover entry (#227). Existing rows default to 0 =
        # "not ours": their origin cannot be recovered, and treating an unknown
        # entry as the user's own is the safe direction — Tome never deletes it.
        if ubs_cols and "hardcover_created" not in ubs_cols:
            conn.execute(text(
                "ALTER TABLE user_book_status ADD COLUMN hardcover_created BOOLEAN NOT NULL DEFAULT 0"))
            conn.commit()
        migrate_reader_page_attribution(conn)
        migrate_book_cover_color(conn)
        migrate_reading_history_index(conn)
        migrate_api_key_kind(conn)
        migrate_book_file_external(conn)
        # Hardcover Want-to-Read pull resolves shelf entries by matched book id
        # every cycle — create_all only builds indexes for brand-new tables, and
        # this must run after the hardcover_book_id column-add above.
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_books_hardcover_book_id "
            "ON books (hardcover_book_id)"
        ))
        conn.commit()
    ReadingGoal.__table__.create(bind=engine, checkfirst=True)
    upgrade_reading_goals(engine)
    init_fts(engine)
    backfill_fts(engine)
    settings.ensure_dirs()
    settings.resolve_secret_key()
    # Seed default book types (no-op if already seeded)
    from backend.core.database import SessionLocal
    from backend.services.book_types import seed_book_types
    with SessionLocal() as db:
        seed_book_types(db)
    try:
        from backend.services.oidc import sso_only_lockout_warning
        with SessionLocal() as db:
            _lockout = sso_only_lockout_warning(db)
        if _lockout:
            logger.warning(_lockout)
    except Exception:
        logger.exception("SSO lockout check failed (continuing startup)")

    # Repair collateral from the first 2.2.0 build's Hardcover shelf mirror
    # (wrongly-dismissed follows/wishes; see repair_shelf_sync_collateral).
    # Idempotent, no-op on clean installs.
    from backend.services.hardcover_sync import repair_shelf_sync_collateral
    try:
        with SessionLocal() as db:
            repair_shelf_sync_collateral(db)
    except Exception:
        logger.exception("Hardcover shelf-sync repair failed (continuing startup)")

    # Start background auto-import task if enabled
    auto_import_task: asyncio.Task | None = None
    if settings.auto_import:
        logger.info(
            "Auto-import enabled — scanning bindery every %d seconds",
            settings.auto_import_interval,
        )
        auto_import_task = asyncio.create_task(_auto_import_loop())
    else:
        logger.info("Auto-import disabled (set TOME_AUTO_IMPORT=true to enable)")

    # Opt-in telemetry: a daily check that sends the monthly report when it is
    # due and consent is current. Does nothing at all otherwise.
    telemetry_task = asyncio.create_task(_telemetry_loop())

    # One-shot backfill of KOReader partial-MD5s for pre-existing library
    # files (new files are hashed at ingest/serve time). No-op once done.
    import threading
    from backend.services.ko_hash import backfill_missing_raw_hashes
    threading.Thread(target=backfill_missing_raw_hashes, daemon=True,
                     name="ko-hash-backfill").start()

    # One-shot repair of KOReader-history matches the pre-volume-guard fuzzy
    # matcher attributed to the wrong sibling volume (issue #152). Idempotent:
    # corrected rows no longer qualify, so later startups are no-ops.
    from backend.services.ko_stats_import import repair_fuzzy_matches_startup
    threading.Thread(target=repair_fuzzy_matches_startup, daemon=True,
                     name="ko-stats-repair").start()

    # Placeholder colours for covers that predate cover_color. Only rows with
    # a cover and no colour, so later startups are no-ops.
    from backend.services.cover_color import backfill_cover_colors
    threading.Thread(target=backfill_cover_colors, daemon=True,
                     name="cover-color-backfill").start()

    release_task: asyncio.Task | None = None
    if settings.release_detection:
        logger.info("Release detection enabled — checking follows every %d seconds",
                    settings.release_check_interval)
        release_task = asyncio.create_task(_release_check_loop())

    # Hardcover sync worker (inert until a user links a personal token).
    hardcover_task: asyncio.Task | None = None
    if settings.hardcover_sync_enabled:
        from backend.services.hardcover_sync import hardcover_sync_loop
        hardcover_task = asyncio.create_task(hardcover_sync_loop())

    # Update check: once a day, ask update_check_url for the latest release
    # (sends only the version number). /meta/update-check reads the result.
    update_check_task: asyncio.Task | None = None
    if settings.update_check:
        from backend.services.update_check import update_check_loop
        update_check_task = asyncio.create_task(update_check_loop())

    yield

    # Shutdown: cancel the background tasks cleanly
    for task in (auto_import_task, release_task, hardcover_task, telemetry_task,
                 update_check_task):
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


def upgrade_share_links(engine) -> None:
    """Bring an existing share_links table up to the current shape.
    Idempotent; no-op when the table does not exist yet (create_all made it
    whole).

    1. share_links grew series/book targets while unreleased. The original
       shape had saved_filter_id NOT NULL, which SQLite cannot relax via
       ALTER: rebuild the table (feature unreleased then: only dev DBs can
       have that shape, and links are cheap to re-mint). A released table
       (series_name and expires_at present, saved_filter_id nullable) never
       takes this branch, so no released link is ever dropped here.
    2. The Yearbook target (year, payload_json, snapshot_at, and the link
       preview picture preview_jpeg / preview_version) came after release:
       plain nullable column adds, so every existing shelf, series and book
       link keeps its row, token and expiry. Plus the unique index that
       holds one Yearbook link per (owner, year)."""
    from sqlalchemy import text
    from backend.models.library import ShareLink

    with engine.connect() as conn:
        info = conn.execute(text("PRAGMA table_info(share_links)")).fetchall()
        if not info:
            return
        notnull = {r[1]: bool(r[3]) for r in info}
        if notnull.get("saved_filter_id") or "series_name" not in notnull or "expires_at" not in notnull:
            conn.execute(text("DROP TABLE share_links"))
            conn.commit()
            ShareLink.__table__.create(bind=conn)
            conn.commit()
            return
        for name, ddl in (
            ("year", "INTEGER"),
            ("payload_json", "TEXT"),
            ("snapshot_at", "DATETIME"),
            ("preview_jpeg", "BLOB"),
            ("preview_version", "VARCHAR(16)"),
        ):
            if name not in notnull:
                conn.execute(text(f"ALTER TABLE share_links ADD COLUMN {name} {ddl}"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_share_links_owner_year "
            "ON share_links (owner_id, year)"
        ))
        conn.commit()
    drop_expired_share_previews(engine)


def drop_expired_share_previews(engine) -> None:
    """An expired Yearbook link never shows its preview picture again (its
    expiry never moves), so the bytes go. Runs on startup; the share routes
    also drop one when they meet it expired (backend/api/share.py)."""
    from datetime import datetime
    from sqlalchemy import text

    # Stored the way SQLAlchemy writes DateTime on SQLite, so the strings compare.
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S.%f")
    with engine.connect() as conn:
        conn.execute(text(
            "UPDATE share_links SET preview_jpeg = NULL, preview_version = NULL "
            "WHERE preview_version IS NOT NULL AND expires_at IS NOT NULL AND expires_at < :now"
        ), {"now": now})
        conn.commit()


def upgrade_reading_goals(engine) -> None:
    """Bring an existing reading_goals table up to the redesigned goals (2026-11):
    start date, finish-by target and due date, completed and soft-delete stamps,
    and the target history table. Idempotent: every step checks first, and a
    goal only gets its first history row when it has none.

    Existing goals start on the UTC date they were created (the reader's zone
    is not known here; at most the day around midnight differs) and get one
    history row with their current target from that day — so a target changed
    before this upgrade applies to every past period, which is all the old
    table could say."""
    from sqlalchemy import text
    from backend.models.reading_goal import ReadingGoalTarget

    ReadingGoalTarget.__table__.create(bind=engine, checkfirst=True)
    with engine.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(reading_goals)")).fetchall()}
        if not cols:
            return
        for name, ddl in (
            ("start_date", "DATE"),
            ("target_series", "VARCHAR(512)"),
            ("target_book_id", "INTEGER REFERENCES books(id) ON DELETE SET NULL"),
            ("due_date", "DATE"),
            ("completed_at", "DATETIME"),
            ("deleted_at", "DATETIME"),
            ("quiet_before", "DATETIME"),
        ):
            if name not in cols:
                conn.execute(text(f"ALTER TABLE reading_goals ADD COLUMN {name} {ddl}"))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_reading_goals_deleted_at ON reading_goals (deleted_at)"
        ))
        conn.execute(text(
            "UPDATE reading_goals SET start_date = date(created_at) WHERE start_date IS NULL"
        ))
        conn.execute(text(
            "INSERT INTO reading_goal_targets (goal_id, target, changed_on, created_at) "
            "SELECT g.id, g.target, g.start_date, g.created_at FROM reading_goals g "
            "WHERE NOT EXISTS (SELECT 1 FROM reading_goal_targets t WHERE t.goal_id = g.id)"
        ))
        conn.commit()


def _shorten_opds_pin_previews(conn) -> None:
    """Cut stored OPDS PIN previews ("abc...") down to one character ("a...").
    Idempotent; no-op when the table does not exist yet."""
    from sqlalchemy import text
    if not conn.execute(text("PRAGMA table_info(opds_pins)")).fetchall():
        return
    conn.execute(text(
        "UPDATE opds_pins SET pin_preview = substr(pin_preview, 1, 1) || '...' "
        "WHERE length(pin_preview) > 4"
    ))
    conn.commit()


async def _auto_import_loop() -> None:
    """Background task: periodically import files from the bindery into the library."""
    while True:
        try:
            await asyncio.sleep(settings.auto_import_interval)
            await _run_auto_import()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unhandled error in auto-import loop")


async def _telemetry_loop() -> None:
    """Background task: once a day, send the telemetry report if it is due."""
    from backend.core.database import SessionLocal
    from backend.services.telemetry import send_if_due

    def _tick() -> str:
        with SessionLocal() as db:
            return send_if_due(db)

    await asyncio.sleep(120)  # let startup settle
    while True:
        try:
            result = await asyncio.to_thread(_tick)
            if result == "sent":
                logger.info("Telemetry report sent")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unhandled error in telemetry loop")
        await asyncio.sleep(24 * 3600)


async def _release_check_loop() -> None:
    """Background task: poll Hardcover for new volumes of followed series.

    The per-follow due check lives in check_follows (last_checked_at vs the
    configured interval); this loop just wakes hourly to see if anything is due,
    so a long interval doesn't need a long sleep to survive restarts.
    """
    from backend.core.database import SessionLocal
    from backend.services.release_detection import check_follows
    while True:
        try:
            await asyncio.sleep(min(3600, settings.release_check_interval))
            with SessionLocal() as db:
                result = await check_follows(db)
            if result.get("notified"):
                logger.info("Release detection: %s", result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unhandled error in release-check loop")


# Auto-import skips files modified this recently: a file copied into the
# Bindery (often over a network share) shows up at full name before its last
# byte lands, and hashing + moving it then would import a broken book.
AUTO_IMPORT_SETTLE_SECONDS = 30
_AUTO_IMPORT_SUPPORTED = {".epub", ".pdf", ".cbz", ".cbr", ".mobi"}


def _bindery_files_to_import(incoming: Path, now: float | None = None) -> list[Path]:
    """Supported, non-hidden files in the Bindery that have stopped changing."""
    import time
    now = time.time() if now is None else now
    found: list[Path] = []
    for p in sorted(incoming.rglob("*")):
        try:
            if not p.is_file():
                continue
            rel = p.relative_to(incoming)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if p.suffix.lower() not in _AUTO_IMPORT_SUPPORTED:
                continue
            if now - p.stat().st_mtime < AUTO_IMPORT_SETTLE_SECONDS:
                logger.debug("Auto-import: %s changed recently, trying next scan", p.name)
                continue
        except OSError:
            continue  # vanished or unreadable mid-scan; a later scan sees it
        found.append(p)
    return found


async def _run_auto_import() -> None:
    """Scan the incoming directory and auto-import any new supported files.

    Split into two phases per file so the event loop stays free:
      1. Ingest (sync, in thread): hash, move, extract metadata, create DB record
      2. Enrich (async): fetch external metadata, then apply + download cover in thread
    """
    import shutil
    from backend.core.database import SessionLocal
    from backend.models.book import Book, BookFile, BookTag
    from backend.models.user import User
    from backend.services.metadata import extract_metadata, sha256_file
    from backend.services.organizer import get_library_path, resolve_unique_path
    from backend.services.metadata_fetch import fetch_candidates
    from backend.services.audit import audit
    from backend.services.book_types import assign_book_to_type_library

    incoming = settings.incoming_dir
    if not incoming.exists():
        return

    files_to_import = _bindery_files_to_import(incoming)
    if not files_to_import:
        return

    logger.info("Auto-import: found %d file(s) in bindery", len(files_to_import))

    # ------------------------------------------------------------------
    # Phase 1 helper — runs in a thread so it never blocks the event loop
    # ------------------------------------------------------------------

    from backend.services.filename_parser import parse_filename

    def _ingest_file(file_path: Path) -> tuple[Book, str, str | None] | None:
        """Hash, move, extract metadata, create Book row. Returns (book, content_hash, admin_username) or None to skip."""
        with SessionLocal() as db:
            admin_user = db.query(User).filter(User.is_admin == True).first()  # noqa: E712
            added_by_id: int | None = admin_user.id if admin_user else None
            admin_username: str | None = admin_user.username if admin_user else None

            suffix = file_path.suffix.lower().lstrip(".")
            content_hash = sha256_file(file_path)

            # Skip if already in DB (by content hash)
            existing = db.query(Book).filter(Book.content_hash == content_hash).first()
            if existing:
                logger.info(
                    "Auto-import: skipping %s — already imported as book #%d",
                    file_path.name, existing.id,
                )
                return None

            # Also check by absolute file path (BookFile)
            abs_path = str(file_path.resolve())
            existing_file = db.query(BookFile).filter(BookFile.file_path == abs_path).first()
            if existing_file:
                logger.info("Auto-import: skipping %s — file path already registered", file_path.name)
                return None

            # Detect chapters/ subdir and parse filename for series/index/content_type
            rel_parts = file_path.relative_to(incoming).parts
            in_chapters_dir = len(rel_parts) > 1 and rel_parts[0].lower() == "chapters"
            parsed = parse_filename(file_path.name, in_chapters_dir=in_chapters_dir)

            # Extract embedded metadata
            meta = extract_metadata(file_path, settings.covers_dir)

            # NOTE: sibling-identity inheritance is deliberately NOT applied
            # here. Unattended auto-import must not rewrite what a file claims
            # about itself based on fuzzy matching — the sibling matcher only
            # powers the human-confirmed Bindery review (preview + series
            # cards), where its proposal is editable before anything commits.
            # Revisit if/when LLM-assisted matching (option C) earns auto-apply.

            # Decide the type BEFORE the move: its folder (#270) is part of
            # the destination.
            from backend.services.book_types import detect_book_type, type_layout
            auto_type = detect_book_type(
                db, fmt=suffix, is_manga=bool(meta.get("_is_manga")), in_chapters_dir=in_chapters_dir,
            )

            # Determine destination in library
            rel_lib = get_library_path(meta, file_path.name, type_layout(auto_type))
            dest = resolve_unique_path(settings.library_dir, rel_lib)
            dest.parent.mkdir(parents=True, exist_ok=True)

            # Move the file
            shutil.move(str(file_path), str(dest))
            logger.info("Auto-import: moved %s → %s", file_path.name, dest)

            file_size = dest.stat().st_size
            cover_path: str | None = meta.get("cover_path")

            # Merge: embedded metadata wins, filename parse fills gaps
            meta_series_index = meta.get("series_index")
            book = Book(
                title=meta.get("title") or parsed.title or dest.stem,
                author=meta.get("author") or parsed.author,
                series=meta.get("series") or parsed.series,
                series_index=meta_series_index if meta_series_index is not None else parsed.series_index,
                isbn=meta.get("isbn"),
                publisher=meta.get("publisher"),
                description=meta.get("description"),
                language=meta.get("language"),
                year=meta.get("year"),
                word_count=meta.get("word_count"),
                page_count=meta.get("page_count"),
                cover_path=cover_path,
                content_hash=content_hash,
                content_type=parsed.content_type,
                status="active",
                added_by=added_by_id,
                is_reviewed=False,
            )
            from backend.services.cover_color import refresh_cover_color
            refresh_cover_color(book)
            db.add(book)
            db.flush()

            from backend.services.chapters import replace_book_chapters
            replace_book_chapters(db, book.id, meta.get("_chapters"))

            db.add(BookFile(
                book_id=book.id,
                file_path=str(dest.resolve()),
                format=suffix,
                file_size=file_size,
                content_hash=content_hash,
            ))

            # Auto-assign book type (decided above, before the move)
            if auto_type is not None:
                book.book_type_id = auto_type.id

            # Genre tags from ComicInfo
            genres = [g for g in (meta.get("_genres") or []) if g]
            for genre in genres:
                db.add(BookTag(book_id=book.id, tag=genre, source="comic_info"))

            # Search index, in the same transaction as the book (#372)
            from backend.services.fts import index_book
            index_book(db, book, tags=genres)

            db.commit()

            # Assign to book-type library
            if book.book_type_id:
                from backend.models.library import BookType
                bt = db.get(BookType, book.book_type_id)
                if bt:
                    assign_book_to_type_library(db, book, bt)

            db.refresh(book)

            # Wishlist matcher — flag open wishes for admin review (no auto-fulfil)
            from backend.services.wish_matcher import match_on_book_created
            match_on_book_created(db, book)

            audit(
                db,
                "auto_import.imported",
                user_id=added_by_id,
                username=admin_username or "system",
                resource_type="book",
                resource_id=book.id,
                resource_title=book.title,
                details={"format": suffix, "source": "auto_import"},
            )

            # Clean up empty dirs left behind in bindery
            _cleanup_empty_dir(file_path.parent, incoming)

            logger.info(
                "Auto-import: imported book #%d '%s' (is_reviewed=False)",
                book.id, book.title,
            )

            # Detach identifiers needed for phase 2
            media_hint = book.book_type.slug if book.book_type else None
            return (book.id, book.title, book.author, book.isbn, book.series,
                    book.series_index, content_hash, book.content_type,
                    media_hint, book.language)

    # ------------------------------------------------------------------
    # Phase 2 helper — apply metadata + cover (sync, in thread)
    # ------------------------------------------------------------------

    def _reindex(db, book) -> None:
        """Bring the search index in line with the changed fields and tags."""
        from backend.services.fts import index_book
        db.flush()
        db.expire(book, ["tags"])
        index_book(db, book)

    def _apply_metadata(book_id: int, best, content_hash: str) -> None:
        from backend.services.metadata_rank import ScoreContext, score_candidate
        from backend.services.sibling_match import apply_tier

        with SessionLocal() as db:
            book = db.get(Book, book_id)
            if not book:
                return
            # Three confidence tiers (thresholds in sibling_match): a strong
            # match applies fully; a middling one only fills gaps in the prose
            # fields; a weak one is discarded outright. The old two-tier gate
            # protected title/author but still let a wrong match pollute ISBN,
            # tags and cover on a metadata-poor file.
            confidence = score_candidate(best, ScoreContext(
                title=book.title, author=book.author, isbn=book.isbn,
                year=book.year, language=book.language,
                series=book.series, series_index=book.series_index,
                media_hint=book.book_type.slug if book.book_type else None,
            ))
            tier = apply_tier(confidence)
            if tier == "discard":
                logger.info(
                    "Auto-import: discarding low-confidence match (score %d) "
                    "for book #%d — raw metadata kept for review", confidence, book_id,
                )
                return
            if tier == "full":
                book.title = best.title or book.title
                book.author = best.author or book.author
            else:
                logger.info(
                    "Auto-import: mid-confidence match (score %d) for book #%d — "
                    "filling prose gaps only", confidence, book_id,
                )
            if best.description and not book.description:
                book.description = best.description
            if best.publisher and not book.publisher:
                book.publisher = best.publisher
            if best.year and not book.year:
                book.year = best.year
            if tier != "full":
                _reindex(db, book)
                db.commit()
                return
            if best.isbn and not book.isbn:
                book.isbn = best.isbn
            if best.language and not book.language:
                book.language = best.language
            if best.series and not book.series:
                book.series = best.series
            if best.series_index is not None and book.series_index is None:
                book.series_index = best.series_index
            # Download cover if we don't have one
            if best.cover_url and not book.cover_path:
                try:
                    cover_data = asyncio.run(fetch_safe_image(best.cover_url))
                    from backend.services.metadata import save_cover
                    book.cover_path = save_cover(cover_data, settings.covers_dir, content_hash)
                    from backend.services.cover_color import refresh_cover_color
                    refresh_cover_color(book)
                except (UnsafeURLError, Exception) as exc:
                    logger.warning(
                        "Auto-import: failed to download cover for %s: %s",
                        book.title, exc,
                    )
            # Add tags from metadata source
            for tag_str in best.tags:
                tag_str = tag_str.strip()
                if tag_str:
                    db.add(BookTag(
                        book_id=book.id,
                        tag=tag_str,
                        source=best.source,
                    ))
            _reindex(db, book)
            db.commit()
            logger.info(
                "Auto-import: applied metadata from %s for book #%d '%s'",
                best.source, book.id, book.title,
            )

    # ------------------------------------------------------------------
    # Process each file: ingest in thread, fetch async, apply in thread
    # ------------------------------------------------------------------

    for file_path in sorted(files_to_import):
        try:
            result = await asyncio.to_thread(_ingest_file, file_path)
            if result is None:
                continue

            (book_id, title, author, isbn, series, series_index,
             content_hash, content_type, media_hint, language) = result

            # Phase 2: skip external fetch for chapters — APIs return wrong volume results
            if content_type == "chapter":
                continue

            # Phase 2: fetch metadata (async — uses httpx.AsyncClient internally)
            try:
                fetch_result = await fetch_candidates(
                    title=title,
                    author=author,
                    isbn=isbn,
                    series=series,
                    series_index=series_index,
                    language=language,
                    media_hint=media_hint,
                )
                if fetch_result.candidates:
                    best = fetch_result.candidates[0]
                    if best.title and best.author:
                        await asyncio.to_thread(_apply_metadata, book_id, best, content_hash)
            except Exception as exc:
                logger.warning(
                    "Auto-import: metadata fetch failed for %s: %s", title, exc
                )

        except Exception:
            logger.exception("Auto-import: failed to import %s", file_path.name)


def _cleanup_empty_dir(start: Path, stop_at: Path) -> None:
    """Walk upward from start removing empty dirs, never removing stop_at itself."""
    current = start.resolve()
    stop = stop_at.resolve()
    while current != stop and current != current.parent:
        try:
            if current.is_dir() and not any(current.iterdir()):
                current.rmdir()
            else:
                break
        except OSError:
            break
        current = current.parent


def migrate_book_cover_color(conn) -> None:
    """``books.cover_color``, the placeholder tint of a cover that has not
    loaded yet. Nullable: existing rows stay NULL until the background
    backfill (services/cover_color.py) reaches them. Idempotent. Commits."""
    from sqlalchemy import text

    cols = {r[1] for r in conn.execute(text("PRAGMA table_info(books)")).fetchall()}
    if cols and "cover_color" not in cols:
        conn.execute(text("ALTER TABLE books ADD COLUMN cover_color VARCHAR(7)"))
        conn.commit()


def migrate_reading_history_index(conn) -> None:
    """Composite index on reading_history (user_id, book_id); create_all only
    builds indexes for brand-new tables. Tome never runs ANALYZE, so with the
    single-column indexes alone the planner walks every history row of the
    user to find the unlinked ones (``attach_history``) and to draw a book's
    progress line; with this one it seeks (user, book) or (user, NULL).
    Idempotent. Commits."""
    from sqlalchemy import text

    if not conn.execute(text("PRAGMA table_info(reading_history)")).fetchall():
        return  # table not there (yet)
    conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_reading_history_user_book "
        "ON reading_history (user_id, book_id)"
    ))
    conn.commit()


def migrate_api_key_kind(conn) -> None:
    """``api_keys.kind`` (what a device key opens; see the model). Every key
    from before the column is a KOReader plugin key, which is the default. An
    older Tome ignores the column and its inserts get the default. Idempotent.
    Commits."""
    from sqlalchemy import text

    cols = {r[1] for r in conn.execute(text("PRAGMA table_info(api_keys)")).fetchall()}
    if cols and "kind" not in cols:
        conn.execute(text("ALTER TABLE api_keys ADD COLUMN kind VARCHAR(16) NOT NULL DEFAULT 'plugin'"))
        conn.commit()


def migrate_book_file_external(conn) -> None:
    """``book_files.external`` (a file used where it is, outside Tome's
    library; see the model). Every file from before the column lives in Tome's
    library, which is the default 0. An older Tome ignores the column and its
    inserts get the default. Idempotent. Commits."""
    from sqlalchemy import text

    cols = {r[1] for r in conn.execute(text("PRAGMA table_info(book_files)")).fetchall()}
    if cols and "external" not in cols:
        conn.execute(text("ALTER TABLE book_files ADD COLUMN external BOOLEAN NOT NULL DEFAULT 0"))
        conn.commit()


def migrate_reader_page_attribution(conn) -> None:
    """Columns for pages attributed from a KOSync reader's page counter
    (services/kosync_stats.py, "page attribution"); create_all does not add
    columns to tables that already exist. Idempotent. Commits.

    ``reading_sessions.pages_attributed`` defaults to 0 = counted by its own
    source, which every session before it was; an older Tome ignores the
    column (it selects named columns) and its inserts get the default. The
    reader-stats tables may already exist in a tester's database from before
    these columns; a receipt from then counts as received when it was last
    updated, the closest Tome knows.
    """
    from sqlalchemy import text

    def cols(table: str) -> set[str]:
        return {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}

    rs_cols = cols("reading_sessions")
    if rs_cols and "pages_attributed" not in rs_cols:
        conn.execute(text("ALTER TABLE reading_sessions ADD COLUMN pages_attributed BOOLEAN NOT NULL DEFAULT 0"))
        conn.commit()
    kbs_cols = cols("kosync_book_stats")
    for col, ddl in (
        ("counter_epoch", "INTEGER NOT NULL DEFAULT 0"),
        ("pages_attributed", "INTEGER NOT NULL DEFAULT 0"),
        ("pages_pending", "INTEGER NOT NULL DEFAULT 0"),
        ("pending_since", "DATETIME"),
    ):
        if kbs_cols and col not in kbs_cols:
            conn.execute(text(f"ALTER TABLE kosync_book_stats ADD COLUMN {col} {ddl}"))
            conn.commit()
    ksr_cols = cols("kosync_session_receipts")
    for col, ddl in (("pages_epoch", "INTEGER"), ("attributed_seconds", "INTEGER"), ("received_at", "DATETIME")):
        if ksr_cols and col not in ksr_cols:
            conn.execute(text(f"ALTER TABLE kosync_session_receipts ADD COLUMN {col} {ddl}"))
            conn.commit()
    if ksr_cols:
        conn.execute(text(
            "UPDATE kosync_session_receipts SET received_at = updated_at WHERE received_at IS NULL"))
        conn.commit()


def frontend_dist_dir(frontend_root: Path, ui: str) -> Path:
    """The built bundle to serve. ``TOME_UI=classic`` picks ``dist-classic``
    (the pre-3.0 look, built from the last 2.x tag by the Dockerfile) when it
    is there; a missing classic bundle falls back to the new one with a
    warning rather than an empty site."""
    new = frontend_root / "dist"
    if (ui or "new").lower() != "classic":
        return new
    classic = frontend_root / "dist-classic"
    if classic.exists():
        return classic
    logger.warning("TOME_UI=classic but %s is missing; serving the new UI", classic)
    return new


def create_app(frontend_dist: Path | None = None) -> FastAPI:
    app = FastAPI(
        title="Tome",
        description="Self-hosted ebook library",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )

    # Yearbook outside its season (backend/services/yearbook_offer.py): 403
    # with a machine-readable reason and the day it opens again.
    from fastapi.responses import JSONResponse
    from backend.services.yearbook_offer import YearbookOutOfSeason

    @app.exception_handler(YearbookOutOfSeason)
    async def _yearbook_out_of_season(_request, exc: YearbookOutOfSeason):
        return JSONResponse(status_code=403, content={
            "detail": str(exc), "reason": exc.reason, "opens_on": exc.opens_on.isoformat()})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],  # Vite dev server
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Gzip the API's JSON and the app's JS/CSS/HTML (never downloads or images).
    from backend.core.compression import TextGZipMiddleware
    app.add_middleware(TextGZipMiddleware, minimum_size=1024, compresslevel=6)

    # SessionMiddleware backs the OIDC handshake (transient state/nonce/PKCE).
    # Cookie carries only short-lived OAuth state; cleared after the callback.
    # Mark it Secure when the public origin is https so it survives a proxied
    # TLS deployment without breaking plain-http local dev.
    from starlette.middleware.sessions import SessionMiddleware
    settings.ensure_dirs()
    if (settings.oidc_only or settings.oidc_auto_connect) and not settings.oidc_configured:
        logger.warning(
            "TOME_OIDC_ONLY / TOME_OIDC_AUTO_CONNECT are set but SSO is not fully "
            "configured (TOME_OIDC_ENABLED, issuer, client id and secret). Both are "
            "ignored and password sign-in stays on."
        )
    _session_secure = (
        (settings.oidc_redirect_url or settings.public_url or "").lower().startswith("https")
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.resolve_secret_key(),
        same_site="lax",
        https_only=_session_secure,
        max_age=600,
    )

    # Refuse request bodies over TOME_MAX_UPLOAD_MB before they reach the disk.
    from backend.core.request_limits import BodySizeLimitMiddleware
    app.add_middleware(BodySizeLimitMiddleware)

    # nosniff / same-origin referrer / SAMEORIGIN framing on every response.
    # Added last, so it is the outermost layer and also covers the 413 above.
    from backend.core.headers import SecurityHeadersMiddleware
    app.add_middleware(SecurityHeadersMiddleware)

    # API routes
    app.include_router(health.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    app.include_router(devices_api.router, prefix="/api")
    app.include_router(telemetry_api.router, prefix="/api")
    app.include_router(home.router, prefix="/api")
    app.include_router(books.router, prefix="/api")
    app.include_router(libraries.router, prefix="/api")
    app.include_router(book_types.router, prefix="/api")
    app.include_router(users.router, prefix="/api")
    app.include_router(downloads.router, prefix="/api")
    app.include_router(opds.router)  # mounted at /opds, not /api
    app.include_router(opds_pins.router, prefix="/api")
    app.include_router(kosync.router, prefix="/api")  # mounted at /api/v1/
    app.include_router(kosync_stats.router, prefix="/api")  # /api/v1/api/v1/stats/ (sic)
    app.include_router(crosspoint.router, prefix="/api")  # /api/v1/crosspoint/
    app.include_router(tome_sync.router, prefix="/api")
    app.include_router(reading_calendar_api.router, prefix="/api")
    app.include_router(yearbook_api.router, prefix="/api")
    app.include_router(reading_depth_api.router, prefix="/api")
    app.include_router(chapter_stops_api.router, prefix="/api")
    app.include_router(chapter_stops_api.plugin_router, prefix="/api")
    app.include_router(stats.router, prefix="/api")
    app.include_router(quick_connect.router, prefix="/api")
    app.include_router(admin_duplicates.router, prefix="/api")
    app.include_router(calibre_api.router, prefix="/api")
    app.include_router(word_count_api.router, prefix="/api")
    app.include_router(bindery.router, prefix="/api/bindery", tags=["bindery"])
    app.include_router(api_tokens.router, prefix="/api")
    app.include_router(series_api.router, prefix="/api")
    app.include_router(hardcover_api.router, prefix="/api")
    app.include_router(send_to_device.router, prefix="/api")
    # Wishlist + notifications — static paths registered before /{id} routes
    app.include_router(wishlist_api.router, prefix="/api")
    app.include_router(notifications_api.router, prefix="/api")
    app.include_router(oidc_api.router, prefix="/api")
    app.include_router(goals_api.router, prefix="/api")
    app.include_router(meta_api.router, prefix="/api")
    app.include_router(admin_covers.router, prefix="/api")
    app.include_router(reading_import.router, prefix="/api")
    app.include_router(admin_backup.router, prefix="/api")
    app.include_router(share_api.router, prefix="/api")
    app.include_router(annotations_api.router, prefix="/api")
    app.include_router(sync_code_api.router, prefix="/api")
    app.include_router(device_books_api.router, prefix="/api")

    # Serve frontend static files in production (SPA fallback)
    if frontend_dist is None:
        frontend_dist = frontend_dist_dir(Path(__file__).parent.parent / "frontend", settings.ui)
    if frontend_dist.exists():
        from starlette.responses import FileResponse as _FileResponse

        index_html = frontend_dist / "index.html"
        _dist_root = frontend_dist.resolve()
        _classic_ui = frontend_dist.name == "dist-classic"

        # Built files under /assets carry a content hash in their name, so a
        # browser may keep them for good. index.html, the service worker and
        # the manifest must be checked on every load, or a deploy would leave
        # browsers on the old app (or asking for asset files that are gone).
        class _HashedAssets(StaticFiles):
            def file_response(self, *args, **kwargs):
                response = super().file_response(*args, **kwargs)
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
                return response

        app.mount("/assets", _HashedAssets(directory=str(frontend_dist / "assets")), name="static-assets")

        _no_cache = {"Cache-Control": "no-cache"}

        # The fallback never claims a machine path: an unknown /api or /opds
        # URL falls through to the router's own JSON 404 (or 405 when the
        # path exists under another method), so clients can tell "this
        # server has no such endpoint" from a page of HTML.
        from fastapi.routing import APIRoute
        from starlette.routing import Match

        _machine_prefixes = ("/api", "/opds")

        class _SpaRoute(APIRoute):
            def matches(self, scope):
                path = scope.get("path", "")
                root = scope.get("root_path", "")
                if root and path.startswith(root):
                    path = path[len(root):]
                if any(path == p or path.startswith(p + "/") for p in _machine_prefixes):
                    return Match.NONE, {}
                return super().matches(scope)

        async def spa_fallback(full_path: str):
            # Serve the actual file if it exists, otherwise index.html. The
            # path comes from the URL, so it is resolved and must stay inside
            # the frontend folder: "../" segments (plain or percent-encoded)
            # would otherwise reach any file the server can read.
            file = (frontend_dist / full_path).resolve()
            if full_path and file.is_relative_to(_dist_root) and file.is_file():
                if file.suffix == ".html":
                    return _FileResponse(str(file), headers=_page_headers(file))
                if file.suffix == ".webmanifest" or file.name in ("sw.js", "registerSW.js") or file.name.startswith("workbox-"):
                    return _FileResponse(str(file), headers=_no_cache)
                # Fonts, icons, the reader's foliate files: unhashed names
                return _FileResponse(str(file), headers={"Cache-Control": "public, max-age=86400"})
            return _FileResponse(str(index_html), headers=_page_headers(index_html))

        from backend.core.headers import csp_enabled, csp_for_file

        def _page_headers(file: Path) -> dict[str, str]:
            # The policy keeps script inside a book from running (see
            # backend/core/headers.py). The switch is read per request.
            headers = dict(_no_cache)
            if csp_enabled(settings.content_security_policy):
                headers["Content-Security-Policy"] = csp_for_file(file)
            return headers

        # A share page: the same index.html, plus the link preview tags of a
        # live Yearbook link (crawlers run no script; backend/api/share.py).
        # Only this path takes the lookup. Any other answer is the file as
        # the fallback serves it, so an unknown, expired or revoked token and
        # a link of another kind give the same page.
        from fastapi import Depends, Request
        from fastapi.responses import HTMLResponse
        from sqlalchemy.orm import Session
        from backend.core.database import get_db

        def share_page(token: str, request: Request, db: Session = Depends(get_db)):
            headers = {**_page_headers(index_html), "X-Robots-Tag": "noindex, nofollow"}
            try:
                if _classic_ui:
                    # The classic share page predates the Yearbook.
                    plain = share_api.yearbook_classic_page(db, request, token)
                    if plain is not None:
                        return share_api.head_like_get(request, HTMLResponse(plain, headers=headers))
                page = index_html.read_text(encoding="utf-8")
                tagged = share_api.yearbook_share_page(db, request, token, page)
            except Exception:  # noqa: BLE001 - a preview never breaks the page
                logger.exception("Share page tags failed")
                tagged = None
            if tagged is None:
                return _FileResponse(str(index_html), headers=headers)
            return share_api.head_like_get(request, HTMLResponse(tagged, headers=headers))

        # HEAD as well: link preview crawlers often ask HEAD before GET.
        app.router.add_api_route("/share/{token}", share_page, methods=["GET", "HEAD"])
        app.router.add_api_route(
            "/{full_path:path}", spa_fallback, methods=["GET"], route_class_override=_SpaRoute,
        )

    return app


app = create_app()
