"""Safe media upload helpers: capped streaming read, magic checks, atomic store."""

import os
import tempfile
from pathlib import Path

from fastapi import HTTPException, Request

from sitewatch.contracts import is_valid_incident_id

SNAPSHOT_MAX = 2 * 1024 * 1024
CLIP_MAX = 25 * 1024 * 1024


def validate_incident_id(incident_id: str) -> str:
    if not is_valid_incident_id(incident_id):
        raise HTTPException(status_code=422, detail="invalid incident id")
    return incident_id


async def read_capped(request: Request, limit: int) -> bytes:
    """Read the body, never buffering more than limit+1 bytes."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail="payload too large")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise HTTPException(status_code=413, detail="payload too large")
    return bytes(buf)


def is_jpeg(data: bytes) -> bool:
    return data[:3] == b"\xff\xd8\xff"


def is_mp4(data: bytes) -> bool:
    return data[4:8] == b"ftyp"


def store_media(
    media_dir: Path,
    site_id: str,
    incident_id: str,
    filename: str,
    data: bytes,
    target_dir: Path | None = None,
) -> Path:
    """Write atomically under media/<site_id>/<incident_id>/ (temp file + os.replace).

    With `target_dir` (an archived incident's folder, built by archive.archive_path), the file
    is written there instead; `media_dir` is then the root it must stay inside (archive_dir)."""
    root = media_dir.resolve()
    target_dir = (target_dir if target_dir is not None else root / site_id / incident_id).resolve()
    if not target_dir.is_relative_to(root) or target_dir == root:
        raise HTTPException(status_code=422, detail="invalid media path")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    fd, tmp = tempfile.mkstemp(dir=target_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return target
