# Wardline

Proof of concept for AI-assisted CCTV monitoring: a site agent turns Frigate
detections into incidents and forwards them to a central operator console. **Wardline** is the
product name customers and operators see; the code, package, environment variables, services
and repository keep the internal name `sitewatch`.

Running a demo (start sequence, what to say on each screen, live cameras, fallbacks,
shutdown, pre-call checklist): **`docs/demo-runbook.md`**. What to ask the customer for a live
test: `docs/customer-request.md`.

The console's side menu: **Alerts** (`/`), **Live cameras**, **Live video**, **Noise vs alerts**,
**Audit**, **Results** and **Next phase**. A **Look** switch at the foot of the menu chooses
between **Navy frame** (light, the default) and **Control room** (dark, for a wall screen); each
browser remembers its choice.

The console has a **Live cameras** page (`/live`): pictures refreshed about every 2 seconds,
pushed by the site agent. The console keeps these live pictures in memory only and never
stores them. The console stores only each incident's snapshot and short clip; live pictures
are memory only and never stored; continuous recordings stay on the site box (Frigate) under its
own retention. Live pictures live in the console process, so run a single console process (one
uvicorn worker).

The **Live video** page (`/video`) plays smooth live video per site, relayed from the site box
(4 at a time, never recorded by the console).

## Setup

Needs Windows 11 + Docker Desktop (WSL2), or Linux / Raspberry Pi 5 with Docker Engine and the
compose plugin; [uv](https://docs.astral.sh/uv/) 0.14 for the host-side tools and tests.

Hardware: tested only on a laptop-class x86 box (i7-8550U, 16 GB), detecting on the CPU.
Target site box: an **Intel N100 or N150 mini PC** with 16 GB RAM, an SSD of 512 GB or more and
wired gigabit Ethernet, detecting on its built-in Intel graphics with Frigate's OpenVINO detector,
which needs Linux (commented block in `config/frigate/live.yml`). Recommended hardware, not yet
tested. A Raspberry Pi 5 (8 GB) with the AI HAT+ (Hailo-8 or Hailo-8L) is possible for very small
sites: guidance only, not yet tested.

```
uv sync                       # Python 3.12 venv from uv.lock (dev tools included)
uv run pytest -q              # unit + integration tests (stack tests skip without the stack)
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
```

Then the demo stack (below). On Linux / Raspberry Pi, create the data folders and hand them to
the container users **before the first start** (bind mounts are created root-owned otherwise):

```bash
DATA=/srv/cctv-data      # = SITEWATCH_DATA_DIR in .env
sudo mkdir -p "$DATA"/{db,media,archive,outbox,results,clips,ntfy,frigate}
sudo chown 10001:10001 "$DATA"/{db,media,archive,outbox,results,clips}   # sitewatch services (uid 10001)
sudo chown 1000:1000 "$DATA"/ntfy                                        # ntfy runs as 1000:1000
```

## Pinned versions

| Component | Version | Notes |
|---|---|---|
| Python | 3.12 (image `python:3.12.16-slim-trixie`) | `requires-python >=3.12,<3.13` |
| uv | 0.14.0 (image `ghcr.io/astral-sh/uv:0.14.0`, build stage only) | dependencies resolved strictly from `uv.lock` |
| Frigate | `ghcr.io/blakeblackshear/frigate:0.18.4` | detector: CPU (OpenVINO for the Intel mini PC and Hailo-8L commented in config) |
| Mosquitto | `eclipse-mosquitto:2.0.23` | |
| MediaMTX | `bluenviron/mediamtx:1.23.0-ffmpeg` | profile `demo` |
| ntfy | `binwiederhier/ntfy:v2.38.4` | profile `notify` |
| Ollama | `ollama/ollama:0.40.25` | profile `enrich` |
| Vision model | `qwen3-vl:2b-instruct` (pulled into the `ollama-models` volume) | profile `enrich` |
| Key Python deps | fastapi 0.168.3, starlette 1.11.2, uvicorn 0.58.0, pydantic 2.14.4, httpx 0.29.0, paho-mqtt 2.2.0, argon2-cffi 25.1.0, sse-starlette 4.0.1, jinja2 3.1.6, watchfiles 1.3.0 | full list below |

## Guard console UI

Server-rendered pages (`/`, `/live`, `/video`, `/noise`, `/results`, `/audit`, `/next-phase`,
`/login`) in `src/sitewatch/console/{web.py,templates,static}`. Plain CSS and plain JavaScript
with the browser's `EventSource`: no third-party scripts or stylesheets (no htmx), no CDN, no
externally loaded fonts. The one third-party asset is the IBM Plex typeface, self-hosted from
`/static/fonts/` (see Licences). Every response carries `Content-Security-Policy: default-src 'self'` (plus
`frame-ancestors 'none'`, `base-uri 'none'`, `form-action 'self'`).

```
uv run playwright install chromium                     # once; e2e tests skip without it
uv run pytest tests/e2e -v                             # real-browser UI tests (run by default too)
uv run python -m tests.e2e.capture_screens <out-dir>   # every page, both looks, 1920x1080
```

The committed screenshots in `docs/wardline/screens/` come from that script
(`<page>-navy.png`, `<page>-control-room.png`). It runs its own console on a free local port with
its own clean seeded night; it never uses Docker or the demo stack. Results is captured as it really is today, "No scoring
report yet": the script writes no scoring report and no figure that was not measured. The sign-in page's support
line is one setting, `SITEWATCH_SUPPORT_CONTACT`; until it is set the page shows the placeholder
`[Support email]`.

## Demo stack (Docker Compose)

```
copy .env.example .env                                  # fill in secrets (see comments)
uv run sitewatch new-site-key <site_id>                 # per site -> SITE_API_KEYS
uv run sitewatch-sim synth --out C:/cctv-data/clips     # placeholder clips until footage exists
docker compose --profile demo up -d --build
$env:SITEWATCH_STACK=1; uv run pytest -m stack -v
```

Console: http://127.0.0.1:8080. Frigate UI: https://127.0.0.1:8971 (user `admin`; the first
start prints its password in `docker compose logs frigate`). Footage: `simulator/footage/README.md`.

Phone push for ALERTs (self-hosted ntfy, profile `notify`, phone over Tailscale): `docs/demo-push.md`.
`docker compose --profile demo --profile notify up -d`, then
`uv run --env-file .env sitewatch push-test`. Stack tests: `uv run --env-file .env pytest -m stack`.

### Memory caps

Frigate runs with a memory cap, `FRIGATE_MEM_LIMIT` in `.env` (default `2560m`). With the 4 demo
cameras it holds ~1.1 GB flat. After a host suspend (24 h soak, attempt 1) its capture processes
grew to ~1.7 GB each and starved the host. With the cap, the kernel OOM-kills inside the Frigate
container only, and the container comes back by itself:

- If the main process is killed, the container exits and Docker restarts it
  (`restart: unless-stopped`). Measured: about 15 s to restart.
- If only one camera's capture process (`frigate.capture:<cam>`) or detection process
  (`frigate.process:<cam>`) is killed, Frigate 0.18.4 does not restart it. It also keeps
  reporting fps for that camera, so the camera would look online while blind. The healthcheck (`config/frigate/healthcheck.py`) sees the dead process on two checks in a row and
  stops the container, and Docker restarts it. Measured: about 2.5 min from kill to healthy,
  most of it Frigate's slow shutdown. The cameras show offline meanwhile.

The cap also counts Frigate's tmpfs pages: `/dev/shm` (256 MB) and the `/tmp/cache` tmpfs, which
is sized at **1 GB**. Recording segments normally use only tens of MB of the cache. If recording
falls behind, for example on a slow disk, the cache can grow to 1 GB, all charged to the cap.

Sizing: run all cameras for an hour, read `docker stats --no-stream sitewatch-frigate-1`, and
set the cap to about twice the steady figure. Keep the cap at least 1 GB above the steady figure,
so a full `/tmp/cache` alone cannot hit it. Leave at least 1.5 GB for the OS, the agent and the
console. On the recommended **Intel N100/N150 mini PC (16 GB)**, keep the default cap and size it
as above (recommended hardware, not yet tested). On a **Raspberry Pi 5 (8 GB)** with the AI HAT+
(very small sites only, not yet tested), start with `FRIGATE_MEM_LIMIT=2g`. Raise the cap for
more cameras or higher-resolution detect streams. A cap that is too low shows up as repeated
Frigate restarts (`docker inspect -f '{{.RestartCount}}' sitewatch-frigate-1`).

Troubleshooting: if RestartCount climbs by one about every 3 minutes, a capture or detection
process dies each time it starts, and the healthcheck restarts the container each time. Check:
- the health log: `docker inspect -f '{{json .State.Health.Log}}' sitewatch-frigate-1`
  names the camera and the process;
- `docker compose logs frigate` for that camera's ffmpeg or detector errors (a bad stream
  URL or codec);
- `docker events --filter container=sitewatch-frigate-1` for `oom` events. If they appear,
  raise the cap.
Mosquitto (128 MB), MediaMTX (256 MB) and ntfy (256 MB) have small fixed caps. The console, the
site agent and the simulator have no cap. An outbox replay after an outage can hold a batch of
clip bodies in memory, so a cap could kill the agent in a loop and stop the drain. Ollama's
footprint depends on the model.

AI descriptions (optional, profile `enrich`): a local Ollama vision model, default
`qwen3-vl:2b-instruct` (Apache-2.0), describes REVIEW/ALERT snapshots; never delays an alert;
~95 s per image on this laptop's CPU. Model licence check, setup and timings: `docs/demo-enrich.md`.

## Licences

Wardline's own code (`sitewatch` package): the console's front end is our own plain CSS and
JavaScript, with no copied third-party scripts, stylesheets, models or binaries. The one
third-party file set in the repository is the **IBM Plex** typeface (Sans 400/500/600/700, Mono
400, woff2) in `src/sitewatch/console/static/fonts/`, unmodified, under the **SIL Open Font
License 1.1** (commercial use and redistribution allowed; the licence text ships beside the
fonts in `static/fonts/OFL.txt`). Everything else is used as an unmodified dependency or as a
separate container that we only talk to over the network (MQTT, HTTP, RTSP).

### Container images (separate programs, unmodified)

| Image | Licence | How we use it |
|---|---|---|
| Frigate | MIT | NVR + object detection, configured by `config/frigate/*.yml` |
| Frigate's default CPU model `/cpu_model.tflite` | Apache-2.0 (google-coral/test_data) | SSDLite MobileDet, COCO-trained (`ssdlite_mobiledet_coco_qat_postprocess.tflite`; SHA-256 checked against the image, Dec 2026) |
| Eclipse Mosquitto | EPL-2.0 / EDL-1.0 (dual) | MQTT broker |
| MediaMTX | MIT | fake RTSP cameras (demo only) |
| ntfy | Apache-2.0 / GPLv2 (dual) | separate push server; the console only sends it HTTP requests |
| Ollama | MIT | local model server (optional) |
| `qwen3-vl:2b-instruct` | Apache-2.0 | vision model (optional); not `qwen2.5vl:3b`, which is non-commercial |
| `python:3.12.16-slim-trixie` | PSF-2.0 (Python) + Debian package licences | base of the `sitewatch:local` image |
| Debian `ffmpeg` (in `sitewatch:local`) | LGPL-2.1+ / GPL-2+ (Debian build) | run as a separate program by the simulator (subprocess), not linked |
| `ghcr.io/astral-sh/uv` | MIT OR Apache-2.0 | build stage only, not in the final image |

The COCO dataset the detection model was trained on has its own terms (annotations CC BY 4.0,
images from Flickr under various licences); review before a commercial product release.

### Python dependencies (from `uv.lock`, licence from installed package metadata)

Runtime (installed in the image, `uv sync --no-dev`):

| Package | Version | Licence |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| argon2-cffi | 25.1.0 | MIT |
| argon2-cffi-bindings | 26.2.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 (flag: weak copyleft, file-level; unmodified use is fine) |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| fastapi | 0.168.3 | MIT |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| idna | 3.22 | BSD-3-Clause |
| itsdangerous | 2.2.0 | BSD-3-Clause |
| jinja2 | 3.1.6 | BSD-3-Clause |
| markupsafe | 3.0.4 | BSD-3-Clause |
| opentelemetry-api | 1.46.2 | Apache-2.0 |
| paho-mqtt | 2.2.0 | EPL-2.0 OR BSD-3-Clause (we use it under BSD-3-Clause) |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic-core | 2.50.5 | MIT |
| pyyaml | 6.0.5 | MIT |
| sse-starlette | 4.0.1 | BSD-3-Clause |
| starlette | 1.11.2 | BSD-3-Clause |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |
| tzdata | 2026.6 | Apache-2.0 |
| uvicorn | 0.58.0 | BSD-3-Clause |
| watchfiles | 1.3.0 | MIT |

Development only (tests and tooling; never in the image):

| Package | Version | Licence |
|---|---|---|
| colorama | 0.4.6 | BSD-3-Clause |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| iniconfig | 2.3.1 | MIT |
| nodeenv | 1.12.0 | BSD-3-Clause |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| playwright | 1.66.1 | Apache-2.0 |
| pluggy | 1.7.0 | MIT |
| pygments | 2.21.0 | BSD-2-Clause |
| pyright | 1.1.414 | MIT |
| pytest | 9.2.0 | MIT |
| pytest-playwright | 0.10.0 | Apache-2.0 |
| python-slugify | 9.2.1 | MIT |
| ruff | 0.17.8 | MIT |
| text-unidecode | 1.3 | Artistic-1.0 OR GPL-2.0-or-later (flag: not permissive; dev-only, pulled in by pytest-playwright -> python-slugify, never shipped) |

Every shipped Python package is permissive (MIT, BSD, Apache-2.0, PSF, MIT-0), with two notes:
certifi is MPL-2.0 (fine for unmodified use) and paho-mqtt is dual-licensed with a BSD option.
This statement covers the Python packages only, not the container images:

- The `sitewatch:local` image currently also contains Debian's `ffmpeg` (a GPL build). Only the
  simulator invokes it, as a separate program (subprocess); no Wardline code links it. Before
  any install at a customer, split the image so the site-agent and console runtime carries no
  ffmpeg at all (pre-customer-install item).
- Frigate runs as root (accepted exception): the other containers run as non-root users
  "where the image allows", and Frigate's image does not.
Regenerate the table after a lock change: `uv export --no-dev --no-hashes` and read each
package's `License-Expression` / classifiers (`importlib.metadata`).
