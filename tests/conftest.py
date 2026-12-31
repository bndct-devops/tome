"""Test infrastructure for the Tome backend.

Uses an in-memory SQLite engine so tests run fast and never touch disk.
The `get_db` dependency is overridden on the FastAPI app so the TestClient
always talks to the same in-memory database as the fixtures.
"""
import os
import tempfile

# The app's startup (schema changes, seeding, background threads) runs for
# every TestClient, against the folders in the settings. Point them at a
# throwaway directory BEFORE any backend import, so a test run never reads or
# writes the developer's real ./data, ./library or ./bindery, and ignore the
# developer's .env so local tokens and switches cannot leak into the tests.
_TEST_ROOT = tempfile.mkdtemp(prefix="tome-tests-")
for _name in ("DATA", "LIBRARY", "INCOMING"):
    _dir = os.path.join(_TEST_ROOT, _name.lower())
    os.makedirs(_dir, exist_ok=True)
    os.environ[f"TOME_{_name}_DIR"] = _dir
os.environ["TOME_ENV_FILE"] = os.path.join(_TEST_ROOT, "no.env")

# Scans run serially in tests: worker processes wouldn't see monkeypatched
# extraction, and in-process keeps tests fast and deterministic.
os.environ.setdefault("TOME_SCAN_WORKERS", "1")

# The update check must never run under pytest: lifespan would start the
# background loop, and every request to the real endpoint counts as an
# installation. Tests that need the endpoint enabled patch settings.
os.environ["TOME_UPDATE_CHECK"] = "false"
os.environ["TOME_UPDATE_CHECK_URL"] = "http://update-check.invalid/latest.json"

# Belt-and-suspenders: neutralise any real SMTP credentials so tests can
# never accidentally open a live connection even if .env is present.
for _smtp_var in (
    "TOME_SMTP_HOST",
    "TOME_SMTP_USER",
    "TOME_SMTP_PASSWORD",
    "TOME_SMTP_FROM",
):
    os.environ.pop(_smtp_var, None)

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, Session
from starlette.testclient import TestClient
from unittest.mock import patch, MagicMock

# Import Base BEFORE create_app so all model metadata is registered
from backend.core.database import Base, get_db
from backend.core.security import hash_password, create_access_token
from backend.models.user import User, UserPermission
from backend.models.book import Book, BookFile, BookTag
from backend.models.reading_goal import ReadingGoal  # noqa: F401 — registers table metadata


# ── Global SMTP guard ─────────────────────────────────────────────────────────
#
# Patches smtplib.SMTP and smtplib.SMTP_SSL for every test so no test can ever
# open a real mail connection, regardless of per-test patching discipline.
# We raise RuntimeError rather than silently no-op so any accidental attempt
# fails loudly instead of pretending to send.

# Pin anyio tests to asyncio. anyio's default `anyio_backend` fixture
# parametrizes over every *installed* backend, so a dev machine with trio in
# the venv silently doubles every anyio test with a [trio] variant — and the
# code under test (metadata_fetch's asyncio.gather, FastAPI itself) is
# asyncio-only by design. CI has no trio, so those variants never ran there.
@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True, scope="function")
def _reset_reading_history():
    """The reading history kept between requests is per server process; every
    test has its own data under the same user ids."""
    from backend.services import reading_depth
    reading_depth.clear_history_cache()
    yield
    reading_depth.clear_history_cache()


@pytest.fixture(autouse=True, scope="function")
def _reset_login_throttle():
    """Failed logins in one test must not make a later test back off."""
    from backend.core.login_throttle import throttle
    throttle.reset()
    yield
    throttle.reset()


@pytest.fixture(autouse=True, scope="function")
def _block_smtp():
    """Autouse fixture: replace smtplib.SMTP / SMTP_SSL with a hard block."""
    def _blocked(*args, **kwargs):
        raise RuntimeError(
            "SMTP blocked in tests — patch send_wish_fulfilled_email or "
            "backend.services.email explicitly if you need to assert on email calls"
        )

    with (
        patch("smtplib.SMTP", side_effect=_blocked),
        patch("smtplib.SMTP_SSL", side_effect=_blocked),
    ):
        yield


# ── In-memory test engine ─────────────────────────────────────────────────────

TEST_DATABASE_URL = "sqlite:///:memory:"

test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
)


def _enable_foreign_keys(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


event.listen(test_engine, "connect", _enable_foreign_keys)

TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


def _init_test_db():
    """Create all tables (and the FTS virtual table) on the in-memory engine."""
    # Import all models so their metadata is registered with Base
    import backend.models.library  # noqa: F401
    import backend.models.user_book_status  # noqa: F401
    import backend.models.audit_log  # noqa: F401
    import backend.models.duplicate_dismissal  # noqa: F401
    import backend.models.kosync  # noqa: F401
    import backend.models.tome_sync  # noqa: F401
    import backend.models.opds_pin  # noqa: F401
    import backend.models.quick_connect  # noqa: F401
    import backend.models.api_token  # noqa: F401
    import backend.models.series_meta  # noqa: F401
    import backend.models.wish  # noqa: F401
    import backend.models.notification  # noqa: F401
    import backend.models.send_queue  # noqa: F401
    import backend.models.ko_stats  # noqa: F401
    import backend.models.download_event  # noqa: F401

    Base.metadata.create_all(bind=test_engine)

    # Create the FTS virtual table (content-less FTS5 is a SQLite extension,
    # available in CPython's bundled sqlite3 build). Mirrors init_fts()'s
    # schema (backend/core/database.py) so tests exercise the same trigram
    # tokenizer used in production.
    with test_engine.connect() as conn:
        conn.execute(text("""
            CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
                title, author, series, description, tags,
                tokenize='trigram remove_diacritics 1'
            )
        """))
        conn.commit()


_init_test_db()


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def db() -> Session:
    """Yields a SQLAlchemy Session that is rolled back after each test."""
    connection = test_engine.connect()
    transaction = connection.begin()
    # autoflush=False mirrors backend.core.database.SessionLocal. A session
    # that autoflushes hides a whole class of prod bugs: queries silently see
    # rows that are still pending in the real server session (see #215).
    session = Session(bind=connection, autoflush=False)

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture()
def admin_user(db: Session) -> tuple[User, str]:
    """Create an admin User with a UserPermission row and return (user, jwt_token)."""
    user = User(
        username="testadmin",
        email="testadmin@example.com",
        hashed_password=hash_password("adminpass123"),
        is_active=True,
        is_admin=True,
        must_change_password=False,
    )
    db.add(user)
    db.flush()  # populate user.id

    perms = UserPermission(
        user_id=user.id,
        can_upload=True,
        can_download=True,
        can_edit_metadata=True,
        can_delete_books=True,
        can_manage_libraries=True,
        can_manage_tags=True,
        can_manage_series=True,
        can_manage_users=True,
        can_approve_bindery=True,
        can_view_stats=True,
        can_use_opds=True,
        can_use_kosync=True,
        can_share=True,
        can_bulk_operations=True,
    )
    db.add(perms)
    db.flush()

    token = create_access_token(subject=user.id)
    return user, token


@pytest.fixture()
def client(db: Session, admin_user: tuple[User, str]) -> TestClient:
    """TestClient with the test DB injected and an admin Authorization header."""
    _user, token = admin_user

    # Import here so the app module is not initialised at collection time
    from backend.main import create_app

    app = create_app()

    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app, raise_server_exceptions=True) as c:
        c.headers["Authorization"] = f"Bearer {token}"
        yield c

    app.dependency_overrides.clear()


@pytest.fixture()
def make_book(db: Session, admin_user: tuple[User, str]):
    """Factory fixture — call it to create a Book with sensible defaults.

    Accepts keyword overrides for any Book field plus:
      - ``file_path``  (default generated from title)
      - ``file_format`` (default "epub")
      - ``file_size``  (default 1024)
    """
    user, _ = admin_user
    created: list[Book] = []

    def _make(
        title: str = "Test Book",
        author: str | None = "Test Author",
        series: str | None = None,
        series_index: float | None = None,
        isbn: str | None = None,
        content_hash: str | None = None,
        year: int | None = None,
        subtitle: str | None = None,
        publisher: str | None = None,
        language: str | None = "en",
        description: str | None = None,
        cover_path: str | None = None,
        # BookFile fields
        file_path: str | None = None,
        file_format: str = "epub",
        file_size: int = 1024,
        tags: list[str] | None = None,
    ) -> Book:
        book = Book(
            title=title,
            subtitle=subtitle,
            author=author,
            series=series,
            series_index=series_index,
            isbn=isbn,
            content_hash=content_hash,
            year=year,
            publisher=publisher,
            language=language,
            description=description,
            cover_path=cover_path,
            status="active",
            added_by=user.id,
        )
        db.add(book)
        db.flush()  # populate book.id

        resolved_path = file_path or f"/library/{book.id}/{title.replace(' ', '_')}.{file_format}"
        bf = BookFile(
            book_id=book.id,
            file_path=resolved_path,
            format=file_format,
            file_size=file_size,
        )
        db.add(bf)

        for tag_str in (tags or []):
            db.add(BookTag(book_id=book.id, tag=tag_str, source="user"))

        db.flush()
        created.append(book)
        return book

    yield _make


# ── Yearbook season ───────────────────────────────────────────────────────────

@pytest.fixture()
def yearbook_day(monkeypatch):
    """Set the reader's today as the Yearbook season and offer see it
    (``yearbook_offer.today_for``), and the server's own date
    (``yearbook_offer.server_today``) to the same day; the clock itself is
    never touched."""
    from backend.services import yearbook_offer

    def set_day(day):
        monkeypatch.setattr(yearbook_offer, "today_for", lambda _ctx: day)
        monkeypatch.setattr(yearbook_offer, "server_today", lambda: day)
    return set_day


@pytest.fixture()
def in_season(db: Session, yearbook_day):
    """Yearbook open by the calendar (10 December 2026), on a server that got
    Yearbook long ago (not the introduction window)."""
    from datetime import date
    from backend.models.instance_setting import InstanceSetting
    from backend.services import yearbook_offer
    db.add(InstanceSetting(key=yearbook_offer.KEY_INTRODUCED, value="2020-03-01"))
    db.flush()
    yearbook_day(date(2026, 12, 10))
