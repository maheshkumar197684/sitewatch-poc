"""Evidence download (Task A5): one incident as a zip to hand to the police or an insurer.

The zip holds ``snapshot.jpg`` and ``clip.mp4`` when they are on disk, ``details.txt`` (a plain
US-English sheet) and ``details.json`` (the same data). Member names are fixed here and never
come from a client or a stored path. Built in memory: the stored media is capped at upload
(2 MB snapshot, 25 MB clip), so one zip stays under about 30 MB.
"""

import dataclasses
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sitewatch.console.db import StoredIncident
from sitewatch.console.media import CLIP_MAX, SNAPSHOT_MAX
from sitewatch.console.timefmt import site_local, us_date, us_time
from sitewatch.contracts import Verdict

FORMAT = "wardline-evidence/1"
# kind -> (member name, sheet label, size cap). The cap is the upload limit: anything larger
# was not stored by the console, so it is left out rather than read into memory.
MEDIA = {
    "snapshot": ("snapshot.jpg", "Snapshot", SNAPSHOT_MAX),
    "clip": ("clip.mp4", "Clip", CLIP_MAX),
}
STATUS_LABEL = {
    "open": "Open",
    "acknowledged": "Acknowledged",
    "escalated": "Escalated",
    "false_alarm": "False alarm",
    "auto_closed": "Auto-closed",
}
# Same wording as the Archive page's History (archive.js ACTION_LABEL).
ACTION_LABEL = {
    "acknowledge": "Acknowledged",
    "escalate": "Escalated",
    "false_alarm": "Marked false alarm",
    "incident created": "Incident created",
    "verdict raised": "Verdict raised",
    "incident reopened": "Incident reopened",
    "archive returned": "Returned from the Archive",
    "ai description added": "AI description added",
}
_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
# Every character str.splitlines() treats as a break, not only \r and \n (Ruling A5-2).
_LINE_BREAKS = re.compile(r"\s*[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+\s*")


def evidence_filename(incident: StoredIncident, timezone: str) -> str:
    """``wardline-<site_id>-<yyyymmdd-hhmm>-<first 8 of id>.zip``, in site-local time of the
    console's first receipt. Only filename-safe characters (it goes in a header)."""
    local = site_local(incident.first_received_at, timezone)
    site = _FILENAME_UNSAFE.sub("-", incident.site_id)
    short = _FILENAME_UNSAFE.sub("-", incident.incident_id[:8])
    return f"wardline-{site}-{local:%Y%m%d-%H%M}-{short}.zip"


def build_evidence_zip(
    incident: StoredIncident,
    site_name: str,
    timezone: str,
    history: list[dict[str, Any]],
    snapshot: Path | None,
    clip: Path | None,
    *,
    missing: Collection[str] = (),
    generated_at: datetime | None = None,
    generated_by: str | None = None,
) -> bytes:
    """The evidence zip. ``snapshot`` / ``clip``: files already checked to be inside the media
    or archive store, or None. ``missing``: kinds the console has a record of but could not
    serve; a path that cannot be read here is reported as missing too. Never fails for absent
    media: the sheet says what is not there."""
    files: dict[str, dict[str, Any]] = {}
    blobs: dict[str, bytes] = {}
    for kind, path in (("snapshot", snapshot), ("clip", clip)):
        name, _label, cap = MEDIA[kind]
        if path is None:
            state = "missing" if kind in missing else "not saved"
            files[kind] = {"included": False, "state": state}
            continue
        try:
            size = path.stat().st_size
            if size > cap:
                files[kind] = {"included": False, "state": "too large", "bytes": size}
                continue
            data = path.read_bytes()
        except OSError:
            files[kind] = {"included": False, "state": "missing"}
            continue
        blobs[name] = data
        files[kind] = {
            "included": True,
            "name": name,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    doc: dict[str, Any] = {
        "format": FORMAT,
        "incident": _incident_json(incident),
        "site": {"site_id": incident.site_id, "name": site_name, "timezone": timezone},
        "files": files,
        "history": [
            {
                "at": _iso(h["at"]),
                "actor": h["actor"],
                "action": h["action"],
                "detail": h.get("detail") or {},
            }
            for h in history
        ],
        "generated_at": _iso(generated_at) if generated_at is not None else None,
        "generated_by": generated_by,
    }
    sheet = _sheet(incident, site_name, timezone, history, files, generated_at, generated_by)

    stamp = (generated_at or incident.first_received_at).astimezone(UTC)
    date_time = (max(stamp.year, 1980), stamp.month, stamp.day, stamp.hour, stamp.minute, 0)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in blobs.items():  # already compressed formats: stored as they are
            _write(zf, name, data, zipfile.ZIP_STORED, date_time)
        _write(zf, "details.txt", sheet.encode("utf-8"), zipfile.ZIP_DEFLATED, date_time)
        body = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
        _write(zf, "details.json", body.encode("utf-8"), zipfile.ZIP_DEFLATED, date_time)
    return buf.getvalue()


def _write(
    zf: zipfile.ZipFile,
    name: str,
    data: bytes,
    compress: int,
    date_time: tuple[int, int, int, int, int, int],
) -> None:
    info = zipfile.ZipInfo(name, date_time=date_time)
    info.compress_type = compress
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


# --- the sheet ---------------------------------------------------------------------------


def _sheet(
    inc: StoredIncident,
    site_name: str,
    tz: str,
    history: list[dict[str, Any]],
    files: dict[str, dict[str, Any]],
    generated_at: datetime | None,
    generated_by: str | None,
) -> str:
    def when(value: datetime | None) -> str:
        return "–" if value is None else _when(value, tz)

    clock = "site clock, demo clock: not real time" if inc.demo_time else "site clock"
    lines = [
        "Wardline incident evidence",
        "",
        "Times are shown in the site's time zone, with the UTC time in parentheses.",
        "",
        f"Incident ID: {inc.incident_id}",
        f"Site: {_one_line(site_name)} ({inc.site_id})",
        f"Site time zone: {tz}",
        f"Camera: {_one_line(inc.camera)}",
        f"Received by the console: {when(inc.first_received_at)}",
        f"Started ({clock}): {when(inc.started_at)}",
    ]
    if inc.ended_at is not None:
        lines.append(f"Ended ({clock}): {when(inc.ended_at)}")
    lines += [
        f"Verdict: {inc.verdict.value}",
        f"Priority: {_one_line(inc.priority)}",
        f"Top score: {inc.top_score:.2f}",
        f"Status: {STATUS_LABEL.get(inc.status, inc.status)}",
    ]
    if inc.handled_at is not None:
        lines.append(f"Handled: {when(inc.handled_at)}")
    lines.append(
        f"Moved to the Archive: {when(inc.archived_at)}"
        if inc.archived_at is not None
        else "Moved to the Archive: no, still on the Alerts page"
    )
    lines += [
        "",
        f"Objects: {_join(inc.labels)}",
        f"Rules: {_join(inc.rule_ids) if inc.rule_ids else 'none (safety bias)'}",
        "Reasons:",
        *([f"  - {_one_line(r)}" for r in inc.reasons] or ["  none recorded"]),
        f"Site event IDs: {_join(inc.frigate_event_ids)}",
        "",
    ]
    if inc.description:
        lines.append("AI description (written by AI; check it against the snapshot and clip):")
        lines += [f"  {line}" for line in inc.description.splitlines() if line.strip()]
    else:
        lines.append("AI description: none")
    lines += ["", "Files:"]
    for kind, (name, label, cap) in MEDIA.items():
        f = files[kind]
        if f["included"]:
            lines.append(
                f"  {label}: included as {name} ({f['bytes']:,} bytes, SHA-256 {f['sha256']})"
            )
        elif f["state"] == "missing":
            lines.append(
                f"  {label}: missing. The console has a record of it, but the file could not "
                "be read when this evidence was made."
            )
        elif f["state"] == "too large":
            lines.append(
                f"  {label}: not included. The file is {f['bytes']:,} bytes, over the "
                f"{cap // (1024 * 1024)} MB limit."
            )
        else:
            lines.append(f"  No {label.lower()} was saved for this incident.")
    lines += ["", "Action history:"]
    if not history:
        lines.append("  No actions recorded.")
    for h in history:
        lines.append(f"  {_when(h['at'], tz)}: {_action_text(h)}, by {_one_line(h['actor'])}")
    if generated_at is not None or generated_by is not None:
        lines.append("")
        made = "Evidence file made"
        if generated_at is not None:
            made += f" {_when(generated_at, tz)}"
        if generated_by:
            made += f" by {_one_line(generated_by)}"
        lines.append(made + ".")
    return "\n".join(lines) + "\n"


def _action_text(entry: dict[str, Any]) -> str:
    action = str(entry.get("action") or "")
    label = ACTION_LABEL.get(action) or action[:1].upper() + action[1:].replace("_", " ")
    d: dict[str, Any] = entry.get("detail") or {}
    bits: list[str] = []
    if action == "incident created" and isinstance(d.get("verdict"), str):
        bits.append(f"verdict {d['verdict']}")
    if isinstance(d.get("reason"), str) and d["reason"]:
        bits.append(d["reason"])
    if isinstance(d.get("note"), str) and d["note"]:
        bits.append(f"note “{d['note']}”")
    if d.get("from") and d.get("to"):
        bits.append(f"{d['from']} → {d['to']}")
    if d.get("old_verdict") and d.get("new_verdict"):
        bits.append(f"{d['old_verdict']} → {d['new_verdict']}")
    return _one_line(f"{label}: {'; '.join(bits)}" if bits else label)


def _incident_json(inc: StoredIncident) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in dataclasses.fields(inc):
        v = getattr(inc, f.name)
        if isinstance(v, datetime):
            v = _iso(v)
        elif isinstance(v, Verdict):
            v = v.value
        out[f.name] = v
    return out


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _when(value: datetime, tz: str) -> str:
    """'12/21/2026 10:42 PM CST (2026-12-22T04:42:00+00:00)'."""
    return f"{us_date(value, tz)} {us_time(value, tz)} ({_iso(value)})"


def _join(values: list[str]) -> str:
    return ", ".join(_one_line(v) for v in values) or "none"


def _one_line(value: str) -> str:
    """Stored text on one sheet line: a line break in a note cannot start a fake line."""
    return _LINE_BREAKS.sub(" ", str(value)).strip()
