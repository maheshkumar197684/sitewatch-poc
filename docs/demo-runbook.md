# Demo runbook (sales call)

How to run the Wardline proof of concept for a customer call: start, the scripted order,
what to say on each screen, the live-camera switch, fallbacks and shutdown.

**What this is, in one line for the customer:** a working proof of concept on test footage
and a laptop. It shows the alert path end to end. It is not field-proven, and the numbers on
screen come from our own test clips, not from their sites.

All commands run from the repo root (`C:\Users\User\Documents\poc`) in PowerShell unless they
say otherwise. Secrets live only in `.env`; never show `.env` on a shared screen.

---

## Pre-call checklist (30 minutes before)

| Check | Command / action | Expected |
|---|---|---|
| Disk space on C: | `Get-PSDrive C` | 20 GB or more free (Frigate records the cameras) |
| Docker Desktop running | `docker version` | client and server versions print |
| Stack up and healthy | `docker compose --profile demo ps` | every service `(healthy)` |
| Demo clock fresh | `docker compose restart site-agent` | restarts the demo clock at `DEMO_SITE_TIME` (see below) |
| Operator login | open http://127.0.0.1:8080, log in | password is in `C:\cctv-data\operator-password.txt` |
| Sound on | laptop volume up, console tab clicked once | the browser only plays the ALERT sound after a click on the page |
| Cameras online | Alerts page, Sites panel | three sites **Online** (green), Care D **Offline** (it has no site box in the demo); a site with a camera down reads **Partly online** |
| Live camera (if used) | `uv run --env-file .env sitewatch check-rtsp --env FRIGATE_RTSP_PHONE` (or the `FRIGATE_RTSP_*` of the customer camera) | the stream answers, with codec and resolution (credentials redacted) |
| Phone push (if used) | `uv run --env-file .env sitewatch push-test` | a "Wardline test" push on the phone |
| AI descriptions (if used) | `docker compose --profile enrich ps` | `ollama` and `enricher` healthy, model pulled |
| Look | side menu, foot: **Look: Navy frame** / **Look: Control room** | the look you want to show; each browser remembers it |
| Screen | 1920x1080, browser zoom 100 %, notifications muted | |

---

## Start sequence

```powershell
# 1. Placeholder clips (only once; real clips replace them when footage exists)
uv run sitewatch-sim synth --out C:/cctv-data/clips

# 2. The stack: MediaMTX + simulator + Frigate + MQTT + site agent + console
docker compose --profile demo up -d --build

#    + phone push (docs/demo-push.md):
docker compose --profile demo --profile notify up -d
#    + AI descriptions (docs/demo-enrich.md):
docker compose --profile demo --profile enrich up -d

# 3. Wait until healthy (Frigate takes up to 3 minutes on a cold start)
docker compose --profile demo ps
```

Console: http://127.0.0.1:8080. Frigate UI (only if you need to show raw detections or draw
zones): https://127.0.0.1:8971, user `admin` (first-start password in `docker compose logs frigate`).

### Linux / Raspberry Pi: create the data folders first

On Linux, Docker creates missing bind-mount folders as `root`, and the `sitewatch` containers run
as uid 10001, so the console, agent and simulator cannot write. Before the first start:

```bash
DATA=/srv/cctv-data          # the SITEWATCH_DATA_DIR in .env
sudo mkdir -p "$DATA"/{db,media,archive,outbox,results,clips,ntfy,frigate}
sudo chown 10001:10001 "$DATA"/{db,media,archive,outbox,results,clips}
sudo chown 1000:1000 "$DATA"/ntfy   # the ntfy container runs as 1000:1000
```

(Docker Desktop on Windows does not need this.)

### DEMO_SITE_TIME (after-hours rules during a daytime call)

`.env`: `DEMO_SITE_TIME=23:00`. Every site's clock **starts** at 23:00 site-local time when the
site agent starts, then runs normally. The console labels these incidents **DEMO TIME** (the badge in the top strip and on the incident).

- The monitoring windows are 18:00-06:00, so the demo clock leaves the window **7 hours after
  the agent starts**. Restart the agent shortly before the call:
  `docker compose restart site-agent`.
- Empty `DEMO_SITE_TIME` = real time (always for a real deployment).
- Say it out loud: "the site clock is set to 11 pm so the after-hours rules apply during our
  call; in production it is the real time".

---

## Scripted scenario order

**Status: footage pending.** The manifest is empty (`clips: []`); the simulator plays
placeholder test patterns with no people in them, so today the recorded scenario shows the
plumbing (four sites online, cameras streaming, recordings) but produces no detections. The
order below is the script for when the wanted clips (`simulator/footage/README.md`, "Wanted
clips") are recorded, labeled and added to the manifest. File names are placeholders.

| # | Clip (placeholder) | Camera / site | What happens | Expected on screen |
|---|---|---|---|---|
| 1 | `con_yard_rain.mp4`, `con_yard_headlights.mp4` | con_yard / Construction B | rain, headlights sweep | nothing in the queue; counts go up in Noise vs alerts |
| 2 | `wh_dock_insect.mp4` | wh_dock / Warehouse A | spider at the lens | nothing in the queue; listed under dismissed with its reason |
| 3 | `con_yard_intruder.mp4` | con_yard / Construction B | person climbs the fence, walks to the equipment yard | **ALERT** CON-01 within seconds, sound, snapshot, clip |
| 4 | `wh_dock_door_entry.mp4` | wh_dock / Warehouse A | person enters a dock door after hours | **ALERT** |
| 5 | `ret_entrance_loiter.mp4` | ret_entrance / Retail C | person loiters over 2 minutes | **REVIEW** then (rule) escalation |
| 6 | `care_exit_night.mp4` (or the iPhone) | care_exit / Care D | someone leaves by the exit at night | **ALERT** |
| 7 | camera unplug (pause a stream) | ret_entrance | stream stops | camera shows offline within ~2 min, then recovers |

Play one clip on demand (the loop pauses and restarts around it):

```powershell
docker compose --profile demo stop sim
docker compose --profile demo run --rm --no-deps sim sitewatch-sim run --clip con_yard_intruder.mp4
docker compose --profile demo start sim
```

---

## What to say on each screen

Keep to what the system does. Avoid "never misses", "AI understands", "replaces guards".

The side menu, top to bottom: **Alerts**, **Live cameras**, **Live video**, **Noise vs alerts**,
**Audit**, **Results**, **Next phase**; at its foot the look switch, the signed-in user and
**Sign out**.

**The look switch** — at the foot of the side menu: **Look: Navy frame** (light, the default) or
**Look: Control room** (dark graphite, for a wall screen or a dim monitoring room). Click it once
during the call. "Same screens, same data, two looks: pick the one that suits the room. Each
browser remembers its own choice, so the wall screen stays in Control room while a supervisor's
laptop stays in Navy frame." In both looks ALERT is the only red and always carries the word
ALERT; REVIEW is amber with its word, so nothing depends on color alone.

**Alerts (`/`)** — the guard's one screen (first item in the side menu).
- Left: sites and cameras, online/offline. "Each site runs a small box (here: the laptop) that
  keeps working if the link to the monitoring center drops; it queues and replays when the
  link returns (tested with a 10-minute central outage)." Scope, if asked: the queue on the
  site box is durable across a central/link outage; it does not cover camera events that
  happen while the site box itself is down or restarting. A site whose box reports but has a
  camera down reads **Partly online** (neutral, not green).
- Middle: the queue. ALERT above REVIEW, newest first. "Only what passed the site's rules
  reaches the guard; everything else is counted and kept for audit, not thrown away."
- Right: the detail. Snapshot, clip, **why** (rule id, zone, time, score), actions:
  acknowledge, escalate with a note, false alarm with a reason. "Every verdict explains
  itself; the guard does not have to trust a black box."
- DEMO TIME label: explain it (see above).
- Top strip: tonight's counts (motion triggers → alerts · reviews), **Push on / Push off** and
  **Sound on**. Click the page once so the browser allows the ALERT sound.

**Live cameras (`/live`)** — a grid of refreshing pictures, one tile per camera, with the site
filter at the top. Each tile shows the newest picture and "updated N s ago"; a camera with an
open ALERT gets a red frame and an ALERT badge linking to the incident (REVIEW is amber). Click a
tile, or Tab to it and press Enter, to see it large; Escape closes. Say it plainly: these are
pictures, not video, refreshed about every 2 seconds (about 0.5 frames per second). The
console stores only each incident's snapshot and short clip; live pictures are memory only and
never stored; continuous recordings stay on the site box (Frigate) under its own retention, not
on this page. Tile states: "No live picture yet", "No recent picture" (older than 10 s, grayed),
"Picture unavailable" (the last picture request failed) and "Camera offline" (also shown for every
camera of a site box that has stopped reporting). Opening the page is written to the audit log. A site box only sends
fast pictures while someone has the page open; otherwise one per camera every 30 s, so the first
pictures can take a couple of seconds to speed up.

**Live video (`/video`)** — smooth live video per site: pick a site, one tile per camera,
about 1–2 seconds behind. On the laptop this is the demo's smooth-video moment; at a customer
it needs the site tunnel to reach the site box's video relay. At most 4 videos play at once
(a fifth tile shows `Play`, which stops the oldest). Video is relayed, not recorded: the console
stores none of it. If a stream fails the tile says "Video unavailable — showing live picture",
shows the live picture and tries again after 30 seconds. Opening the page is written to the
audit log.

**Noise vs alerts (`/noise`)** — motion triggers vs ALERT vs REVIEW vs dismissed, per site.
"This is the point of the product: how many raw motion events a guard would otherwise see,
and how many became alerts." Say "on our test footage" every time you quote a number.
The dismissed list shows each reason (insect, outside schedule, score below threshold...).

**Results (`/results`)** — the scored run against hand-labeled ground truth: caught, missed,
false alerts, time to alert. The page says "Measured on N labeled events in M clips – test
footage, not field data"; read that line out. With fewer than 5 real events a target shows
"Insufficient sample". Today the page shows "No scoring report yet": no labeled footage has
been scored (see "Scoring status" below). Say so rather than skip the page.

**Audit (`/audit`)** — every incident and every guard action with time and user, plus rule
changes and push delivery. "Who saw what, when, and what they did."

**Next phase (`/next-phase`)** — a clickable mockup, clearly labeled "not live": site setup by
site type, schedule and sensitivity. In the PoC, rules are YAML files the agent hot-reloads.
Use it to ask what their site types and schedules look like.
The **Find cameras** screen is a demo flow ("No network scan runs: the devices below are
examples"). Real discovery
(ONVIF on the site box) is a later build; cameras that do not answer a scan are added by hand.

*Who does what, by role* (switch the role selector at the top of the page): **Admin** sees every
tab and sets everything up: an Admin can add, change and remove users, sites, zones, rules and
alert routes (delete asks "Delete?" with Yes or Cancel on the page itself). **Supervisor** sees
Sites, Rules and Alert routing and can only change hours and sensitivity; every add, edit and
delete control is hidden for them (Users and Zones show "Admins only").
**Guard** only sees Login: guards work in the live console, not in setup.

*The three tabs that answer the customer's two questions:*
- **Zones** (draw a zone on a camera snapshot; a camera with no snapshot yet shows a labeled
  placeholder) and **Rules** (who, where, how long, when, result, sensitivity) answer "what
  counts as an alert here?". Read out the sentence on the Rules tab: anything that might be a
  person is never silently dropped; if a rule cannot decide, it goes to REVIEW.
- **Alert routing** answers "who gets messaged?": a list of routes. The two defaults are ALERT to
  Console, Phone push and Sound, and REVIEW to the Console, each escalating to a supervisor if
  nobody acknowledges (default 5 minutes). An Admin can add a route for chosen sites, people and
  channels, change its escalation time, or delete it. Deleting a user in Users removes them from
  every route; renaming a zone updates the rules that use it; deleting a site removes its zones,
  rules and routes from the view.

The "When" text on a rule is display only (the screen no longer says so on every field; the
banner's "Mockup: nothing is saved" covers it): editing it does not change when the rule is enforced.
Everything on these tabs is a mockup: nothing is saved and nothing is sent. The sites, cameras
and rules come from the real configuration (read-only). The users, the alert routing defaults
and the recipients are example data for the mockup, not configuration; do not present them as
what is set up today. Zone drawing in the mockup is mouse-only.

**AI descriptions (optional)** — `docs/demo-enrich.md`. A local vision model
(`qwen3-vl:2b-instruct`) writes one sentence per ALERT/REVIEW snapshot, labeled "AI
description — verify visually". It is slow on this laptop (~95 s per image on CPU), so it
appears well after the alert, and it is never on the alert path. Say: "a helper for the guard,
not a decision maker; it can be wrong".

**Phone push (optional)** — `docs/demo-push.md`. A self-hosted ntfy server pushes each ALERT to
the guard phone over Tailscale (encrypted). Have the phone visible on camera; sound on.

**iPhone as a live camera (optional)** — `docs/demo-iphone.md`. `FRIGATE_PROFILE=demo-phone`
and `SIM_SKIP_CAMERAS=care_exit` in `.env`; the phone's RTSP app becomes camera `care_exit`.
Walk past it to raise a live ALERT. Only film people who agreed.

---

## Switching to the customer's cameras (`FRIGATE_PROFILE=live`)

Only with **read-only** credentials for 1-2 test cameras (see `docs/customer-request.md`). Live
cameras **replace** simulated ones (at most four detection streams on this laptop).

1. **Tailscale on their side.** They install Tailscale on a machine on the camera network and
   either share that machine with our tailnet or (better) enable it as a **subnet router** for
   the camera subnet only (`tailscale up --advertise-routes=192.168.10.0/24`, approved in their
   admin console). No port forwarding on their recorder. On the laptop:
   `tailscale status` shows their machine; `tailscale ping <their machine>` answers.
2. **Sub-stream URL.** Ask for the camera's **sub-stream** (low resolution, e.g. 640x360,
   H.264 preferred). Typical forms (confirm with their make/model):
   Hikvision `rtsp://user:pass@IP:554/Streaming/Channels/102`,
   Dahua/Amcrest `rtsp://user:pass@IP:554/cam/realmonitor?channel=1&subtype=1`,
   Axis `rtsp://user:pass@IP/axis-media/media.amp?resolution=640x360`.
3. **Put it in `.env` only** (never in chat, a commit or the screen), in the slot of the site
   it replaces, e.g. `FRIGATE_RTSP_CON_YARD=rtsp://viewer:...@192.168.10.21:554/...`.
4. **Check it from the laptop:**
   `uv run --env-file .env sitewatch check-rtsp --env FRIGATE_RTSP_CON_YARD`
   (prints codec and resolution; credentials are redacted).
5. **Cameras you have no stream for:** comment out their blocks in `config/frigate/live.yml`
   (Frigate rejects an empty input path); those sites then show offline.
6. **Switch:** `.env` `FRIGATE_PROFILE=live`, then
   `docker compose --profile demo down` and `docker compose up -d` (no `demo` profile: no
   simulator). With a real-time site clock set `DEMO_SITE_TIME=` (empty) unless you want the
   after-hours rules during the day.
7. **Zones:** the live zones are provisional. Redraw them in the Frigate UI against the real
   view (`sitewatch-sim zones-edit --profile live` + `-f docker-compose.zones.yml`, as in
   `docs/demo-iphone.md`), copy the coordinates into `config/frigate/live.yml`.
8. **Adding a camera** beyond the four slots: add a `FRIGATE_RTSP_<NAME>` variable in `.env`
   and in the frigate `environment:` list of `docker-compose.yml`, a camera block in
   `config/frigate/live.yml`, and the camera (with its zones) under a site in
   `config/sites/<site>.yaml`. The agent hot-reloads sites; Frigate needs a restart.

### Fallback if live fails

Do not debug on the call. Say "their network/VPN needs a few minutes; here is the recorded
scenario", then: `.env` `FRIGATE_PROFILE=demo`, `docker compose --profile demo up -d`
(or keep the demo stack running in parallel beforehand and only switch the browser tab). The
iPhone profile is the second fallback for a live moment.

---

## Shutdown

```powershell
docker compose --profile demo --profile notify --profile enrich down
```

Stops everything, including Frigate's **recording** (disk use on C:); data and volumes are
kept (`C:\cctv-data`, named volumes). Do not use `down -v` unless you mean to delete Frigate's
database and the AI model. Put `NTFY_BIND` back to `127.0.0.1` after a phone demo.

---

## Scoring status (spec section 11 targets)

**Targets not yet measured on real footage.** The manifest has no clips yet (`clips: []`), so
there is no labeled run to score. The scoring pipeline itself is proven by the integration
test `tests/sim/test_score_integration.py` (run, label, score, report, `/results` page). Do not
quote recall, reduction or false-alert figures to the customer until this is done.

What has been measured on the stack (synthetic events, `tests/stack/test_resilience.py`):

- Central outage: an ALERT raised while the console was down for `SOAK_OUTAGE_S` (120 s in the
  default run; 600 s via env, the spec's 10 minutes) arrives after restart; the outbox drains;
  nothing dead-lettered. The 600 s (10-minute) run passed on the live stack
  (`SOAK_OUTAGE_S=600`: 3 passed in 11m40s, 2026-12-22/23, Task 15 report). This covers a
  central/link outage only; events published while the site agent itself is down are not
  queued.
- Camera disconnect: the camera shows offline, then online again after the stream returns.
- No secret value from `.env` appears in any container log.

To measure the targets:

```powershell
# 1. Record or source the wanted clips (commercial-use licence), originals in C:\cctv-data\clips\src
uv run sitewatch-sim prepare C:/cctv-data/clips/src C:/cctv-data/clips
# 2. Add each clip to simulator/footage/manifest.yaml and write labels/<clip>.yaml
#    (events with start_s, end_s, expected, alert_due_s); validate:
uv run pytest tests/sim -q
# 3. Fresh stack, demo clock, then play every clip once inside the compose network
#    (writes C:/cctv-data/results/run-<ts>.json when the last clip ends)
docker compose --profile demo up -d
docker compose restart site-agent
docker compose --profile demo stop sim
docker compose --profile demo run --rm --no-deps sim sitewatch-sim run --manifest simulator/footage/manifest.yaml
# 4. Wait ~2 minutes for incidents to close, then score (SITEWATCH_OPERATOR_PASSWORD in .env)
uv run --env-file .env sitewatch-sim score --run C:/cctv-data/results/run-<ts>.json --console http://127.0.0.1:8080
# 5. Open http://127.0.0.1:8080/results; record the figures here.
docker compose --profile demo start sim
```

(MediaMTX's RTSP port is not published to the host, so step 3 plays from a one-off `sim`
container.)

---

## Soak results (24 h)

**Result: PASS. The run was 13.1 h, accepted as a pass by the owner on 2026-12-24.**

The 24-hour run started 2026-12-23 at 13:43 UTC. After 13.14 h and 156 samples, the host ran critically low on memory and Claude Code stopped the sampler process. The containers kept running.

The owner accepted the 13.1 h window as the soak result. Summary (`C:\cctv-data\results\soak-24h.md`):

| service | restarts | end health | unhealthy samples | mem start / end / max MiB |
|---|---|---|---|---|
| console | 0 | healthy | 0 | 52 / 52 / 62 |
| frigate | 0 | healthy | 0 | 890 / 977 / 986 |
| mediamtx | 0 | healthy | 0 | 25 / 25 / 26 |
| mosquitto | 0 | healthy | 0 | 3 / 2 / 7 |
| sim | 0 | healthy | 0 | 82 / 82 / 83 |
| site-agent | 0 | healthy | 0 | 33 / 33 / 42 |

Outbox pending: max 5, 0 at the end. Dead letters: 0.

The containers were still healthy at 34 h of uptime (Frigate 23 h), but that time was not sampled.

**Follow-up: Frigate memory.** About 10 h after sampling stopped, Frigate's anonymous memory read about 2.05 GiB against its 2560 MiB cap. During the sampled window it grew by only about 7 MiB per hour. An hour of 5-minute readings is being taken to tell a leak from a one-off rise. Re-run a full 24 h soak on the recommended mini PC before any customer site goes live.

A 30-minute validation run of the sampler on this laptop is recorded in the Task 15 report.

The 24 h soak samples health only (restarts, health, outbox backlog, memory); the
camera-disconnect criterion is covered by the separate resilience test
(`tests/stack/test_resilience.py`), not by the soak.

How to run it:

```powershell
docker compose --profile demo up -d
uv run sitewatch-sim soak --hours 24 --out C:/cctv-data/results/soak-24h.csv
# summary: C:/cctv-data/results/soak-24h.md (rewritten after every 5-minute sample)
```

---

## Archive stack check

**Result: PASS (2026-12-25, Windows 11 laptop, Docker Desktop).**

Steps, as run:

1. Created `C:\cctv-data\archive` on the host. On Docker Desktop for Windows no `chown` was
   needed: the console (uid 10001) could write to `/data/archive` at once. This differs from
   the Linux steps above, which need the `chown 10001:10001`.
2. `docker compose --profile demo up -d --build`. `docker inspect sitewatch-console-1` showed
   `C:/cctv-data/archive -> /data/archive` (read-write).
3. Set `live_window_hours: 12` for `care-d` in `config/console/sites.yaml` (git-ignored) and
   ran `docker compose --profile demo restart console`. `load_sites` reported care-d at 12 h,
   the other sites at 24 h.
4. Created one labeled test incident, `care-d-a8-archive-stack-check` (REVIEW, rule `A8-TEST`,
   reason "A8 archive stack check: test incident, not a real event"), through the real ingest
   API with care-d's site key: the incident, a snapshot and a clip. Acknowledged it through the
   operator API.
5. Made it due with the mover's injected clock, not the system clock: a short script inside the
   console container built an `ArchiveMover` on the real stack DB and the mounted folders, with
   a clock 13 h ahead. Only care-d kept its sites.yaml window (12 h); every other site got a
   very large window, and a dry run confirmed the test incident was the only one due.
   `run_pass()` returned `moved=1, failed=0, error=None`.
6. Checked the move:
   - the snapshot and clip are in
     `C:\cctv-data\archive\care-d\2026\12\25\care-d-a8-archive-stack-check\`, and the
     incident's old `media\care-d` folder is gone;
   - `archived_at` is set; `/api/v1/archive/days` shows 1 REVIEW on 2026-12-25 for care-d;
     `/api/v1/archive/day/2026-12-25?site=care-d` lists the incident;
   - the Archive page shows it on the calendar, in the day list and in the detail
     (snapshot loaded, Archived badge);
   - **Download evidence** returned a zip that opens cleanly, with `snapshot.jpg`,
     `clip.mp4`, `details.txt` and `details.json`;
   - the audit has `archive moved`, `archive viewed` and `evidence downloaded` rows.
7. `docker compose --profile demo up -d --force-recreate console`. After the recreate the
   files, the calendar entry, the day list, the detail and the evidence download were all
   still there. Space used went up by exactly the size of the two test files.
8. Restored `sites.yaml` and restarted the console. All six services healthy.

Odd or worth knowing:

- **Warning: old demo incidents moved on their own.** The console's own mover ran its first
  pass at start and moved 19 incidents handled more than 24 hours earlier (push tests, enricher
  tests and other handled incidents on construction-b, retail-c and warehouse-a). This is the
  designed behavior for the 24 h window, not a side effect of the test, but after the first
  start with the archive feature those incidents are in the Archive, not in Recently handled.
  Any existing install that takes this update does the same; see the next point.
- **Warning: updating an existing install.** On the first start after the update, the console
  moves every incident handled longer ago than its site's console window into the archive. In
  the same pass it removes every handled incident first received more than 730 days ago, with
  its snapshot and clip, and audit entries older than 730 days. Before updating, take a backup
  of everything under `SITEWATCH_DATA_DIR`; only the backup can bring removed incidents back.
  On Linux, also create the archive folder and hand it to uid 10001 (Docker Desktop on Windows
  does not need this):

  ```bash
  DATA=/srv/cctv-data          # the SITEWATCH_DATA_DIR in .env
  sudo mkdir -p "$DATA"/archive
  sudo chown 10001:10001 "$DATA"/archive
  ```

- **The test incident's archive times are 13 h ahead.** Because the mover ran on the injected
  clock, the test incident's `archived_at` and the matching `archive moved` audit row carry a
  time 13 h after the real time. The test incident stays in the Archive, clearly labeled.
- A second Archive view within 10 minutes wrote no new `archive viewed` row, as designed (one
  per person and incident every 10 minutes). Each evidence download wrote its own row.
