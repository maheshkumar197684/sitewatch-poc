"""Optional AI descriptions (Task 14): a separate process that asks a local Ollama vision model
to describe REVIEW/ALERT snapshots and posts the text to the console.

It is a premium add-on and never on the alert path: the console stores and pushes incidents
without it, and a slow, missing or broken model only means "no description". One incident at a
time, in the console's order (ALERT first, newest first, recent only: R44); at most 3 attempts
per incident, counted by the console (so a restarted enricher does not start again from zero).
The service key is never logged.
"""

import base64
import logging
import os
import re
import signal
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import httpx

from sitewatch.logging_utils import redact_url, setup_logging
from sitewatch.text_utils import DESCRIPTION_MAX, clean_text

log = logging.getLogger("sitewatch.enricher")

DEFAULT_MODEL = "qwen3-vl:2b-instruct"  # Apache-2.0 (see README: AI descriptions)
MAX_CHARS = DESCRIPTION_MAX
MAX_SENTENCES = 3
PROMPT = (
    "You are describing a single CCTV snapshot for a security guard. In at most 3 sentences, "
    "say what is visible: people (how many, where, what they are doing), vehicles, and any "
    "open doors or gates. Describe actions and positions only. Do not guess anyone's identity, "
    "name, age, gender, ethnicity or any other appearance-based trait, and do not describe "
    "faces. If you are unsure what something is, say that you are unsure. If nothing of that "
    "kind is visible, say so. Ignore boxes, labels and numbers drawn on the image by the "
    "detector. Plain sentences only, no lists or headings."
)
PUT_RETRIES = 2  # extra tries for the description PUT on a console 5xx / connection error
PUT_RETRY_DELAY_S = 2.0
_THINK = re.compile(r"<think>.*?(</think>|$)", re.IGNORECASE | re.DOTALL)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_MARKUP = re.compile(r"[*#`_]{1,3}")


def clean_description(raw: str) -> str:
    """Model output -> at most 3 sentences and 1000 characters of plain, clean text."""
    text = clean_text(_MARKUP.sub("", _THINK.sub(" ", raw)))
    if not text:
        return ""
    text = " ".join(_SENTENCE_END.split(text)[:MAX_SENTENCES])
    if len(text) > MAX_CHARS:
        cut = text[:MAX_CHARS]
        space = cut.rfind(" ")
        text = (cut[:space] if space > 0 else cut).rstrip()
    return text


@dataclass(frozen=True)
class EnricherSettings:
    console_url: str
    key: str = field(repr=False)
    ollama_url: str = "http://localhost:11434"
    model: str = DEFAULT_MODEL
    timeout_s: float = 120.0
    poll_s: float = 5.0
    retry_backoff_s: float = 60.0  # wait before retrying an incident that failed
    heartbeat_file: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "EnricherSettings":
        env = os.environ if env is None else env
        key = env.get("ENRICHER_KEY", "").strip()
        if not key:
            raise ValueError("ENRICHER_KEY must be set (see .env.example)")
        return cls(
            console_url=env.get("CONSOLE_URL", "").strip().rstrip("/") or "http://localhost:8080",
            key=key,
            ollama_url=env.get("OLLAMA_URL", "").strip().rstrip("/") or "http://localhost:11434",
            model=env.get("OLLAMA_MODEL", "").strip() or DEFAULT_MODEL,
            timeout_s=float(env.get("OLLAMA_TIMEOUT_S", "").strip() or 120),
            heartbeat_file=env.get("ENRICHER_HEARTBEAT_FILE", "").strip()
            or str(Path(tempfile.gettempdir()) / "sitewatch-enricher.alive"),
        )


class Enricher:
    def __init__(
        self,
        settings: EnricherSettings,
        console: httpx.Client,
        ollama: httpx.Client,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self._console = console
        self._ollama = ollama
        self._now = monotonic
        self._sleep = sleep
        self._hdr = {"X-Service-Key": settings.key}
        self._not_before: dict[str, float] = {}  # incident -> retry time after a failure
        self._model_warned = False

    # --- one cycle ----------------------------------------------------------------------
    def run_once(self) -> str | None:
        """Describe at most one incident. Returns its id if one was attempted. Never raises
        for network, model or console errors: they are logged and the loop carries on."""
        try:
            return self._run_once()
        except httpx.HTTPError as exc:
            log.warning("enricher cycle failed: %s", type(exc).__name__)
        except Exception:
            log.exception("enricher cycle failed")
        return None

    def _run_once(self) -> str | None:
        r = self._console.get("/api/v1/enricher/pending", params={"limit": 20}, headers=self._hdr)
        if r.status_code != 200:
            log.warning("console refused the pending list: HTTP %s", r.status_code)
            return None
        now = self._now()
        pending = [str(row["incident_id"]) for row in cast("list[dict[str, Any]]", r.json())]
        # Forget back-offs of incidents that are no longer pending (described, aged out, ...).
        self._not_before = {k: v for k, v in self._not_before.items() if k in pending}
        candidates = [iid for iid in pending if self._not_before.get(iid, 0.0) <= now]
        if not candidates or not self._model_ready():
            return None
        iid = candidates[0]
        claim = self._console.post(f"/api/v1/enricher/incidents/{iid}/attempt", headers=self._hdr)
        if claim.status_code != 200:
            log.info("incident %s not claimable: HTTP %s", iid, claim.status_code)
            return None
        attempt = int(claim.json()["attempt"])
        try:
            self._describe(iid, attempt)
        except httpx.TimeoutException:
            log.warning("incident %s: model timed out (attempt %d of 3)", iid, attempt)
            self._not_before[iid] = self._now() + self.settings.retry_backoff_s
        except Exception as exc:  # any failure (incl. odd response shapes) backs off
            log.warning(
                "incident %s: attempt %d of 3 failed: %s: %s", iid, attempt, type(exc).__name__, exc
            )
            self._not_before[iid] = self._now() + self.settings.retry_backoff_s
        else:
            self._not_before.pop(iid, None)
        return iid

    def _model_ready(self) -> bool:
        """Never spend an incident's attempts while the model is not pulled yet."""
        r = self._ollama.get("/api/tags", timeout=10)
        r.raise_for_status()
        names = {str(m.get("name", "")) for m in cast("list[dict[str, Any]]", r.json()["models"])}
        want = self.settings.model
        ready = want in names or (":" not in want and f"{want}:latest" in names)
        if not ready and not self._model_warned:
            log.warning(
                "model %s is not in Ollama yet; run: docker compose exec ollama ollama pull %s",
                want,
                want,
            )
        self._model_warned = not ready
        return ready

    def _describe(self, iid: str, attempt: int) -> None:
        snap = self._console.get(f"/api/v1/enricher/incidents/{iid}/snapshot", headers=self._hdr)
        snap.raise_for_status()
        started = time.monotonic()
        r = self._ollama.post(
            "/api/generate",
            json={
                "model": self.settings.model,
                "prompt": PROMPT,
                "images": [base64.b64encode(snap.content).decode("ascii")],
                "stream": False,
                "think": False,
                "keep_alive": "30m",
                "options": {"temperature": 0.1, "num_predict": 200},
            },
            timeout=self.settings.timeout_s,
        )
        r.raise_for_status()
        text = clean_description(str(r.json().get("response", "")))
        took = time.monotonic() - started
        if not text:
            raise ValueError("empty description")
        put = self._put_description(iid, text)
        if put.status_code == 409:
            log.info("incident %s already described", iid)
            return
        put.raise_for_status()
        log.info("incident %s described in %.1f s (attempt %d)", iid, took, attempt)

    def _put_description(self, iid: str, text: str) -> httpx.Response:
        """The description is the expensive part: retry the PUT (up to PUT_RETRIES more times,
        short back-off) on a console 5xx or connection error instead of throwing it away."""
        for retry in range(PUT_RETRIES + 1):
            last = retry == PUT_RETRIES
            try:
                put = self._console.put(
                    f"/api/v1/incidents/{iid}/description",
                    json={"text": text, "model": self.settings.model},
                    headers=self._hdr,
                )
            except httpx.TransportError:
                if last:
                    raise
            else:
                if put.status_code < 500 or last:
                    return put
            log.info("incident %s: console unavailable, retrying the description", iid)
            self._sleep(PUT_RETRY_DELAY_S * (retry + 1))
        raise AssertionError("unreachable")

    # --- loop ---------------------------------------------------------------------------
    def run_forever(self, stop: threading.Event) -> None:
        log.info(
            "enricher started: console %s, ollama %s, model %s",
            redact_url(self.settings.console_url),
            redact_url(self.settings.ollama_url),
            self.settings.model,
        )
        while not stop.is_set():
            self._beat()
            if self.run_once() is None:
                stop.wait(self.settings.poll_s)

    def _beat(self) -> None:
        if self.settings.heartbeat_file:
            try:
                Path(self.settings.heartbeat_file).touch()
            except OSError:
                pass


def main() -> None:
    setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no per-request lines
    try:
        settings = EnricherSettings.from_env()
    except ValueError as exc:
        log.error("%s", exc)
        raise SystemExit(2) from None
    stop = threading.Event()

    def _stop(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    with (
        httpx.Client(base_url=settings.console_url, timeout=15) as console,
        httpx.Client(base_url=settings.ollama_url, timeout=settings.timeout_s) as ollama,
    ):
        Enricher(settings, console, ollama).run_forever(stop)
