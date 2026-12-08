"""The one running Calibre library check, kept in memory.

A check of a large library on a slow disk takes longer than a web request
should, so it runs in a daemon thread and the page polls for it. One check at
a time; the state lives in this process (Tome runs one worker).
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

from backend.core.database import SessionLocal
from backend.services import calibre_check

_lock = threading.Lock()
_cancel = threading.Event()
_state: dict[str, Any] = {"status": "idle"}


def snapshot() -> dict[str, Any]:
    with _lock:
        return dict(_state)


def _set(**values: Any) -> None:
    with _lock:
        _state.update(values)


def _open_db() -> Any:
    return SessionLocal()


def _run(path: Path) -> None:
    db = _open_db()
    try:
        report = calibre_check.check_library(
            path, db,
            on_progress=lambda done, total: _set(done=done, total=total),
            should_stop=_cancel.is_set,
        )
        _set(status="done", report=report, finished_at=time.time())
    except calibre_check.CheckCancelled:
        _set(status="cancelled", finished_at=time.time())
    except calibre_check.CalibreLibraryError as exc:
        _set(status="error", reason=exc.reason, error=exc.message, finished_at=time.time())
    except Exception as exc:  # a library nobody thought of must not kill the thread silently
        _set(status="error", reason="unexpected", error=f"{type(exc).__name__}: {exc}", finished_at=time.time())
    finally:
        if db is not None:
            db.close()


def start(path: Path, *, wait: bool = False) -> Optional[dict[str, Any]]:
    """Start a check. Returns None when a check or an import is running."""
    from backend.services import calibre_import_job  # local: that module imports this one

    if calibre_import_job.is_active():
        return None
    with _lock:
        if _state.get("status") == "running":
            return None
        _cancel.clear()
        _state.clear()
        _state.update(status="running", path=str(path), done=0, total=0, started_at=time.time())
    thread = threading.Thread(target=_run, args=(path,), name="calibre-check", daemon=True)
    thread.start()
    if wait:
        thread.join()
    return snapshot()


def cancel() -> dict[str, Any]:
    _cancel.set()
    return snapshot()


def reset() -> None:
    """Forget a finished check. A running one is left alone."""
    with _lock:
        if _state.get("status") != "running":
            _state.clear()
            _state["status"] = "idle"
