"""The one running Calibre import, kept in memory.

Same shape as the check job (calibre_job.py): a daemon thread, a lock, a
cancel Event; one import at a time, state in this process (Tome runs one
worker). Cancel lets the book in flight finish, then stops; what was imported
stays imported.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

from backend.core.database import SessionLocal
from backend.services import calibre_check, calibre_import, calibre_job
from backend.services.calibre_import import ImportOptions

ACTIVE = ("running", "stopping")

_lock = threading.Lock()
_cancel = threading.Event()


def _idle() -> dict[str, Any]:
    return {
        "status": "idle", "path": None, "options": None, "started_at": None, "finished_at": None,
        "progress": {"books_done": 0, "books_total": 0, "bytes_done": 0, "bytes_total": 0, "current": None},
        "result": None, "error": None,
    }


_state: dict[str, Any] = _idle()


def snapshot() -> dict[str, Any]:
    with _lock:
        out = dict(_state)
        out["progress"] = dict(_state["progress"])
        return out


def is_active() -> bool:
    with _lock:
        return _state["status"] in ACTIVE


def _set(**values: Any) -> None:
    with _lock:
        _state.update(values)


def _open_db() -> Any:
    return SessionLocal()


def _close_db(db: Any) -> None:
    db.close()


def _finish_audit(db: Any, user: dict[str, Any], path: Path, status: str, result: Optional[dict[str, Any]],
                  error: Optional[str], mode: str = calibre_import.MODE_COPY) -> None:
    from backend.services.audit import audit

    details: dict[str, Any] = {"path": str(path), "mode": mode, "status": status}
    if result is not None:
        details.update({
            "imported": result["imported"],
            "added_formats": result["added_formats"],
            "relinked": result["relinked"],
            "copied_in": result["copied_in"],
            "skipped": {s["code"]: s["count"] for s in result["skipped"]},
            "failed": result["failed"]["count"],
        })
    if error:
        details["error"] = error
    audit(db, "calibre.import_finished", user_id=user.get("id"), username=user.get("username"), details=details)


def _run(path: Path, options: ImportOptions, user: dict[str, Any]) -> None:
    db = _open_db()
    status, result, error = "error", None, None
    try:
        def progress(values: dict[str, Any]) -> None:
            with _lock:
                _state["progress"] = values

        def should_stop() -> bool:
            return _cancel.is_set()

        result, cancelled = calibre_import.run_import(
            path, db, options, user_id=user.get("id"), on_progress=progress, should_stop=should_stop,
        )
        status = "cancelled" if cancelled else "done"
    except calibre_check.CalibreLibraryError as exc:
        error = exc.message
    except Exception as exc:  # the thread must never die without a word
        error = f"{type(exc).__name__}: {exc}"
    finally:
        with _lock:
            _state.update(status=status, result=result, error=error, finished_at=time.time())
            _state["progress"] = {**_state["progress"], "current": None}
        try:
            _finish_audit(db, user, path, status, result, error, options.mode)
        finally:
            _close_db(db)


def start(path: Path, options: ImportOptions, user: dict[str, Any], *, wait: bool = False) -> Optional[dict[str, Any]]:
    """Start an import. Returns None when an import or a check is running."""
    if calibre_job.snapshot().get("status") == "running":
        return None
    with _lock:
        if _state["status"] in ACTIVE:
            return None
        _cancel.clear()
        _state.clear()
        _state.update(_idle())
        _state.update(status="running", path=str(path), options=options.as_dict(), started_at=time.time())
    thread = threading.Thread(target=_run, args=(path, options, user), name="calibre-import", daemon=True)
    thread.start()
    if wait:
        thread.join()
    return snapshot()


def cancel() -> dict[str, Any]:
    with _lock:
        if _state["status"] == "running":
            _cancel.set()
            _state["status"] = "stopping"
    return snapshot()


def reset() -> bool:
    """Forget a finished import. False (and nothing changes) while one runs."""
    with _lock:
        if _state["status"] in ACTIVE:
            return False
        _state.clear()
        _state.update(_idle())
        return True
