"""Admin: check a Calibre library before importing it.

Read-only. ``POST /admin/calibre/check`` starts the check of a folder on the
server, ``GET /admin/calibre/check`` returns its progress and, once done, the
report. Nothing is imported here.
"""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.database import get_db
from backend.core.permissions import require_role
from backend.core.security import get_current_user
from backend.models.user import User
from backend.services import calibre_job
from backend.services.audit import audit

router = APIRouter(prefix="/admin/calibre", tags=["calibre"])


class CheckRequest(BaseModel):
    path: str


def _status() -> dict:
    state = calibre_job.snapshot()
    state["default_path"] = str(settings.calibre_dir)
    state["default_path_exists"] = (settings.calibre_dir / "metadata.db").is_file()
    return state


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
) -> dict:
    require_role(current_user, "admin")
    raw = body.path.strip()
    if not raw:
        raise HTTPException(status_code=422, detail="Enter the folder of the Calibre library.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise HTTPException(status_code=422, detail="Enter the full path of the folder, starting with /.")
    if not path.is_dir():
        raise HTTPException(status_code=404, detail="This folder does not exist on the server. In Docker, mount the Calibre library into the container first.")
    if not (path / "metadata.db").is_file():
        raise HTTPException(status_code=422, detail="There is no metadata.db in this folder, so it is not a Calibre library.")
    if calibre_job.start(path) is None:
        raise HTTPException(status_code=409, detail="A check is already running.")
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
