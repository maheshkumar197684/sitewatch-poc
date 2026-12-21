"""Safe media upload helpers: capped streaming read, magic checks, atomic store."""

import os
import re
import tempfile
from pathlib import Path

from fastapi import HTTPException, Request

INCIDENT_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
SNAPSHOT_MAX = 2 * 1024 * 1024
CLIP_MAX = 25 * 1024 * 1024


def validate_incident_id(incident_id: str) -> str:
    if incident_id in (".", "..") or not INCIDENT_ID_RE.match(incident_id):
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


def store_media(media_dir: Path, incident_id: str, filename: str, data: bytes) -> Path:
    """Write atomically (temp file + os.replace); re-upload replaces."""
    target_dir = media_dir / incident_id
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
