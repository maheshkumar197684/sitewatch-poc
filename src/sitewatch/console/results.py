"""Newest scoring report for the /results page (demo-only tooling).

Reads `score-<UTC timestamp>.json` files written by `sitewatch-sim score` from
`<data_dir>/results`. Only regular files with exactly that name pattern are considered
(symlinks and anything else are ignored), the size is capped, and the content must validate
as a `ScoreReport`: a malformed or foreign file yields an error state, never an exception.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from sitewatch.results_model import ScoreReport

_NAME: Final = re.compile(r"^score-\d{8}T\d{6}Z\.json$")
MAX_BYTES: Final = 1_000_000


@dataclass(frozen=True)
class ReportState:
    report: ScoreReport | None = None
    error: str | None = None
    filename: str | None = None


def load_latest_report(results_dir: Path) -> ReportState:
    try:
        with os.scandir(results_dir) as it:
            names = sorted(
                (
                    e.name
                    for e in it
                    if _NAME.match(e.name)
                    and not e.is_symlink()
                    and e.is_file(follow_symlinks=False)
                ),
                reverse=True,
            )
    except OSError:
        return ReportState()
    if not names:
        return ReportState()
    name = names[0]
    path = results_dir / name
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("too large")
        return ReportState(report=ScoreReport.model_validate_json(raw), filename=name)
    except (OSError, ValueError, ValidationError):
        return ReportState(
            error="The newest report file could not be read as a scoring report.", filename=name
        )
