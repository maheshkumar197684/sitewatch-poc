# Developer onboarding: Wardline (`sitewatch`)

This guide is for a developer joining the project, written with a .NET background in mind. The README gives the full detail. This page is the short route from nothing to a running system and a first change.

## 1. What it is

Wardline is AI-assisted CCTV monitoring:

- a small **site box** at each customer site watches the customer's existing cameras;
- it raises **incidents** (a person after hours, a vehicle in a yard, and so on);
- a central **console** is where guards acknowledge, escalate or mark them as false alarms;
- ALERTs are also pushed to a guard phone.

**Wardline** is the customer-facing name. The code, services and repository use `sitewatch`.

```
cameras (RTSP) ─► Frigate (detection) ─MQTT─► site agent (rules → incidents, outbox) ─HTTPS─► console (FastAPI + SQLite) ─► guards (browser) / phone (ntfy)
```

| Part | Folder | .NET analogy |
|---|---|---|
| Console (web app and API) | `src/sitewatch/console/` | ASP.NET Core minimal API plus Razor pages. FastAPI = minimal APIs, Jinja = Razor, Pydantic = DTOs with validation attributes |
| Site agent | `src/sitewatch/site_agent/` | A worker service (`BackgroundService`) |
| Shared contracts | `src/sitewatch/contracts.py` | A shared class library of DTOs |
| Simulator and soak tools | `src/sitewatch/sim/` | A console app used for testing |
| Document generator | `src/sitewatch/docs/` | A build tool that renders the sales and training PDF, PPTX and DOCX files |
| Tests | `tests/` | xUnit. Here it is pytest; Playwright drives a real browser for UI tests |
| Containers | `docker-compose.yml`, `Dockerfile` | Same as in .NET |

The stack is:

- Python 3.12, with [uv](https://docs.astral.sh/uv/) as the package manager and `uv.lock` as the lock file (like NuGet with a lock file);
- FastAPI, SQLite (WAL mode) and plain JavaScript (no frameworks);
- Frigate 0.18.4 for detection, Mosquitto (MQTT), MediaMTX (simulated cameras) and ntfy (phone push);
- ruff (lint and format) and pyright in strict mode (type checking).

## 2. Get the code

```bash
git clone https://github.com/maheshkumar197684/sitewatch-poc.git
cd sitewatch-poc
git checkout feat/sitewatch-poc      # all current work is on this branch; main only has the first design docs
```

## 3. Prerequisites

- Docker Desktop (Windows 11, WSL2 backend) or Docker Engine with the compose plugin (Linux).
- uv 0.14: <https://docs.astral.sh/uv/getting-started/installation/>. uv installs Python 3.12 itself.
- Git.
- An editor:
  - VS Code with the Python and Pylance extensions, or
  - JetBrains Rider or PyCharm.

## 4. First run (no cameras needed)

The demo profile simulates four sites with looping video, so nothing real is needed.

```bash
uv sync                                    # creates .venv from uv.lock (like dotnet restore)
uv run pytest -q -m "not stack"            # unit, integration and UI tests
uv run playwright install chromium         # once, for the browser tests

cp .env.example .env                       # Windows: copy .env.example .env
```

Fill in `.env` by following its comments. **Generate your own secrets. Never reuse anyone else's.**

- Random values:
  ```bash
  uv run python -c "import secrets; print(secrets.token_urlsafe(48))"
  ```
- Operator password hash:
  ```bash
  uv run sitewatch hash-password
  ```
- One API key per site, and the key goes into `SITE_API_KEYS`:
  ```bash
  uv run sitewatch new-site-key <site_id>
  ```
  Sites live in `config/console/sites.yaml`. Copy `sites.example.yaml` first.
- Placeholder clips:
  ```bash
  uv run sitewatch-sim synth --out <data-dir>/clips
  ```

Then build and start everything:

```bash
docker compose --profile demo up -d --build      # builds the images from this repo, then starts
docker compose ps                                # wait until every service is (healthy)
```

- Console: <http://127.0.0.1:8080>. Sign in with the operator account you set in `.env`.
- Frigate UI: <https://127.0.0.1:8971>, user `admin`. Its password is printed in `docker compose logs frigate` on first start.

**About the Docker images:** they are not published to a registry. `docker compose ... --build` builds them from the repository on your machine. Third-party images (Frigate, Mosquitto, MediaMTX, ntfy) are pulled from their public registries at the pinned versions.

The demo script, what each screen shows and the fallbacks are in `docs/demo-runbook.md`. Phone push is in `docs/demo-push.md`.

## 5. Day-to-day commands

```bash
uv run pytest -q -m "not stack"                  # fast suite (no Docker)
SITEWATCH_STACK=1 uv run pytest -m stack -v      # against the running Docker stack
uv run ruff check . && uv run ruff format --check . && uv run pyright
uv run python -m sitewatch.docs.build            # rebuild the sales and training documents into dist/docs/
```

## 6. Rules that matter

- **Secrets only in `.env`.** It is git-ignored. `.env.example` documents every variable.
  - Never commit `.env`, `config/console/sites.yaml`, passwords or camera URLs with credentials.
  - Code logs camera URLs only through `redact_url`.
  - Share real secrets with a teammate in person or through a password manager, never in chat or email.
- **No face, license-plate or biometric recognition.** Audio is always off.
- **Licenses:** permissive only (MIT, BSD, Apache, OFL). No GPL or AGPL code, and no Ultralytics.
- **Branches:**
  - Work on a feature branch.
  - Open a pull request into `feat/sitewatch-poc`.
  - Nothing merges to `main` without the owner.
  - Tests, ruff and pyright must pass first.
- **Documents claim only what exists.** Unbuilt features are marked "Coming soon", untested hardware is marked "not yet tested", and there are no invented figures.

## 7. How work is planned

Each feature has two documents:

- a design (spec) in `docs/superpowers/specs/`;
- a step-by-step plan in `docs/superpowers/plans/`.

Read the spec before changing a feature.

## 8. Status (2026-12-25)

**Done:**
- the console with both looks (Navy frame, Control room);
- live cameras and live video;
- phone push;
- the Next phase mockup;
- the six sales and training documents (`dist/docs/`, built by `sitewatch.docs`);
- a soak test, 13.1 h, passed.

**Built:** the incident archive and calendar (spec
`docs/superpowers/specs/2026-12-24-incident-archive-design.md`, plan
`docs/superpowers/plans/2026-12-24-incident-archive.md`).
- per-site console windows (12 or 24 h by package) and the Recently handled list on the Alerts page;
- the archive mover: moves handled incidents to `archive/` after their window, removes them 2 years after first receipt;
- the Archive page: week, month and year calendar, day list, read-only detail, audited views;
- the evidence download (zip with photo, clip and details sheet), for live and archived incidents;
- Package and Console window fields in the Next phase mockup;
- the documents and the runbook updated, and a stack check passed.

**Next:**
- validate the recommended site box (Intel N100/N150 mini PC, Linux, OpenVINO detection) with a 24-hour test;
- per-site health reports (Frigate memory and restarts) to the console;
- making the document build safe when an output file is open.

## 9. Where to look first

1. `README.md`: setup, pinned versions and memory caps.
2. `src/sitewatch/console/app.py`: how the console is assembled, like `Program.cs`.
3. `src/sitewatch/console/db.py`: the SQLite repository.
4. `src/sitewatch/site_agent/agent.py`: the site agent loop.
5. `docs/demo-runbook.md`: run a demo end to end.
