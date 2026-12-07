"""Admin: check a Calibre library, then import it by copy or by reference.

``POST /admin/calibre/check`` starts the read-only check of a folder on the
server, ``GET /admin/calibre/check`` returns its progress and, once done, the
report. ``POST /admin/calibre/import`` copies the importable books into Tome's
library, or with ``mode: "reference"`` uses them where they are
(backend/services/calibre_import.py); ``GET /admin/calibre/import`` returns
its progress and result. The Calibre folder is never written to.
"""
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.database import get_db
from backend.core.permissions import require_role
from backend.core.security import get_current_user
from backend.models.user import User
from backend.services import calibre_import, calibre_import_job, calibre_job
from backend.services.audit import audit
from backend.services.calibre_check import CalibreLibraryError

router = APIRouter(prefix="/admin/calibre", tags=["calibre"])


class CheckRequest(BaseModel):
    path: str


class ImportRequest(BaseModel):
    path: str
    library_id: Optional[int] = None
    book_type_id: Optional[int] = None
    reviewed: bool = True
    confirm_untested_schema: bool = False
    mode: Literal["copy", "reference"] = "copy"


def _refuse(status: int, reason: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, "reason": reason})


def _library_path(raw: str) -> Path:
    """The folder a request names, or the same 404/422 for every route."""
    raw = raw.strip()
    if not raw:
        raise HTTPException(status_code=422, detail="Enter the folder of the Calibre library.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise HTTPException(status_code=422, detail="Enter the full path of the folder, starting with /.")
    if not path.is_dir():
        raise HTTPException(status_code=404, detail="This folder does not exist on the server. In Docker, mount the Calibre library into the container first.")
    if not (path / "metadata.db").is_file():
        raise HTTPException(status_code=422, detail="There is no metadata.db in this folder, so it is not a Calibre library.")
    return path


def _status() -> dict:
    state = calibre_job.snapshot()
    state["default_path"] = str(settings.calibre_dir)
    state["default_path_exists"] = (settings.calibre_dir / "metadata.db").is_file()
    return state


def _import_status() -> dict:
    state = calibre_import_job.snapshot()
    state["library_writable"] = calibre_import.library_writable()
    state["free_bytes"] = calibre_import.free_bytes()
    return state


# ── Check ────────────────────────────────────────────────────────────────────

@router.get("/check")
def check_status(current_user: User = Depends(get_current_user)) -> dict:
    require_role(current_user, "admin")
    return _status()


@router.post("/check", status_code=202)
def start_check(
    body: CheckRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_role(current_user, "admin")
    path = _library_path(body.path)
    if calibre_import_job.is_active():
        return _refuse(409, "running", "An import is running.")
    if calibre_job.start(path) is None:
        return _refuse(409, "running", "A check is already running.")
    audit(
        db, "calibre.check_started",
        user_id=current_user.id, username=current_user.username,
        details={"path": str(path)},
        ip=request.client.host if request.client else None,
    )
    return _status()


@router.post("/check/cancel")
def cancel_check(current_user: User = Depends(get_current_user)) -> dict:
    require_role(current_user, "admin")
    calibre_job.cancel()
    return _status()


@router.delete("/check")
def clear_check(current_user: User = Depends(get_current_user)) -> dict:
    require_role(current_user, "admin")
    calibre_job.reset()
    return _status()


# ── Import ───────────────────────────────────────────────────────────────────

@router.get("/import")
def import_status(current_user: User = Depends(get_current_user)) -> dict:
    require_role(current_user, "admin")
    return _import_status()


@router.post("/import", status_code=202)
def start_import(
    body: ImportRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_role(current_user, "admin")
    path = _library_path(body.path)
    if calibre_import_job.is_active() or calibre_job.snapshot().get("status") == "running":
        return _refuse(409, "running", "A Calibre check or import is already running.")

    from backend.models.library import BookType, Library
    if body.library_id is not None and db.get(Library, body.library_id) is None:
        raise HTTPException(status_code=422, detail="This library does not exist.")
    if body.book_type_id is not None and db.get(BookType, body.book_type_id) is None:
        raise HTTPException(status_code=422, detail="This book type does not exist.")

    try:
        plan = calibre_import.preflight(path, db, mode=body.mode,
                                        confirm_untested_schema=body.confirm_untested_schema)
    except calibre_import.ImportRefused as exc:
        return _refuse(409, exc.reason, exc.message)
    except CalibreLibraryError as exc:
        return _refuse(422, exc.reason, exc.message)

    options = calibre_import.ImportOptions(
        library_id=body.library_id, book_type_id=body.book_type_id, reviewed=body.reviewed, mode=body.mode,
    )
    user = {"id": current_user.id, "username": current_user.username}
    if calibre_import_job.start(path, options, user) is None:
        return _refuse(409, "running", "A Calibre check or import is already running.")
    audit(
        db, "calibre.import_started",
        user_id=current_user.id, username=current_user.username,
        details={"path": str(path), "mode": options.mode, "options": options.as_dict(), "planned": plan,
                 "confirm_untested_schema": body.confirm_untested_schema},
        ip=request.client.host if request.client else None,
    )
    return _import_status()


@router.post("/import/cancel")
def cancel_import(current_user: User = Depends(get_current_user)) -> dict:
    require_role(current_user, "admin")
    calibre_import_job.cancel()
    return _import_status()


@router.delete("/import")
def clear_import(current_user: User = Depends(get_current_user)):
    require_role(current_user, "admin")
    if not calibre_import_job.reset():
        return _refuse(409, "running", "The import is still running.")
    return _import_status()
