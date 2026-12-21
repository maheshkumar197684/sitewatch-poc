# SiteWatch AI CCTV Monitoring PoC Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a demo-ready, product-grade PoC. Frigate detects objects at each "site". A Python site-agent turns detections into ALERT / REVIEW / DISMISSED incidents using per-site-type rules. A central guard console shows a live multi-site incident queue, guard actions, an audit trail, and "motion triggers vs alerts" numbers. Recorded footage plays as fake cameras, with ground-truth scoring.

**Architecture:** Docker Compose on the Windows laptop runs Mosquitto, MediaMTX (fake RTSP cameras), Frigate (CPU detector), `site-agent` and `console`, with optional Ollama. One Python package, `sitewatch`, provides the agent, console, simulator and enricher entrypoints, built into one multi-arch image. Site → central traffic is HTTPS-style REST through a SQLite outbox. Central never calls into a site.

**Tech Stack:** Python 3.12, uv, Pydantic v2, FastAPI + Uvicorn, sse-starlette, Jinja2 + htmx (vendored, no CDN), paho-mqtt 2.x, httpx, PyYAML, watchfiles, argon2-cffi, itsdangerous, stdlib sqlite3; pytest, pytest-playwright, ruff, pyright. Frigate (stable release pinned at Task 1), eclipse-mosquitto 2, bluenviron/mediamtx, ffmpeg, Ollama (optional).

**Spec:** `docs/superpowers/specs/2026-12-21-ai-cctv-monitoring-poc-design.md`. Read it before any task.

## Global Constraints

- Code lives in `C:\Users\User\Documents\poc`. Runtime data lives in `C:\cctv-data` (`SITEWATCH_DATA_DIR`). Nothing goes in OneDrive.
- No face recognition, no licence-plate recognition, no biometrics. Frigate `audio.enabled: false` and recordings carry no audio track.
- No Ultralytics or any AGPL/GPL dependency in shipped code. Every dependency must allow commercial use (check its licence when adding it).
- Secrets only in the git-ignored `.env`. `.env.example` documents every variable. RTSP URLs with credentials are never logged (use `redact_url`).
- Images build for `linux/amd64` and `linux/arm64`. Containers run as non-root where the image allows it. Image tags are pinned (no `latest`).
- Only the console (`127.0.0.1:8080`) and Frigate's authenticated UI (`127.0.0.1:8971`) are published, and only on localhost. Mosquitto, MediaMTX and Frigate's port 5000 stay on the Docker network.
- Verdicts are `DISMISSED < REVIEW < ALERT`. A **person** detected during the site's monitored hours is never DISMISSED unless an allow rule covers it. Review threshold `REVIEW_MIN_SCORE = 0.5`.
- Verdicts only go up, never down, both in the agent and in the console.
- Incident grouping window: 60 s per camera. Motion re-arm window: 30 s. Heartbeat every 30 s, site offline after 90 s without one. Object stale (no update) after 300 s → treated as ended.
- Retention defaults: recordings 3 days, snapshots 14 days.
- All times are stored as UTC-aware datetimes. Schedules are evaluated in the site's IANA time zone.
- Demo time is visibly labelled "DEMO TIME" wherever it is in effect.
- Detection runs at most 4 streams on the laptop, at 5 fps detect, 640×360 detect resolution.

## Review Focus

1. **Overnight schedules and DST.** A window like 18:00–06:00 must be active at 02:00 on the next day, including on the nights the clocks change (America/Chicago, 2026-03-08 and 2026-11-01). Test in Task 3.
2. **A camera or Frigate dies mid-object (no `end` message).** The incident must close after 300 s stale, and the camera must show offline. It must not stay "open" forever. Test in Task 6.
3. **Unknown or malformed Frigate payloads** (missing `current_zones`, `null` scores, extra fields from a newer Frigate). Log and skip; the agent must not crash. Test in Task 4.
4. **Duplicate or out-of-order deliveries to central** (a retry after central already stored the message). An older `seq` must never overwrite a newer one or lower a verdict. Tests in Tasks 8 and 9.
5. **A typo in a rules file during the live demo.** Keep the last valid config running, report `config_error` in the heartbeat, show it in the console, and don't crash. Test in Task 10.

---

## File Structure

```
poc/
  pyproject.toml  uv.lock  .gitignore  .env.example  README.md
  docker-compose.yml  Dockerfile
  config/
    mosquitto/mosquitto.conf
    frigate/demo.yml  frigate/live.yml
    sites/*.yaml                      # one file per site
    rules/templates/{warehouse,construction,retail,care}.yaml
    console/sites.yaml                # site registry + API key hashes
  src/sitewatch/
    contracts.py                      # wire models shared by agent + console
    logging_utils.py                  # redact_url, logging setup
    clock.py                          # Clock, SystemClock, DemoClock
    site_agent/
      config.py                       # Schedule, Rule, SiteConfig, load_sites
      frigate_adapter.py              # Frigate MQTT payload → internal types
      rules.py                        # ObjectState, Evaluation, evaluate()
      incidents.py                    # IncidentTracker
      motion.py                       # MotionTriggerCounter
      outbox.py                       # Outbox (SQLite), Forwarder
      central_client.py               # CentralClient (httpx)
      frigate_api.py                  # snapshot / clip fetch
      app.py                          # wiring, MQTT loop, hot reload, heartbeats
    console/
      db.py                           # schema + Repository
      auth.py                         # operator login, site key check
      ingest.py                       # /api/v1/ingest/* routes
      operator_api.py                 # /api/v1/* operator routes + SSE
      web.py                          # HTML pages
      app.py                          # create_app()
      templates/*.html  static/{css,js,vendor}/
    sim/
      prepare.py  run.py  score.py    # clip prep, RTSP playback, scoring
    enricher/app.py                   # Ollama description worker
  simulator/
    mediamtx.yml
    footage/manifest.yaml  footage/labels/*.yaml
  tests/  (mirrors src/sitewatch; fixtures/frigate/*.json)
  docs/demo-runbook.md
```

---

### Task 1: Development environment

**Files:** none (machine setup). Records versions in `README.md` in Task 2.

**Interfaces:** Produces the tools every later task assumes: `docker`, `docker compose`, `uv`, Python 3.12 via uv, `ffmpeg`, `git`.

- [ ] **Step 1:** Install WSL2 (`wsl --install --no-distribution`) and reboot. *Needs admin and a reboot; ask the user first.*
- [ ] **Step 2:** Install Docker Desktop (`winget install -e --id Docker.DockerDesktop`) with the WSL2 backend. Set the Docker Desktop resource limit to 4 CPUs / 8 GB.
- [ ] **Step 3:** Install uv (`winget install -e --id astral-sh.uv`), then `uv python install 3.12`. Install ffmpeg (`winget install -e --id Gyan.FFmpeg`).
- [ ] **Step 4:** Create `C:\cctv-data\{frigate,media,db,clips,results,outbox}`.
- [ ] **Step 5:** Verify:
  Run: `docker run --rm hello-world; docker compose version; uv --version; uv run --python 3.12 python -V; ffmpeg -version`
  Expected: all succeed, Python reports 3.12.x.
- [ ] **Step 6:** Look up the current stable Frigate release (GitHub releases page) and check that its MQTT `frigate/events` schema matches Task 4's fixtures. Record the exact image tag for Task 11.

### Task 2: Project skeleton, wire contracts, clock and redaction

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `README.md`, `src/sitewatch/__init__.py`, `src/sitewatch/contracts.py`, `src/sitewatch/clock.py`, `src/sitewatch/logging_utils.py`
- Test: `tests/test_contracts.py`, `tests/test_clock.py`, `tests/test_logging_utils.py`

**Interfaces:**
- Produces (`contracts.py`):
  - `class Verdict(StrEnum)`: `DISMISSED`, `REVIEW`, `ALERT`; `Verdict.rank -> int` (0, 1, 2); `def max_verdict(a: Verdict, b: Verdict) -> Verdict`
  - `Priority = Literal["low", "medium", "high"]`
  - `class IncidentUpsert(BaseModel)`: `incident_id: str`, `site_id: str`, `camera: str`, `seq: int`, `verdict: Verdict`, `priority: Priority`, `labels: list[str]`, `top_score: float`, `rule_ids: list[str]`, `reasons: list[str]`, `frigate_event_ids: list[str]`, `started_at: datetime`, `updated_at: datetime`, `ended_at: datetime | None`, `condition_met_at: datetime | None`, `demo_time: bool`
  - `class Heartbeat(BaseModel)`: `site_id: str`, `sent_at: datetime`, `cameras: dict[str, Literal["online", "offline"]]`, `config_version: str`, `config_error: str | None`
  - `class MotionTriggerBatch(BaseModel)`: `site_id: str`, `camera: str`, `trigger_times: list[datetime]`
  - All datetime fields reject naive datetimes (field validator).
- Produces (`clock.py`): `class Clock(Protocol): def now(self) -> datetime` (UTC-aware); `SystemClock`; `DemoClock(site_tz: ZoneInfo, site_local_start: time, real: Clock = SystemClock())`. Its `now()` returns a UTC instant whose site-local time began at `site_local_start` when the clock was created and advances in real time. It also has `is_demo: bool`.
- Produces (`logging_utils.py`): `def redact_url(text: str) -> str` (replaces `user:pass@` in any `rtsp://` or `http(s)://` URL with `***:***@`); `def setup_logging(level: str) -> None`, whose formatter applies `redact_url` to every message.

- [ ] **Step 1:** Create `pyproject.toml` (project `sitewatch`, `requires-python = ">=3.12,<3.13"`, src layout). Dependencies are as in Tech Stack. Dev dependencies: pytest, pytest-playwright, ruff, pyright. Scripts: `sitewatch-agent`, `sitewatch-console`, `sitewatch-sim`, `sitewatch-enricher`, `sitewatch` (admin CLI). Ruff and pyright (strict for `src/`) are configured there. Create `.gitignore` (`.env`, `.venv/`, `__pycache__/`, `*.db`, `/data/`, Playwright artefacts). Run `git init`. *Git identity is not set on this machine; ask the user for the name and email to use, set them repo-locally.*
- [ ] **Step 2: Write the failing tests**

```python
def test_verdict_order():
    assert max_verdict(Verdict.REVIEW, Verdict.ALERT) is Verdict.ALERT
    assert max_verdict(Verdict.REVIEW, Verdict.DISMISSED) is Verdict.REVIEW
    assert [v.rank for v in (Verdict.DISMISSED, Verdict.REVIEW, Verdict.ALERT)] == [0, 1, 2]


def test_incident_upsert_rejects_naive_datetime():
    with pytest.raises(ValidationError):
        IncidentUpsert(**valid_incident_kwargs(started_at=datetime(2026, 12, 21, 23, 0)))


def test_incident_upsert_json_round_trip():
    inc = IncidentUpsert(**valid_incident_kwargs())
    assert IncidentUpsert.model_validate_json(inc.model_dump_json()) == inc


def test_demo_clock_starts_at_requested_site_time():
    real = FakeClock(datetime(2026, 12, 21, 15, 0, tzinfo=UTC))
    c = DemoClock(ZoneInfo("America/Chicago"), time(23, 0), real=real)
    assert c.now().astimezone(ZoneInfo("America/Chicago")).time() == time(23, 0)
    real.advance(seconds=90)
    assert c.now().astimezone(ZoneInfo("America/Chicago")).time() == time(23, 1, 30)
    assert c.is_demo


def test_redact_url_hides_credentials():
    assert redact_url("rtsp://admin:s3cret@10.0.0.5:554/s1") == "rtsp://***:***@10.0.0.5:554/s1"
    assert redact_url("no url here") == "no url here"
```

- [ ] **Step 3:** Run `uv run pytest tests/test_contracts.py tests/test_clock.py tests/test_logging_utils.py -v`. Expected: FAIL (import errors).
- [ ] **Step 4:** Implement `contracts.py`, `clock.py` and `logging_utils.py` to the interfaces above. `FakeClock` goes in `tests/conftest.py` with `advance(seconds: float)`.
- [ ] **Step 5:** Run the same tests, plus `uv run ruff check . && uv run pyright`. Expected: PASS, no lint or type errors.
- [ ] **Step 6:** Commit: `git add -A; git commit -m "chore: project skeleton, wire contracts, clock, url redaction"`.

### Task 3: Site config, schedules and rule templates

**Files:**
- Create: `src/sitewatch/site_agent/config.py`, `config/rules/templates/{warehouse,construction,retail,care}.yaml`, `config/sites/{warehouse-a,construction-b,retail-c,care-d}.yaml`
- Test: `tests/site_agent/test_config.py`

**Interfaces:**
- Produces:
  - `class TimeWindow(BaseModel)`: `days: set[Literal["mon","tue","wed","thu","fri","sat","sun"]]` (default all), `start: time`, `end: time`. When `start > end` the window is overnight, and it belongs to the day it starts on.
  - `class Schedule(BaseModel)`: `windows: list[TimeWindow]`; `def is_active(self, local_dt: datetime) -> bool`.
  - `class Rule(BaseModel)`: `id: str`, `description: str`, `kind: Literal["alert", "allow"] = "alert"`, `cameras: list[str] | None = None`, `zones: list[str] | None = None` (None = any zone or none; an empty list is invalid), `objects: list[str]`, `schedule: Schedule | None = None` (None = the site's `monitoring_schedule`), `min_score: float = 0.7`, `min_duration_s: int = 0`, `verdict_on_match: Literal["ALERT", "REVIEW"] = "ALERT"`, `priority: Priority = "high"`.
  - `class CameraConfig(BaseModel)`: `name: str`, `zones: list[str]`.
  - `class SiteConfig(BaseModel)`: `site_id: str`, `name: str`, `site_type: Literal["warehouse","construction","retail","care"]`, `timezone: str` (validated with `ZoneInfo`), `monitoring_schedule: Schedule`, `cameras: list[CameraConfig]`, `rules: list[Rule]` (resolved), `config_version: str` (sha256 of the source files, first 12 hex chars). Property `tz -> ZoneInfo`.
  - `def load_sites(sites_dir: Path, templates_dir: Path) -> dict[str, SiteConfig]`. A site YAML has `template:` (a site type), `overrides: {rule_id: {field: value}}`, `extra_rules: [Rule]`, and `disabled_rules: [rule_id]`. Validation: rule cameras and zones must exist in the site's cameras. Raises `ConfigError(path, message)` on any problem.
- Template content, from spec §8.1 (ids are fixed, because tests and the console reference them):
  - warehouse: `WH-01` after-hours person, any zone; `WH-02` car/truck in `loading_dock`; `WH-03` person in `door` zone, `min_duration_s: 60`.
  - construction: `CON-01` person in `perimeter` or `equipment_yard`, `min_duration_s: 5`; `CON-02` car/truck in `equipment_yard`.
  - retail: `RET-01` person anywhere (inside camera) after close; `RET-02` person in `entrance`, `min_duration_s: 120`.
  - care: `CARE-01` person in `exit_door`, night schedule 21:00–07:00.
  - Each demo site: `monitoring_schedule` 18:00–06:00 daily. Time zones: warehouse-a `America/Chicago`, construction-b `America/Denver`, retail-c `America/New_York`, care-d `America/Los_Angeles`.

- [ ] **Step 1: Write the failing tests**

```python
CHI = ZoneInfo("America/Chicago")
NIGHT = Schedule(windows=[TimeWindow(start=time(18), end=time(6))])


@pytest.mark.parametrize(
    "local,expected",
    [
        (datetime(2026, 12, 21, 23, 0, tzinfo=CHI), True),
        (datetime(2026, 12, 22, 2, 0, tzinfo=CHI), True),
        (datetime(2026, 12, 22, 6, 0, tzinfo=CHI), False),
        (datetime(2026, 12, 22, 12, 0, tzinfo=CHI), False),
        (datetime(2026, 3, 8, 3, 30, tzinfo=CHI), True),  # spring-forward night
        (datetime(2026, 11, 1, 1, 30, tzinfo=CHI, fold=1), True),  # fall-back repeated hour
    ],
)
def test_overnight_schedule(local, expected):
    assert NIGHT.is_active(local) is expected


def test_overnight_window_belongs_to_start_day():
    fri_night = Schedule(windows=[TimeWindow(days={"fri"}, start=time(22), end=time(4))])
    assert fri_night.is_active(datetime(2026, 12, 26, 2, 0, tzinfo=CHI))  # Sat 02:00
    assert not fri_night.is_active(datetime(2026, 12, 27, 2, 0, tzinfo=CHI))  # Sun 02:00


def test_load_sites_resolves_template_and_overrides(tmp_path):
    sites = load_sites(
        write_demo_config(tmp_path, overrides={"CON-01": {"min_duration_s": 10}}), TEMPLATES
    )
    rule = next(r for r in sites["construction-b"].rules if r.id == "CON-01")
    assert rule.min_duration_s == 10 and rule.zones == ["perimeter", "equipment_yard"]


def test_rule_zone_must_exist_on_camera(tmp_path):
    with pytest.raises(ConfigError, match="unknown zone 'roof'"):
        load_sites(write_demo_config(tmp_path, extra_zone_in_rule="roof"), TEMPLATES)


def test_invalid_timezone_rejected(tmp_path):
    with pytest.raises(ConfigError, match="timezone"):
        load_sites(write_demo_config(tmp_path, timezone="Mars/Olympus"), TEMPLATES)


def test_repo_demo_config_loads():
    sites = load_sites(Path("config/sites"), Path("config/rules/templates"))
    assert set(sites) == {"warehouse-a", "construction-b", "retail-c", "care-d"}
```

- [ ] **Step 2:** Run `uv run pytest tests/site_agent/test_config.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `config.py`. Write the template and site YAML files with the values above. Camera names: `wh_dock`, `con_yard`, `ret_entrance`, `care_exit`. Zones: `loading_dock`, `door`; `perimeter`, `equipment_yard`; `entrance`, `inside`; `exit_door`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(agent): site config, overnight schedules, rule templates`.

### Task 4: Frigate adapter

**Files:**
- Create: `src/sitewatch/site_agent/frigate_adapter.py`, `tests/fixtures/frigate/{event_new_person.json, event_update_person_zone.json, event_end_person.json, event_new_bird.json, event_missing_zones.json, event_future_fields.json}`
- Test: `tests/site_agent/test_frigate_adapter.py`

**Interfaces:**
- Produces:
  - `class FrigateObjectUpdate(BaseModel)`: `type: Literal["new", "update", "end"]`, `event_id: str`, `camera: str`, `label: str`, `score: float`, `top_score: float`, `current_zones: list[str]`, `false_positive: bool`, `start_time: datetime`, `end_time: datetime | None`, `has_snapshot: bool`, `has_clip: bool`. Frigate's epoch floats are converted to UTC datetimes. Missing or null `current_zones` → `[]`. Null `score` falls back to `top_score`, then to `0.0`. Extra fields are ignored.
  - `def parse_event_message(payload: bytes) -> FrigateObjectUpdate | None`. Reads `after`. Returns None (and logs a warning) on invalid JSON or missing required keys (`id`, `camera`, `label`, `start_time`). Never raises.
  - `class MotionSignal(NamedTuple)`: `camera: str`, `active: bool`
  - `def parse_motion(topic: str, payload: bytes) -> MotionSignal | None` for topic `frigate/<camera>/motion`, payload `ON`/`OFF`.
  - `def parse_camera_fps(stats_payload: bytes) -> dict[str, float]` from `frigate/stats` (`cameras.<name>.camera_fps`). Returns `{}` on bad input.
- Fixtures: build them from the pinned Frigate version's documented MQTT schema. If Frigate is reachable after Task 11, replace them with captured real messages (`mosquitto_sub -t 'frigate/#' -v`).

- [ ] **Step 1: Write the failing tests**

```python
def test_parses_new_person():
    u = parse_event_message(fixture("event_new_person.json"))
    assert (u.type, u.camera, u.label) == ("new", "con_yard", "person")
    assert u.start_time.tzinfo is not None and 0 <= u.top_score <= 1


def test_update_carries_zones():
    assert parse_event_message(fixture("event_update_person_zone.json")).current_zones == [
        "equipment_yard"
    ]


def test_missing_zones_and_null_score_tolerated():
    u = parse_event_message(fixture("event_missing_zones.json"))
    assert u.current_zones == [] and u.score == u.top_score


def test_future_fields_ignored():
    assert parse_event_message(fixture("event_future_fields.json")) is not None


@pytest.mark.parametrize("payload", [b"", b"not json", b'{"after": {}}', b'{"type":"new"}', b"[]"])
def test_garbage_returns_none(payload, caplog):
    assert parse_event_message(payload) is None
    assert "skipping" in caplog.text.lower()


def test_parse_motion():
    assert parse_motion("frigate/wh_dock/motion", b"ON") == MotionSignal("wh_dock", True)
    assert parse_motion("frigate/wh_dock/motion", b"weird") is None
    assert parse_motion("frigate/events", b"ON") is None
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement the adapter. Frigate-specific knowledge lives only in this file (and `frigate_api.py`).
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(agent): Frigate MQTT adapter with defensive parsing`.

### Task 5: Rules engine

**Files:**
- Create: `src/sitewatch/site_agent/rules.py`
- Test: `tests/site_agent/test_rules.py`

**Interfaces:**
- Consumes: `SiteConfig`, `Rule`, `Schedule` (Task 3); `Verdict`, `Priority` (Task 2).
- Produces:
  - `@dataclass class ObjectState`: `event_id: str`, `camera: str`, `label: str`, `top_score: float`, `false_positive: bool`, `current_zones: frozenset[str]`, `zone_entered_at: dict[str, datetime]`, `first_seen: datetime`, `last_seen: datetime`, `ended: bool`
  - `@dataclass(frozen=True) class Evaluation`: `verdict: Verdict`, `priority: Priority`, `rule_ids: tuple[str, ...]`, `reasons: tuple[str, ...]`
  - `REVIEW_MIN_SCORE: Final = 0.5`
  - `def evaluate(state: ObjectState, site: SiteConfig, now: datetime) -> Evaluation`
- Algorithm (this is the spec's core promise, so it is pinned here). `local = now.astimezone(site.tz)`. A rule is *in scope* when its camera matches (or it has no cameras), `state.label in rule.objects`, its zones intersect `current_zones` (or it has no zones), and its schedule (or the site's `monitoring_schedule`) is active at `local`. Duration: for a rule with zones, the longest `now - zone_entered_at[z]` over its zones in `current_zones`; otherwise `now - first_seen`.
  1. If any in-scope `allow` rule exists → DISMISSED, priority low, reason `"allowed by <id>"`.
  2. For each in-scope `alert` rule with `top_score >= min_score` and `duration >= min_duration_s` → candidate (`verdict_on_match`, `priority`), reason `"<id>: <description>"`.
  3. For each in-scope `alert` rule not met, where the label is `person` and `top_score >= REVIEW_MIN_SCORE` → candidate REVIEW, medium, reason `"<id> not yet met (score 0.62 < 0.70)"` or `"(present 3 s < 5 s)"`.
  4. If there are no candidates, the label is `person`, the site schedule is active, and `top_score >= REVIEW_MIN_SCORE` → REVIEW, medium, reason `"person, no matching rule"`.
  5. Candidates exist → the highest verdict wins (ties: highest priority). `rule_ids` and `reasons` list all candidates.
  6. Otherwise DISMISSED, low, with the first applicable reason: `"outside monitoring schedule"`, `"<label> not monitored"`, `"score <s> below <min>"`.
  - `false_positive=True` objects only produce REVIEW via steps 3–4 (person) and are otherwise DISMISSED `"unconfirmed detection"`.

- [ ] **Step 1: Write the failing tests** (use the `construction-b` site from Task 3; `now` at 23:00 Denver unless stated)

```python
def test_person_in_yard_long_enough_alerts():
    e = evaluate(person(zones={"equipment_yard"}, score=0.91, in_zone_s=12), SITE, NIGHT)
    assert e.verdict is Verdict.ALERT and e.rule_ids == ("CON-01",) and e.priority == "high"


def test_person_not_long_enough_is_review_not_dismissed():
    e = evaluate(person(zones={"equipment_yard"}, score=0.91, in_zone_s=2), SITE, NIGHT)
    assert e.verdict is Verdict.REVIEW and "2 s < 5 s" in e.reasons[0]


def test_low_score_person_is_review():
    assert (
        evaluate(person(zones={"perimeter"}, score=0.62, in_zone_s=30), SITE, NIGHT).verdict
        is Verdict.REVIEW
    )


def test_person_with_no_matching_rule_during_monitoring_is_review():
    e = evaluate(person(zones=set(), score=0.9, in_zone_s=0), SITE, NIGHT)
    assert e.verdict is Verdict.REVIEW and e.reasons == ("person, no matching rule",)


def test_person_in_daytime_is_dismissed_with_reason():
    e = evaluate(person(zones={"perimeter"}, score=0.95, in_zone_s=60), SITE, DAY_NOON)
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("outside monitoring schedule",)


def test_bird_is_dismissed():
    e = evaluate(obj("bird", score=0.8), SITE, NIGHT)
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("bird not monitored",)


def test_allow_rule_suppresses_person():
    site = with_rules(SITE, allow_rule("SHIFT-1", zones=["perimeter"]))
    e = evaluate(person(zones={"perimeter"}, score=0.95, in_zone_s=60), site, NIGHT)
    assert e.verdict is Verdict.DISMISSED and e.reasons == ("allowed by SHIFT-1",)


def test_highest_verdict_wins_and_all_rules_listed():
    site = with_rules(SITE, review_rule("CON-R", zones=["perimeter"]))
    e = evaluate(person(zones={"perimeter"}, score=0.95, in_zone_s=60), site, NIGHT)
    assert e.verdict is Verdict.ALERT and set(e.rule_ids) == {"CON-01", "CON-R"}


def test_unconfirmed_person_is_review_never_alert():
    e = evaluate(
        person(zones={"perimeter"}, score=0.9, in_zone_s=60, false_positive=True), SITE, NIGHT
    )
    assert e.verdict is Verdict.REVIEW
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement `evaluate` per the algorithm. Test helpers (`person`, `obj`, `with_rules`, `allow_rule`, `review_rule`, `NIGHT`, `DAY_NOON`) go in `tests/site_agent/conftest.py`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(agent): rules engine with never-drop-a-person safety bias`.

### Task 6: Incident tracker and motion counter

**Files:**
- Create: `src/sitewatch/site_agent/incidents.py`, `src/sitewatch/site_agent/motion.py`
- Test: `tests/site_agent/test_incidents.py`, `tests/site_agent/test_motion.py`

**Interfaces:**
- Consumes: `FrigateObjectUpdate` (Task 4), `evaluate`, `ObjectState` (Task 5), `IncidentUpsert` (Task 2), `Clock`.
- Produces:
  - `class IncidentTracker`:
    - `__init__(self, site: SiteConfig, clock: Clock, grouping_window_s: int = 60, stale_after_s: int = 300)`
    - `def on_object(self, u: FrigateObjectUpdate) -> list[IncidentUpsert]`: updates `ObjectState` (sets `zone_entered_at[z]` the first time `z` appears, keeps it while `z` stays in `current_zones`, deletes it when `z` leaves), re-evaluates, and returns upserts for changed incidents only.
    - `def tick(self) -> list[IncidentUpsert]`: re-evaluates live objects (so duration thresholds fire without a new Frigate message), marks objects stale after 300 s with no update as ended, and closes incidents whose objects have all ended and that had no activity for 60 s (`ended_at` = last activity).
    - `def update_site(self, site: SiteConfig) -> None` (hot reload; existing verdicts are kept).
  - Incident rules: an object joins the open incident on the same camera if that incident's last activity is within 60 s; otherwise it starts a new incident (`incident_id` = uuid4). Incident verdict = `max_verdict(previous, max over its objects)`. It never goes down. `seq` starts at 1 and increments on every emitted change. A change is: verdict, `rule_ids`, `top_score` up by at least 0.05, a new object, or closing. `condition_met_at` is set when the verdict first becomes REVIEW, and reset to `now` when it first becomes ALERT. `demo_time` = `clock.is_demo`.
  - DISMISSED incidents are emitted too (once on creation and once on close), so dismissals stay inspectable.
  - `class MotionTriggerCounter`: `__init__(self, rearm_s: int = 30)`; `def on_motion(self, camera: str, active: bool, at: datetime) -> bool`. Returns True only on an OFF→ON transition at least 30 s after the last counted trigger on that camera.

- [ ] **Step 1: Write the failing tests**

```python
def test_review_upgrades_to_alert_when_duration_met(clock):
    t = IncidentTracker(SITE, clock)
    first = t.on_object(upd("e1", "con_yard", "person", zones=["equipment_yard"], score=0.9))
    assert first[0].verdict is Verdict.REVIEW and first[0].seq == 1
    clock.advance(6)
    up = t.tick()
    assert (
        up[0].verdict is Verdict.ALERT
        and up[0].seq == 2
        and up[0].incident_id == first[0].incident_id
    )


def test_verdict_never_downgrades(clock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1", zones=["equipment_yard"], score=0.9))
    clock.advance(6)
    t.tick()
    out = t.on_object(upd("e1", zones=[], score=0.9))  # walked out of the zone
    assert all(u.verdict is Verdict.ALERT for u in out + t.tick())


def test_objects_within_60s_group_into_one_incident(clock):
    t = IncidentTracker(SITE, clock)
    a = t.on_object(upd("e1"))
    t.on_object(end("e1"))
    clock.advance(40)
    b = t.on_object(upd("e2"))
    assert b[0].incident_id == a[0].incident_id and b[0].frigate_event_ids == ["e1", "e2"]


def test_gap_over_60s_starts_new_incident(clock): ...  # advance(61) → different incident_id


def test_stale_object_closes_incident(clock):
    t = IncidentTracker(SITE, clock)
    t.on_object(upd("e1"))
    clock.advance(301)
    t.tick()
    clock.advance(61)
    closed = t.tick()
    assert closed[0].ended_at is not None


def test_rearm_window():
    m = MotionTriggerCounter(rearm_s=30)
    t0 = datetime(2026, 12, 21, tzinfo=UTC)
    assert m.on_motion("c", True, t0)
    assert not m.on_motion("c", True, t0 + timedelta(seconds=5))  # still ON
    m.on_motion("c", False, t0 + timedelta(seconds=6))
    assert not m.on_motion("c", True, t0 + timedelta(seconds=20))  # within re-arm
    m.on_motion("c", False, t0 + timedelta(seconds=21))
    assert m.on_motion("c", True, t0 + timedelta(seconds=31))
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement `IncidentTracker` and `MotionTriggerCounter`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(agent): incident grouping, verdict lifecycle, motion trigger counter`.

### Task 7: Outbox, central client and Frigate media fetch

**Files:**
- Create: `src/sitewatch/site_agent/outbox.py`, `src/sitewatch/site_agent/central_client.py`, `src/sitewatch/site_agent/frigate_api.py`
- Test: `tests/site_agent/test_outbox.py`

**Interfaces:**
- Produces:
  - `OutboxKind = Literal["incident", "snapshot", "clip", "heartbeat", "motion"]`
  - `@dataclass(frozen=True) class OutboxItem`: `id: int`, `kind: OutboxKind`, `key: str`, `body: bytes`, `content_type: str`, `seq: int`, `attempts: int`
  - `class Outbox`: `__init__(self, db_path: Path)` (SQLite, WAL); `def enqueue(self, kind: OutboxKind, key: str, body: bytes, content_type: str, seq: int = 0) -> None` (for `incident`, a pending item with the same key is replaced only if the new seq is higher; for `heartbeat`, a pending item is replaced); `def due(self, now: datetime, limit: int = 50) -> list[OutboxItem]` (incidents first, then media, then others, oldest first); `def mark_sent(self, item_id: int) -> None`; `def mark_failed(self, item_id: int, now: datetime) -> None` (backoff `min(60, 2**attempts)` s); `def pending_count(self) -> int`.
  - `class CentralClient`: `__init__(self, base_url: str, site_id: str, api_key: str, http: httpx.Client)`; `def send(self, item: OutboxItem) -> None` maps kinds to Task 8's ingest routes and raises `CentralUnavailable` on connection errors, timeouts or 5xx. A 4xx except 409 raises `CentralRejected` (logged, item dropped). 409 is treated as sent.
  - `class Forwarder`: `__init__(self, outbox: Outbox, client: CentralClient, clock: Clock)`; `def run_once(self) -> int` (sends due items in order and stops at the first `CentralUnavailable`).
  - `class FrigateMedia`: `__init__(self, base_url: str, http: httpx.Client)`; `def snapshot(self, event_id: str) -> bytes | None` (`GET /api/events/{id}/snapshot.jpg?bbox=1`); `def clip(self, camera: str, start: datetime, end: datetime) -> bytes | None` (`GET /api/{camera}/start/{ts}/end/{ts}/clip.mp4`, window = incident start − 10 s to end + 10 s, capped at 30 s). Both return None on failure.

- [ ] **Step 1: Write the failing tests** (`httpx.MockTransport` for central)

```python
def test_outage_then_replay_preserves_order(tmp_path, clock):
    ob = Outbox(tmp_path / "o.db")
    central = FakeCentral(down=True)
    fw = Forwarder(ob, central.client(), clock)
    for i in range(1, 4):
        ob.enqueue("incident", f"inc{i}", body(i), "application/json", seq=1)
    assert fw.run_once() == 0 and ob.pending_count() == 3
    central.down = False
    clock.advance(600)
    assert fw.run_once() == 3 and central.received_keys == ["inc1", "inc2", "inc3"]


def test_newer_seq_replaces_pending_older(tmp_path):
    ob = Outbox(tmp_path / "o.db")
    ob.enqueue("incident", "inc1", b"v1", "application/json", seq=1)
    ob.enqueue("incident", "inc1", b"v2", "application/json", seq=2)
    ob.enqueue("incident", "inc1", b"stale", "application/json", seq=1)
    assert [i.body for i in ob.due(NOW)] == [b"v2"]


def test_backoff_caps_at_60s(tmp_path, clock): ...  # after 10 failures, item due again ≤ 60 s later


def test_outbox_survives_restart(tmp_path):
    Outbox(tmp_path / "o.db").enqueue("incident", "x", b"1", "application/json", seq=1)
    assert Outbox(tmp_path / "o.db").pending_count() == 1
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement the three modules.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(agent): store-and-forward outbox, central client, Frigate media fetch`.

### Task 8: Console storage and ingest API

**Files:**
- Create: `src/sitewatch/console/{db.py, auth.py, ingest.py, app.py}`, `config/console/sites.yaml`
- Test: `tests/console/test_ingest.py`, `tests/console/test_db.py`

**Interfaces:**
- Consumes: Task 2 contracts.
- Produces:
  - `db.py`: tables `sites(site_id, name, site_type, timezone, last_heartbeat_at, cameras_json, config_version, config_error)`, `incidents(incident_id PK, site_id, camera, seq, verdict, priority, labels_json, top_score, rule_ids_json, reasons_json, frigate_event_ids_json, started_at, updated_at, ended_at, condition_met_at, received_at, first_alert_received_at, demo_time, status ['open','acknowledged','escalated','false_alarm','auto_closed'], description)`, `incident_media(incident_id, kind ['snapshot','clip'], path, bytes)`, `motion_triggers(site_id, camera, at)`, `audit(id, at, actor, action, incident_id, detail_json)`. `class Repository` with `upsert_incident(inc: IncidentUpsert, received_at: datetime) -> bool` (applied only if `seq` > stored; stored verdict = max of stored and incoming; `first_alert_received_at` set once), `save_media(...)`, `record_heartbeat(hb: Heartbeat, at: datetime)`, `add_motion(batch)`, `list_incidents(...)`, `get_incident(id)`, `add_audit(...)`, `noise_metrics(site_id: str | None, since: datetime, until: datetime) -> NoiseMetrics`.
  - `NoiseMetrics`: `motion_triggers: int`, `alerts: int`, `reviews: int`, `dismissed: int`, `motion_only: int` (motion triggers with no incident on that camera within ±10 s), `by_site: dict[str, NoiseMetrics]`.
  - `auth.py`: `def require_site(x_site_key: str = Header()) -> str` returns the site_id (argon2 check against `config/console/sites.yaml` hashes) or 401.
  - `ingest.py` routes (all need `X-Site-Key`; the path or body `site_id` must match the key's site, otherwise 403):
    - `PUT /api/v1/ingest/incidents/{incident_id}`, body `IncidentUpsert` → `200 {"applied": bool}`
    - `PUT /api/v1/ingest/incidents/{incident_id}/snapshot`: `image/jpeg`, ≤ 2 MB, must start with `FF D8 FF`, else 415/413
    - `PUT /api/v1/ingest/incidents/{incident_id}/clip`: `video/mp4`, ≤ 25 MB, `ftyp` at byte 4
    - `POST /api/v1/ingest/heartbeats` (body `Heartbeat`), `POST /api/v1/ingest/motion` (body `MotionTriggerBatch`)
  - Every applied change publishes to an in-process `EventBus` (`publish(kind: str, data: dict)`, `subscribe() -> AsyncIterator`) used by Task 9's SSE.
  - `app.py`: `def create_app(settings: ConsoleSettings) -> FastAPI`. Settings come from env vars: `SITEWATCH_DATA_DIR`, `SITEWATCH_SITES_FILE`, `SITEWATCH_SESSION_SECRET`, `SITEWATCH_OPERATOR_USER`, `SITEWATCH_OPERATOR_PASSWORD_HASH`. CORS is off (same origin only).
  - `sitewatch hash-password` / `sitewatch new-site-key <site_id>` admin CLI commands print the argon2 hash (and, for site keys, the plaintext key once).

- [ ] **Step 1: Write the failing tests** (FastAPI `TestClient`)

```python
def test_upsert_requires_site_key(client):
    assert client.put(f"/api/v1/ingest/incidents/{IID}", json=inc_json()).status_code == 401


def test_site_cannot_write_other_sites_incident(client):
    r = client.put(
        f"/api/v1/ingest/incidents/{IID}",
        json=inc_json(site_id="retail-c"),
        headers=KEY["construction-b"],
    )
    assert r.status_code == 403


def test_older_seq_ignored_and_verdict_never_lowered(client, repo):
    put(client, inc_json(seq=2, verdict="ALERT"))
    r = put(client, inc_json(seq=1, verdict="REVIEW"))
    assert r.json() == {"applied": False} and repo.get_incident(IID).verdict == "ALERT"
    put(client, inc_json(seq=3, verdict="REVIEW"))  # newer but lower
    assert repo.get_incident(IID).verdict == "ALERT"


def test_duplicate_delivery_is_idempotent(client, repo):
    put(client, inc_json(seq=1))
    put(client, inc_json(seq=1))
    assert len(repo.list_incidents()) == 1


def test_snapshot_rejects_non_jpeg_and_oversize(client):
    assert put_snapshot(client, b"GIF89a...").status_code == 415
    assert put_snapshot(client, b"\xff\xd8\xff" + b"0" * (2 * 1024 * 1024)).status_code == 413


def test_noise_metrics_counts_motion_only(repo):
    seed(repo, motion_at=["23:00:00", "23:05:00"], incidents=[("23:05:03", "ALERT")])
    m = repo.noise_metrics(None, SINCE, UNTIL)
    assert (m.motion_triggers, m.alerts, m.motion_only) == (2, 1, 1)
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement `db.py`, `auth.py`, `ingest.py` and `app.py`. Media files go under `SITEWATCH_DATA_DIR/media/<incident_id>/`. Use parameterised SQL only.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(console): storage and authenticated idempotent ingest API`.

### Task 9: Operator API, login, live stream, audit

**Files:**
- Create: `src/sitewatch/console/operator_api.py`; modify `auth.py` and `app.py`
- Test: `tests/console/test_operator_api.py`

**Interfaces:**
- Produces (all need an operator session cookie, else 401; HTML routes redirect to `/login`):
  - `POST /login` (form: user, password; argon2 verify; signed session cookie: HttpOnly, SameSite=Strict, 12 h expiry; 5 failed attempts per minute per IP → 429), `POST /logout`
  - `GET /api/v1/sites` → sites with `online: bool` (heartbeat within 90 s), cameras, `config_error`, open incident count
  - `GET /api/v1/incidents?status=open&verdict=ALERT,REVIEW&site_id=&since=&limit=` → ALERT before REVIEW, newest first
  - `GET /api/v1/incidents/{id}`, `GET /api/v1/incidents/{id}/snapshot`, `GET /api/v1/incidents/{id}/clip`
  - `POST /api/v1/incidents/{id}/actions`, body `{"action": "acknowledge"|"escalate"|"false_alarm", "note": str (≤ 500), "reason": str|None}`. `false_alarm` requires a `reason` from `["insect/spider", "animal", "weather", "lights/shadows", "vegetation", "authorised person", "other"]`. It sets the status and writes to the audit log.
  - `GET /api/v1/metrics/noise?site_id=&since=&until=` → `NoiseMetrics`
  - `GET /api/v1/dismissed?site_id=&since=` → DISMISSED incidents with their reasons
  - `GET /api/v1/audit?since=&limit=`
  - `GET /api/v1/stream` (SSE): events `incident`, `site`, `audit`
  - Audit entries are written for: every incident created, every verdict raised, every guard action, every heartbeat whose `config_version` or `config_error` changed ("rules updated" / "config error").
  - State-changing POSTs check that `Origin` matches the host (CSRF guard).

- [ ] **Step 1: Write the failing tests**

```python
def test_api_requires_login(client):
    assert client.get("/api/v1/incidents").status_code == 401


def test_login_rate_limited(client):
    for _ in range(5):
        client.post("/login", data={"user": "op", "password": "bad"})
    assert client.post("/login", data={"user": "op", "password": "bad"}).status_code == 429


def test_queue_orders_alert_before_review(authed, seeded):
    verdicts = [i["verdict"] for i in authed.get("/api/v1/incidents?status=open").json()]
    assert verdicts == sorted(verdicts, key=lambda v: v != "ALERT")


def test_false_alarm_requires_reason_and_is_audited(authed, seeded):
    assert act(authed, "false_alarm").status_code == 422
    assert act(authed, "false_alarm", reason="insect/spider").status_code == 200
    audit = authed.get("/api/v1/audit").json()
    assert audit[0]["action"] == "false_alarm" and audit[0]["actor"] == "op"


def test_site_offline_after_90s(authed, repo, clock):
    repo.record_heartbeat(hb("retail-c"), clock.now())
    clock.advance(91)
    assert site(authed, "retail-c")["online"] is False


def test_config_change_creates_audit_entry(authed, ingest):
    ingest.heartbeat("care-d", config_version="aaa")
    ingest.heartbeat("care-d", config_version="bbb")
    assert any(a["action"] == "rules updated" for a in authed.get("/api/v1/audit").json())


def test_post_with_foreign_origin_rejected(authed, seeded):
    assert act(authed, "acknowledge", headers={"Origin": "https://evil.example"}).status_code == 403
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement. SSE uses sse-starlette with the Task 8 `EventBus`. Repository time comes from an injected `Clock`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(console): operator API, login, guard actions, audit, live stream`.

### Task 10: Site-agent application wiring

**Files:**
- Create: `src/sitewatch/site_agent/app.py`
- Test: `tests/site_agent/test_app.py`

**Interfaces:**
- Consumes: Tasks 3–7.
- Produces: `sitewatch-agent` entrypoint, configured by env: `MQTT_HOST`, `MQTT_USER`, `MQTT_PASSWORD`, `FRIGATE_URL`, `CENTRAL_URL`, `SITE_API_KEYS` (JSON `{site_id: key}`), `SITES_DIR`, `TEMPLATES_DIR`, `OUTBOX_DB`, `DEMO_SITE_TIME` (e.g. `23:00`; when set, each site uses a `DemoClock` in its own time zone).
  - `class SiteAgent`: `__init__(self, sites: dict[str, SiteConfig], camera_to_site: dict[str, str], clocks: dict[str, Clock], outbox: Outbox, media: FrigateMedia)`; `def handle_message(self, topic: str, payload: bytes) -> None`; `def tick(self) -> None` (1 s: tracker ticks, heartbeats every 30 s, flushes motion batches every 10 s, enqueues a snapshot once per incident on first REVIEW/ALERT, enqueues a clip when a REVIEW/ALERT incident closes); `def reload(self) -> None`.
  - Topics: `frigate/events`, `frigate/+/motion`, `frigate/stats`, `frigate/available`. A camera is offline when `camera_fps == 0` or `frigate/available` is `offline`.
  - Hot reload: `watchfiles` on `SITES_DIR` and `TEMPLATES_DIR`. On success, `update_site` and a new `config_version`. On `ConfigError`, keep the previous config and set `config_error` = message (sent in the next heartbeat). It is cleared on the next good load.
  - Messages for cameras that belong to no site are logged once and ignored.
  - The MQTT client reconnects with backoff. The Forwarder runs on its own thread every 1 s.

- [ ] **Step 1: Write the failing tests** (no real broker: call `handle_message` and `tick` directly with a FakeClock, a temp outbox and fake media)

```python
def test_person_event_becomes_outboxed_incident_and_snapshot(agent, outbox):
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))
    agent.tick()
    kinds = [i.kind for i in outbox.due(NOW)]
    assert "incident" in kinds and "snapshot" in kinds


def test_bad_yaml_keeps_last_good_config(agent, sites_dir):
    (sites_dir / "construction-b.yaml").write_text("template: [unclosed")
    agent.reload()
    hb = last_heartbeat(agent, "construction-b")
    assert hb.config_error and "construction-b.yaml" in hb.config_error
    agent.handle_message("frigate/events", fixture("event_update_person_zone.json"))  # still works
    assert any(i.kind == "incident" for i in agent.outbox.due(NOW))


def test_unknown_camera_ignored(agent, outbox):
    agent.handle_message("frigate/events", event_for_camera("garage_cam"))
    assert outbox.pending_count() == 0


def test_motion_batch_flushed(
    agent, outbox, clock
): ...  # ON/OFF/ON(+31 s) → batch with 2 triggers after 10 s
def test_camera_offline_when_fps_zero(
    agent,
): ...  # stats with camera_fps 0 → heartbeat camera "offline"
def test_clip_enqueued_on_alert_close(agent, outbox, clock): ...
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement `SiteAgent`, plus a thin `main()` that builds it from env and runs the paho loop, the ticker thread and the forwarder thread. Logging goes through `setup_logging`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(agent): wiring, hot reload, heartbeats, media capture`.

### Task 11: Containers, Frigate, MQTT and simulator stack

**Files:**
- Create: `Dockerfile`, `docker-compose.yml`, `config/mosquitto/mosquitto.conf`, `config/frigate/demo.yml`, `config/frigate/live.yml`, `simulator/mediamtx.yml`, `simulator/footage/manifest.yaml`, `simulator/footage/labels/*.yaml`, `src/sitewatch/sim/{prepare.py, run.py}`, `.env.example` (update)
- Test: `tests/sim/test_manifest.py`, `tests/stack/test_stack_smoke.py` (marker `stack`, skipped unless `SITEWATCH_STACK=1`)

**Interfaces:**
- Produces:
  - `Dockerfile`: multi-stage, `python:3.12-slim`, uv-installed, user `sitewatch` (uid 10001), entrypoint selected by command. Built with `docker buildx build --platform linux/amd64,linux/arm64`.
  - Compose services: `mosquitto` (password file generated from `.env` at start, `allow_anonymous false`), `mediamtx` (profile `demo`), `sim` (profile `demo`, runs `sitewatch-sim run --loop`), `frigate` (tag from Task 1, `shm_size: 256mb`, mounts `config/frigate/${FRIGATE_PROFILE}.yml` as `/config/config.yml`, media → `${SITEWATCH_DATA_DIR}/frigate`, port `127.0.0.1:8971:8971` only), `site-agent`, `console` (`127.0.0.1:8080:8080`, data → `${SITEWATCH_DATA_DIR}`), `ollama` (profile `enrich`). Healthchecks on all.
  - Frigate `demo.yml`: `mqtt` with auth; `detectors: {cpu1: {type: cpu}}` (comment shows `hailo8l` for the Pi); `audio.enabled: false`; `record.retain.days: 3`, `snapshots.retain.default: 14`; `objects.track: [person, car, truck, bicycle, motorcycle, dog, cat, bird]` with person `min_score: 0.5`, `threshold: 0.7`; cameras `wh_dock`, `con_yard`, `ret_entrance`, `care_exit` from `rtsp://mediamtx:8554/<cam>`, detect 640×360 @ 5 fps, zones per Task 3 (coordinates drawn per clip with the Frigate UI, then copied here). `live.yml` has the same shape, with camera inputs from `${FRIGATE_RTSP_*}` env substitution.
  - Footage manifest: `clips: [{file, camera, description, licence, source_url}]`. Labels per clip: `events: [{id, kind: real|noise, description, start_s, end_s, expected: ALERT|REVIEW|DISMISSED, alert_due_s: float|null}]`.
  - In `src/sitewatch/sim/footage.py`: `class Clip`, `class Manifest(clips: list[Clip])`, `class LabelEvent`, `class Labels(events: list[LabelEvent])`, `class RunEntry(clip: str, camera: str, wall_start: datetime)`; `def load_manifest(path: Path) -> Manifest`; `def load_labels(clip: Clip) -> Labels` (reads `labels/<clip stem>.yaml`); `ALLOWED_LICENCES = {"self-recorded", "pexels", "pixabay", "cc0"}`; `DEMO_CAMERAS = {"wh_dock", "con_yard", "ret_entrance", "care_exit"}`.
  - `sitewatch-sim prepare <src> <dst>`: ffmpeg → H.264, 640×360, 15 fps, keyframe every 1 s, audio stripped.
  - `sitewatch-sim run [--loop] --manifest ... --rtsp rtsp://mediamtx:8554`: publishes each clip with `ffmpeg -re -c copy -f rtsp`. Without `--loop`, it writes a run file `results/run-<ts>.json`: `[{clip, camera, wall_start}]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_manifest_and_labels_valid():
    m = load_manifest(Path("simulator/footage/manifest.yaml"))
    for clip in m.clips:
        assert clip.licence in ALLOWED_LICENCES and clip.camera in DEMO_CAMERAS
        labels = load_labels(clip)
        assert all(e.end_s > e.start_s for e in labels.events)
        assert all(e.alert_due_s is not None for e in labels.events if e.kind == "real")


@pytest.mark.stack
def test_person_clip_reaches_console_as_alert(stack):
    stack.play("con_yard_intruder.mp4")
    inc = stack.wait_for_incident(camera="con_yard", verdict="ALERT", timeout=60)
    assert inc["rule_ids"] == ["CON-01"]


@pytest.mark.stack
def test_ports_only_on_localhost():
    out = subprocess.run(
        ["docker", "compose", "ps", "--format", "json"], capture_output=True, text=True
    ).stdout
    assert all(p.startswith("127.0.0.1:") for p in published_ports(out))
```

- [ ] **Step 2: Footage (user action).** Gather clips: insect/spider at lens, rain, headlights, swaying trees, cat/dog/bird, car passing, and staged intruders (perimeter walk, door entry, entrance loitering > 2 min, care exit at night). Sources: self-recorded (a phone on a tripod at night), or Pexels/Pixabay (licence allows commercial use). Record the licence and source in the manifest. Label each clip in seconds. Store originals in `C:\cctv-data\clips\src`, prepared files in `C:\cctv-data\clips`. Only the manifest and labels go in git.
- [ ] **Step 3:** Run `uv run pytest tests/sim -v`. Expected: FAIL until the manifest and labels exist, then PASS.
- [ ] **Step 4:** Write the compose, Frigate, Mosquitto and MediaMTX configs and the `prepare` and `run` commands. Draw zones in the Frigate UI (`https://127.0.0.1:8971`) per clip and copy the coordinates into `demo.yml`.
- [ ] **Step 5:** Run `docker compose --profile demo up -d --build`, then `$env:SITEWATCH_STACK=1; uv run pytest -m stack -v`. Expected: PASS. Check `docker stats`: Frigate's detector inference time is under 100 ms and its CPU leaves headroom.
- [ ] **Step 6:** Commit: `feat: compose stack, Frigate demo config, RTSP simulator`.

### Task 12: Guard console UI

**Files:**
- Create: `src/sitewatch/console/web.py`, `templates/{base,login,console,noise,results,audit,next_phase}.html`, `static/css/app.css`, `static/js/console.js`, `static/vendor/{htmx.min.js, sse.js}` (vendored, versions noted in README)
- Test: `tests/e2e/test_console_ui.py` (pytest-playwright against `create_app` served by uvicorn in a fixture, with seeded data)

**Interfaces:**
- Consumes: Task 9 API and SSE.
- Produces pages (layout per spec §9 sketch, dark control-room theme, readable at 1080p shared screen; use the frontend-design skill for visual quality):
  - `/`: three columns: Sites (online/offline dot, open count, config error badge), live Queue (ALERT red, REVIEW amber; a new ALERT plays a short tone and flashes the row), Detail (snapshot with bounding box, clip player or "clip pending", rule and reasons, optional AI description labelled "AI description — verify visually", Acknowledge / Escalate (note) / False alarm (reason dropdown)). Header: tonight's "N motion triggers → N alerts · N review", plus a DEMO TIME badge when any incident has `demo_time`.
  - `/noise`: per-site and total motion triggers, alerts, review, dismissed, motion-only; a dismissed list with reasons and snapshots; the motion-trigger definition text ("motion OFF→ON, counted at most once per 30 s per camera").
  - `/results`: latest scoring report (Task 13).
  - `/audit`: filterable audit trail.
  - `/next-phase`: static clickable mockup of the site-setup screen (pick site type, schedule, sensitivity slider), labelled "Next phase — not live".
  - All user-supplied text is autoescaped (Jinja2 autoescape on). No inline event handlers; CSP header `default-src 'self'`.

- [ ] **Step 1: Write the failing tests**

```python
def test_new_alert_appears_live_without_reload(page, console_url, ingest):
    login(page, console_url)
    ingest.incident(verdict="ALERT", camera="con_yard")
    expect(page.get_by_test_id("queue-row").first).to_contain_text("con_yard", timeout=5000)


def test_false_alarm_flow(page, console_url, seeded):
    login(page, console_url)
    page.get_by_test_id("queue-row").first.click()
    page.get_by_role("button", name="False alarm").click()
    page.get_by_label("Reason").select_option("insect/spider")
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_test_id("queue-row")).to_have_count(seeded.open_count - 1)


def test_noise_header_numbers(page, console_url, seeded):
    login(page, console_url)
    expect(page.get_by_test_id("noise-header")).to_have_text(
        re.compile(r"\d+ motion triggers → \d+ alerts")
    )


def test_offline_site_and_config_error_visible(page, console_url, seeded_offline_with_error): ...
def test_script_injection_in_note_is_escaped(
    page, console_url, seeded
): ...  # note "<script>alert(1)</script>" renders as text
def test_unauthenticated_redirects_to_login(page, console_url): ...
```

- [ ] **Step 2:** Run `uv run playwright install chromium; uv run pytest tests/e2e -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the pages, CSS and JS.
- [ ] **Step 4:** Run the tests. Expected: PASS. Take screenshots of `/`, `/noise` and `/results` at 1920×1080 and review them by eye for demo quality.
- [ ] **Step 5:** Commit: `feat(console): guard console UI with live queue, noise view, audit, next-phase mockup`.

### Task 13: Scoring the recorded scenario

**Files:**
- Create: `src/sitewatch/sim/score.py`
- Test: `tests/sim/test_score.py`

**Interfaces:**
- Consumes: run file (Task 11), labels (Task 11), console `GET /api/v1/incidents` and `/api/v1/metrics/noise` (operator login via env `SITEWATCH_OPERATOR_USER`/`SITEWATCH_OPERATOR_PASSWORD`).
- Produces:
  - `class IncidentView(BaseModel)` (in `score.py`): the Task 9 incident JSON fields used for scoring: `incident_id`, `camera`, `verdict`, `started_at`, `ended_at`, `first_alert_received_at`.
  - `def score(run: list[RunEntry], labels: dict[str, Labels], incidents: list[IncidentView], noise: NoiseMetrics) -> ScoreReport`
  - Matching: a real event is **caught** if an incident on the same camera has a verdict ≥ its `expected` verdict and its `[started_at, ended_at or now]` overlaps `[wall_start + start_s − 5 s, wall_start + end_s + 5 s]`. **False ALERT**: an ALERT incident overlapping no real event. **Latency** for a caught ALERT = `first_alert_received_at − (wall_start + alert_due_s)`.
  - `ScoreReport`: `real_events`, `caught`, `missed: list[event_id]`, `recall`, `alerts`, `false_alerts`, `false_alert_rate`, `motion_triggers`, `reduction = 1 − alerts / motion_triggers`, `latency_p50_s`, `latency_max_s`, `per_event: list[...]`, `generated_at`. Targets from spec §11 are included, with a pass/fail per metric.
  - `sitewatch-sim score --run <file> --console <url>` writes `results/score-<ts>.json` and `.md`. The console `/results` page reads the newest JSON from `SITEWATCH_DATA_DIR/results` (demo-only tooling).

- [ ] **Step 1: Write the failing tests**

```python
def test_caught_missed_and_false_alert():
    r = score(
        RUN,
        LABELS,
        incidents=[alert(cam="con_yard", at=+12), alert(cam="wh_dock", at=+300)],
        noise=noise(412),
    )
    assert r.caught == 1 and r.missed == ["ret-loiter-1"] and r.false_alerts == 1


def test_review_does_not_satisfy_expected_alert():
    r = score(RUN, LABELS, incidents=[review(cam="con_yard", at=+12)], noise=noise(10))
    assert "con-intruder-1" in r.missed


def test_latency_measured_from_alert_due():
    r = score(
        RUN,
        LABELS,
        incidents=[alert(cam="con_yard", at=+12, first_alert_received=+14.5)],
        noise=noise(1),
    )
    assert r.latency_max_s == pytest.approx(14.5 - LABELS_DUE["con-intruder-1"])


def test_reduction():
    assert score(
        RUN, LABELS, incidents=[alert(...)] * 5, noise=noise(412)
    ).reduction == pytest.approx(1 - 5 / 412)
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement `score.py`.
- [ ] **Step 4:** Run the tests. Expected: PASS. Then do a real run: `sitewatch-sim run` (no loop), wait for it to finish, run `sitewatch-sim score`, and check that `/results` shows the report.
- [ ] **Step 5:** Commit: `feat(sim): ground-truth scoring and results report`.

### Task 14: Optional AI descriptions (Ollama enricher)

**Files:**
- Create: `src/sitewatch/enricher/app.py`; modify `console/operator_api.py` (description route)
- Test: `tests/enricher/test_enricher.py`, `tests/console/test_description_route.py`

**Interfaces:**
- Produces:
  - Console: `PUT /api/v1/incidents/{id}/description`, header `X-Service-Key` (argon2 hash in env `SITEWATCH_ENRICHER_KEY_HASH`), body `{"text": str ≤ 1000, "model": str}`. Stores it, publishes an SSE `incident` event, writes an audit entry `"ai description added"`.
  - `sitewatch-enricher` (env: `CONSOLE_URL`, `ENRICHER_KEY`, `OLLAMA_URL`, `OLLAMA_MODEL` default `qwen2.5vl:3b`, `OLLAMA_TIMEOUT_S` default 120). Every 5 s it polls REVIEW/ALERT incidents with a snapshot and no description, oldest first, one at a time. It posts the snapshot (base64) to Ollama `/api/generate` with a fixed prompt: describe people, vehicles, actions and open doors/gates in ≤ 3 sentences, don't guess identity, appearance-based traits, age or ethnicity. It never retries a failed incident more than 3 times.
  - Alerts never wait for the enricher (it's a separate process, Compose profile `enrich`).

- [ ] **Step 1: Write the failing tests**

```python
def test_description_requires_service_key(client): ...  # 401 without, 200 with
def test_enricher_skips_dismissed_and_already_described(fake_console, fake_ollama): ...
def test_enricher_timeout_does_not_crash_and_retries_max_3(fake_console, slow_ollama): ...
def test_prompt_forbids_identity_guessing():
    assert "do not" in PROMPT.lower() and "identity" in PROMPT.lower()
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS. Then, with `docker compose --profile demo --profile enrich up -d` and `ollama pull qwen2.5vl:3b`, check that a description appears in the console and record the observed time per image in the runbook.
- [ ] **Step 5:** Commit: `feat: optional local AI descriptions via Ollama`.

### Task 15: Hardening, endurance and demo readiness

**Files:**
- Create: `docs/demo-runbook.md`, `docs/customer-request.md`, `tests/stack/test_resilience.py`
- Modify: README (setup, versions, licences of dependencies and vendored files)

**Interfaces:** none new.

- [ ] **Step 1: Resilience tests (stack marker)**

```python
@pytest.mark.stack
def test_central_outage_loses_nothing(stack):
    stack.stop("console")
    stack.play("con_yard_intruder.mp4")
    time.sleep(600)
    stack.start("console")
    assert stack.wait_for_incident(camera="con_yard", verdict="ALERT", timeout=120)


@pytest.mark.stack
def test_camera_disconnect_shows_offline_then_recovers(stack):
    stack.pause_stream("ret_entrance")
    assert stack.wait_site_camera("retail-c", "ret_entrance", "offline", timeout=120)
    stack.resume_stream("ret_entrance")
    assert stack.wait_site_camera("retail-c", "ret_entrance", "online", timeout=120)


@pytest.mark.stack
def test_no_credentials_in_logs(stack):
    assert stack.env["MQTT_PASSWORD"] not in stack.all_logs()
```

- [ ] **Step 2:** Run `uv run pytest -m stack tests/stack/test_resilience.py -v`. Expected: PASS.
- [ ] **Step 3: 24 h soak.** Run `docker compose --profile demo up -d` with `sim --loop`. After 24 h, check for no restarts (`docker compose ps`), outbox `pending_count` = 0, and console memory stable. Record the results in the runbook.
- [ ] **Step 4: Reviews.** Run the code-review and security reviews (code-review, pr-review-toolkit, security-guidance / claude-security, whichever are installed) on the whole repo. Fix confirmed findings with a test each.
- [ ] **Step 5: Docs.** `demo-runbook.md` covers the start sequence, setting `DEMO_SITE_TIME`, the scripted scenario order, switching to `FRIGATE_PROFILE=live` (Tailscale steps, adding a camera, sub-stream URL), what to say for each screen, fallback if live fails, and shutdown. `customer-request.md` is the list to send the client: 1–2 read-only test camera streams; camera make, model, codec and sub-stream; a Tailscale-capable machine on site; site types; an example false-alarm night and how many alarms they handle.
- [ ] **Step 6: Final scored run.** A fresh `sitewatch-sim run` + `score` meets spec §11 targets, or the gaps are written in the runbook honestly.
- [ ] **Step 7:** Commit: `chore: resilience tests, soak results, demo runbook`.
