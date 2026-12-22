import base64
import logging

import httpx
import pytest

from sitewatch.enricher.app import (
    MAX_CHARS,
    PROMPT,
    Enricher,
    EnricherSettings,
    clean_description,
)
from tests.enricher.conftest import ENRICHER_KEY, JPEG, MODEL, FakeConsole, FakeOllama


def make(
    settings: EnricherSettings, console: FakeConsole, ollama: FakeOllama, now: list[float] | None
) -> Enricher:
    clock = (lambda: now[0]) if now is not None else (lambda: 0.0)
    return Enricher(settings, console=console.client, ollama=ollama.client(), monotonic=clock)


def drain(enricher: Enricher, limit: int = 20) -> list[str]:
    done: list[str] = []
    for _ in range(limit):
        iid = enricher.run_once()
        if iid is None:
            break
        done.append(iid)
    return done


def test_prompt_forbids_identity_guessing() -> None:
    p = PROMPT.lower()
    assert "do not" in p and "identity" in p
    for word in ("age", "ethnicity", "face", "3 sentences", "door", "gate", "vehicle", "unsure"):
        assert word in p, word


def test_enricher_describes_oldest_first_and_posts_to_console(
    fake_console: FakeConsole, fake_ollama: FakeOllama, enricher_settings: EnricherSettings
) -> None:
    fake_console.add("newer", "ALERT", minute=30)
    fake_console.add("older", "REVIEW", minute=5)
    enricher = make(enricher_settings, fake_console, fake_ollama, None)
    assert drain(enricher) == ["older", "newer"]
    first = fake_ollama.calls[0]
    assert first["model"] == MODEL and first["prompt"] == PROMPT and first["stream"] is False
    assert base64.b64decode(first["images"][0]) == JPEG + b"older"
    assert fake_console.description("older") == (
        "One person walks along the fence. The gate is open. Nothing else moves."
    )
    audit = [e for e in fake_console.repo.list_audit() if e["action"] == "ai description added"]
    assert {e["detail"]["model"] for e in audit} == {MODEL}


def test_enricher_skips_dismissed_and_already_described(
    fake_console: FakeConsole, fake_ollama: FakeOllama, enricher_settings: EnricherSettings
) -> None:
    fake_console.add("dismissed", "DISMISSED", minute=1)
    fake_console.add("described", "ALERT", minute=2)
    fake_console.add("no-snapshot", "ALERT", snapshot=False, minute=3)
    fake_console.add("todo", "REVIEW", minute=4)
    r = fake_console.client.put(
        "/api/v1/incidents/described/description",
        json={"text": "Already there.", "model": "other"},
        headers={"X-Service-Key": ENRICHER_KEY},
    )
    assert r.status_code == 200
    enricher = make(enricher_settings, fake_console, fake_ollama, None)
    assert drain(enricher) == ["todo"]
    assert len(fake_ollama.calls) == 1
    assert fake_console.description("dismissed") is None
    assert fake_console.description("described") == "Already there."


def test_enricher_timeout_does_not_crash_and_retries_max_3(
    fake_console: FakeConsole,
    slow_ollama: FakeOllama,
    enricher_settings: EnricherSettings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_console.add("slow", "ALERT")
    caplog.set_level(logging.DEBUG)
    now = [0.0]
    enricher = make(enricher_settings, fake_console, slow_ollama, now)
    for _ in range(10):
        enricher.run_once()  # never raises
        now[0] += 1000
    assert len(slow_ollama.calls) == 3
    # The count lives in the console, so a restarted enricher does not try again.
    again = make(enricher_settings, fake_console, slow_ollama, now)
    for _ in range(3):
        assert again.run_once() is None
    assert len(slow_ollama.calls) == 3
    assert fake_console.description("slow") is None
    assert "timed out" in caplog.text
    assert ENRICHER_KEY not in caplog.text


def test_failed_incident_backs_off_and_does_not_block_others(
    fake_console: FakeConsole, enricher_settings: EnricherSettings
) -> None:
    def respond(body: dict[str, object]) -> httpx.Response:
        image = base64.b64decode(str(body["images"][0]))  # type: ignore[index]
        if image.endswith(b"bad"):
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json={"response": "A car is parked."})

    ollama = FakeOllama(respond)
    fake_console.add("bad", "ALERT", minute=1)
    fake_console.add("good", "ALERT", minute=2)
    now = [0.0]
    settings = EnricherSettings(**{**enricher_settings.__dict__, "retry_backoff_s": 60.0})
    enricher = make(settings, fake_console, ollama, now)
    assert enricher.run_once() == "bad"
    assert enricher.run_once() == "good"  # "bad" is backing off
    assert enricher.run_once() is None
    assert fake_console.description("good") == "A car is parked."
    now[0] += 61
    assert enricher.run_once() == "bad"
    assert len(ollama.calls) == 3


def test_missing_model_does_not_spend_attempts(
    fake_console: FakeConsole, fake_ollama: FakeOllama, enricher_settings: EnricherSettings
) -> None:
    fake_console.add("inc-1")
    fake_ollama.models = ["something-else:1b"]
    enricher = make(enricher_settings, fake_console, fake_ollama, None)
    for _ in range(5):
        assert enricher.run_once() is None
    assert fake_ollama.calls == []
    fake_ollama.models = [f"{MODEL}"]
    assert enricher.run_once() == "inc-1"


def test_console_down_does_not_crash(
    fake_ollama: FakeOllama, enricher_settings: EnricherSettings
) -> None:
    def down(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    console = httpx.Client(base_url="http://console", transport=httpx.MockTransport(down))
    enricher = Enricher(enricher_settings, console=console, ollama=fake_ollama.client())
    assert enricher.run_once() is None


def test_bad_key_is_reported_not_raised(
    fake_console: FakeConsole,
    fake_ollama: FakeOllama,
    enricher_settings: EnricherSettings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_console.add("inc-1")
    settings = EnricherSettings(**{**enricher_settings.__dict__, "key": "wrong-key-value"})
    enricher = make(settings, fake_console, fake_ollama, None)
    assert enricher.run_once() is None
    assert "401" in caplog.text and "wrong-key-value" not in caplog.text


def test_clean_description() -> None:
    assert clean_description("  One.  Two!\nThree? Four. Five.") == "One. Two! Three?"
    assert clean_description("<think>hmm, the person</think>A van at the gate.") == (
        "A van at the gate."
    )
    assert clean_description("Bad\x00 chars\x1b here\u200b.") == "Bad chars here."
    long = clean_description("word " * 400)
    assert len(long) <= MAX_CHARS and not long.endswith(" ")
    assert clean_description("   ") == ""
    assert clean_description("No full stop at the end") == "No full stop at the end"


def test_settings_from_env_defaults_and_repr_hides_key() -> None:
    s = EnricherSettings.from_env({"ENRICHER_KEY": "secret-value-123"})
    assert s.console_url == "http://localhost:8080"
    assert s.ollama_url == "http://localhost:11434"
    assert s.model == "qwen3-vl:2b-instruct" and s.timeout_s == 120.0
    assert "secret-value-123" not in repr(s)
    with pytest.raises(ValueError, match="ENRICHER_KEY"):
        EnricherSettings.from_env({})
