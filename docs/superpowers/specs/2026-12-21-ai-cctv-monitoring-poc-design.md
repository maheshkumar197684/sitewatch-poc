# AI CCTV Monitoring PoC: Design

Date: 2026-12-21
Status: Approved 2026-12-21

## 1. Intent

The customer is a **US security company** that monitors many client sites:
warehouses, construction sites, retail stores, care facilities and more. Today its
guards watch camera screens all evening and night. The cameras raise alarms on
plain motion, so a bee at the lens, headlights or a swaying branch all trigger
alarms that a person must check by hand. Because every site needs human eyes, the
company can only grow by hiring more people.

The product lets **AI do the watching and the first check**, so a person steps in
only when the AI raises something worth their attention. One operator can then
cover many more sites.

This PoC is a **demo for that prospective client**, presented by screen share on a
team call. It is also the **first version of the product**, so its code should be
built to last, not thrown away.

## 2. Goals

1. Show **noise filtered out**: for the same period, compare raw motion triggers
   (the old way) with AI alerts (the new way), for example "412 motion triggers →
   5 alerts". Every dismissed trigger can be inspected with its reason.
2. Show **nothing real missed**: every staged real event in the test footage is
   caught, and how long detection took is shown.
3. Show **multi-site operation**: 3–4 cameras from different site types (warehouse,
   construction, retail, care facility) feed one central guard console with one
   incident queue.
4. Show **guard workflow**: acknowledge, escalate, or dismiss as false alarm with a
   reason. Every action goes into an audit trail.
5. Show **per-site-type rule templates**: a new site starts from a template and is
   tuned, with no AI retraining.
6. Can run on the **customer's own cameras** during the call (read-only RTSP access
   over a VPN). Recorded footage is always available as a fallback.
7. **Ready for Raspberry Pi**: the same containers and code run on the laptop now
   (x86, CPU detection) and on a Raspberry Pi 5 with the Hailo-8L accelerator later
   (ARM64). The detector is a single config switch.

## 3. Non-goals (for this PoC)

- Actually deploying to a Raspberry Pi. We stay ARM64-compatible but don't test on a Pi.
- Face recognition, licence-plate recognition, identifying people.
- Fall detection, fire/smoke, PPE detection: shown as roadmap items only.
- Multi-tenant user accounts and billing. A single operator login is enough.
- Client-facing (end-customer) portal or reports.
- Mobile app, SMS or phone escalation. Console notifications only, with SMS/email
  as roadmap.
- High availability or clustering of the central console.

## 4. Anti-goals (a failure even if it technically works)

- **Silently discarding a possible person.** A missed intruder is far worse than an
  extra alarm. When unsure, the system creates a lower-priority **REVIEW** item,
  never a silent drop.
- **Black-box dismissals.** A dismissal with no reason a guard can read and check
  won't be trusted by a security company.
- **Sloppy security.** Exposing cameras to the internet, committing credentials, or
  showing unauthorised "public" cameras would destroy credibility with this buyer.
- **A demo that only works live.** If the network or the camera is quiet on the
  day, the recorded scenario must carry the whole demo.
- **Overstated numbers.** Metrics are presented as measured on our test footage, not
  as guarantees.

## 5. Constraints

| Area | Constraint |
|---|---|
| Dev machine | Windows 11 laptop, i7-8550U (4 cores), 16 GB RAM, Intel UHD 620, no NVIDIA GPU. |
| Runtime | Docker Desktop on WSL2. Intel GPU acceleration under WSL2 is unreliable, so plan for **CPU detection** at a low detect frame rate (about 5 fps) for 3–4 cameras. |
| Target hardware | Recommended hardware (owner decision 2026-12-24), not yet tested: an Intel N100 or N150 mini PC (16 GB RAM, SSD of 512 GB or more, wired gigabit Ethernet) at each site, detecting on its built-in Intel graphics with Frigate's OpenVINO detector. A Raspberry Pi 5 + AI HAT+ (Hailo-8/8L) is possible for very small sites, guidance only, not yet tested. All images must be multi-arch (amd64 + arm64). |
| Storage | Nothing in OneDrive. Code in `C:\Users\User\Documents\poc`. Video, recordings and databases in `C:\cctv-data`. |
| Privacy / US law | No face recognition or biometrics (Illinois BIPA, Texas, Washington). **Audio recording off**, because of wiretap and consent laws. Short retention by default. Snapshots and clips stay on-site/local. |
| Camera hardware | Vendor-neutral via RTSP/ONVIF. Note that many US buyers avoid Hikvision/Dahua (NDAA §889). |
| Secrets | Camera credentials only in a local `.env` / secrets file, never in git, never in logs. |
| Licensing | Everything we ship must allow commercial use. Frigate is MIT. **No Ultralytics (AGPL)** in the product. |
| Internet | Detection and rules work with no internet. Ollama is local too. |

## 6. Approaches considered

**A. Frigate at each site + our own rules engine and console (CHOSEN)**
Frigate does stream handling, reconnects, motion detection, object detection,
tracking, zones and recording. We build the product layer: rule templates,
verdict logic, multi-site incident queue, guard console, audit trail, metrics.
It is demo-ready fastest, Frigate already supports Raspberry Pi + Hailo, it's
MIT-licensed, and the effort goes into what becomes the product. Risk:
dependency on Frigate's event format. Mitigation: one adapter module translates
Frigate events into our own internal event type.

**B. Our own video pipeline (OpenCV + YOLO).** Rejected: weeks of rebuilding what
Frigate does before any product work. The best-known YOLO library is AGPL, which
conflicts with a commercial product. Hailo support would be ours to build.

**C. An existing video system's built-in AI, or a cloud video-AI service.**
Rejected: nothing that's yours to sell. Cloud sends client video off-site,
charges per camera, and conflicts with the local, Pi-based design.

## 7. Architecture

```
            ┌──────────────────── SITE NODE (one per site; Pi later) ────────────────────┐
 cameras ──►│ Frigate ──MQTT──► Mosquitto ──► site-agent                                 │
 (RTSP)     │  (detect, track,                 • adapter: Frigate → internal events      │
            │   zones, snapshots,              • motion trigger counter (old-way metric) │
            │   recordings)                    • rules engine → verdict                  │
            │                                  • local SQLite outbox (store-and-forward) │
            └──────────────────────────────────────────┬─────────────────────────────────┘
                                                       │ HTTPS: incidents + snapshots + heartbeats
                                                       ▼
            ┌──────────────────────── CENTRAL (security company) ────────────────────────┐
            │ console-api (FastAPI) + database ◄──► guard console (web UI, live updates) │
            │ optional: enricher (Ollama vision model → plain-English description)       │
            └────────────────────────────────────────────────────────────────────────────┘
```

For the demo, **everything runs on the laptop** with Docker Compose. One Frigate
instance can stand in for several "sites" by assigning each camera to a site in
site-agent config. The code must not assume a single site per Frigate, and must
not assume the site and the centre share a machine.

### 7.1 Site node

- **Frigate**: one per site. Cameras configured with zones (e.g. `perimeter`,
  `loading_dock`, `entrance`, `equipment_yard`, `exit_door`). Objects tracked:
  `person`, `car`, `truck`, `bicycle`, `motorcycle`, `dog`, `cat`, `bird`. Audio
  disabled. Detector: `cpu` (laptop) or `hailo8l` (Pi), selected by config.
- **Mosquitto**: local MQTT broker, authenticated, not exposed beyond the host.
- **site-agent** (Python 3.12):
  - **Adapter**: subscribes to Frigate's MQTT topics (`frigate/events`,
    `frigate/reviews`, `frigate/<camera>/motion`, `frigate/available`) and maps
    them to internal event types. All Frigate-specific knowledge lives here.
  - **Motion trigger counter**: counts motion OFF→ON transitions per camera. This
    simulates what a plain motion alarm would have raised, and is the "old way"
    number in the comparison.
  - **Rules engine**: evaluates each tracked-object event against the site's rules
    and produces a **verdict** (section 8).
  - **Outbox**: verdicts, snapshots and camera health are written to a local SQLite
    outbox first, then forwarded to central with retries. If central or the
    internet is down, nothing is lost.
  - **Heartbeat**: site and per-camera online/offline status every 30 s.

### 7.2 Central

- **console-api** (FastAPI): receives site submissions (authenticated per site
  with an API key), stores incidents, snapshots, audit log and metrics, and serves
  the console with live updates (server-sent events or WebSocket).
- **Database**: SQLite for the PoC, accessed through a thin repository layer so it
  can move to PostgreSQL later.
- **Guard console** (web UI): see section 9.
- **Clips** *(my call)*: the site never accepts inbound connections from central.
  When an ALERT or REVIEW incident ends, the site-agent fetches a short clip
  (about 10 s before to 10 s after, capped at about 30 s / 720p) from its local
  Frigate and uploads it through the outbox. The console shows "clip pending" until
  it arrives. The snapshot always arrives first.
- **Enricher** (optional, off by default): for ALERT and REVIEW incidents, sends
  the snapshot to a local Ollama vision model (e.g. Qwen2.5-VL 3B/7B) and attaches
  a one-paragraph description. It runs asynchronously, **never delays an alert**,
  and is labelled "AI description — verify visually". Shown as a premium add-on,
  because it won't run usefully on a Pi.

## 8. Verdict logic

Every Frigate tracked object ends in exactly one verdict, and every verdict is
stored with its reasons:

| Verdict | Meaning | Example |
|---|---|---|
| **ALERT** | Matches an active rule with high confidence. Goes to the top of the queue. | Person in `perimeter` zone, after hours, score ≥ 0.75, present ≥ 5 s. |
| **REVIEW** | Possibly important but uncertain. Lower priority, still visible to a guard. | Person-like detection with score 0.5–0.75, or a person seen only briefly, during monitored hours. |
| **DISMISSED** | Filtered out, with a readable reason. Counted and inspectable, not shown in the live queue. | "Motion only — no object detected", "Bird", "Car parked, not in a monitored zone", "Outside monitoring schedule". |

Rules for the safety bias:
- A `person` detection during monitored hours is **never DISMISSED**. It is at
  least REVIEW, unless a rule explicitly allows people (e.g. a staffed shift).
- Thresholds (score, minimum duration, zone) are per rule, so a site can be tuned.

### 8.0 Verdict lifecycle, incidents and schedules *(builder-check decisions, my calls)*

- **Verdicts can be raised, never lowered.** A tracked object gets a provisional
  verdict on its first Frigate update. It can go up (DISMISSED → REVIEW → ALERT) as
  evidence builds, e.g. once `min_duration_s` is met. It is final when Frigate
  ends the object. A verdict that was shown to a guard is never lowered
  automatically. The outbox sends upserts keyed by incident id.
- **Latency is measured from the moment a rule's conditions are met** (for example,
  after the 5 s or 60 s minimum duration has elapsed) to the incident appearing in
  the console. It is not measured from the moment the person first appears.
- **Incident = one camera, one burst of activity.** Tracked objects on the same camera
  are grouped into one incident while new activity continues within 60 s of the
  last. The incident's verdict is the highest verdict among its objects. Grouping
  across cameras is out of scope for the PoC. All headline numbers ("N alerts")
  count incidents.
- **Site monitoring schedule.** Each site config has a `monitoring_schedule` (in the
  site's time zone). During monitored hours, any `person` not matched by a rule
  becomes REVIEW ("person, no matching rule"), including people in zones no rule
  covers. Outside monitored hours, only rules that carry their own schedule fire.
- **Several rules match: the highest verdict wins**, and the incident lists all
  matched rules. An **allow rule** (e.g. a staffed shift) suppresses person
  verdicts only for its own cameras, zones and schedule, and the suppression is
  recorded as the DISMISSED reason.
- **"Old way" motion count.** A motion trigger is a Frigate motion OFF→ON
  transition per camera, with a **30 s re-arm window** (a new trigger counts only
  if 30 s have passed since the last one). This mimics a typical NVR motion alarm
  with a cooldown, and avoids inflating the number. The definition is shown in
  the UI next to the number. Where possible, we sanity-check it against the
  customer's real false-alarm counts.

- **Site setup and tuning in the demo (decided: option C).** Site and rule YAML files
  are **hot-reloaded** by the site-agent within a few seconds of a save. The change
  is shown in the console as a "rules updated" event in the audit trail. A
  **console settings screen** (pick a site type, adjust schedule and sensitivity) is
  *not built* for the PoC. It is presented as a clickable mockup / slide labelled
  "next phase".

### 8.1 Rules and site templates

Rules are YAML files, versioned in git. A rule has: `id`, `site_type`,
`cameras` (or all), `zones`, `objects`, `schedule` (in the **site's local time
zone**; US sites span several), `min_score`, `min_duration_s`, `verdict_on_match`
(ALERT/REVIEW), `priority`, `description`.

Starter templates:

| Site type | Rules |
|---|---|
| Warehouse | After-hours person anywhere; vehicle at loading dock after hours; person loitering at a door > 60 s. |
| Construction | After-hours person in perimeter or equipment yard; vehicle in equipment yard after hours. |
| Retail | After-hours person inside; person loitering at the entrance > 2 min after close. |
| Care facility | Person passing through an exit door at night (possible resident leaving). Falls are on the roadmap only. |

A site = site name + site type + time zone + cameras (with zones) + template +
overrides.

## 9. Guard console

One screen, built for an operator watching many sites:

```
┌ SiteWatch ───────────────────────────────── Tonight: 412 motion triggers → 5 alerts · 3 review ┐
│ SITES               │ INCIDENT QUEUE (live)                        │ INCIDENT DETAIL             │
│ ● Warehouse A  (2)  │ 🔴 ALERT  Construction B · Yard cam  23:42   │ [snapshot w/ bounding box]  │
│ ● Construction B(1) │    Person in equipment yard, 12 s, 0.91      │ [▶ clip]                    │
│ ● Retail C     (0)  │ 🟠 REVIEW Retail C · Entrance        23:37   │ Why: rule CON-01, after     │
│ ○ Care D  OFFLINE   │    Possible person, 0.62                     │ hours, zone=yard            │
│                     │ ...                                          │ AI description (optional)   │
│ [Noise vs alerts]   │                                              │ [Ack] [Escalate] [False ▾]  │
└─────────────────────┴──────────────────────────────────────────────┴─────────────────────────────┘
```

- **Sites panel**: status (online/offline per camera), count of open incidents.
- **Queue**: ALERT above REVIEW, newest first. Sound and visual cue on a new ALERT.
- **Detail**: snapshot with bounding box, short clip, the rule and reasons, optional
  AI description, actions: Acknowledge, Escalate (with note), Mark false alarm
  (with a reason from a list plus free text).
- **Noise vs alerts view**: per site and overall, motion triggers vs alerts vs review
  vs dismissed, with a browsable list of dismissed events and their reasons.
- **Audit trail**: every incident and every guard action with timestamp and user.
- **Demo results view**: for the recorded scenario, staged real events caught (with
  detection time) and missed. This is where the recall number comes from.
- Look: polished and dark-themed (suited to a control room), readable on a shared
  screen at 1080p.

## 10. Demo scenario

### 10.1 Recorded scenario (always works)

- A **footage library** of short clips, each with a **ground-truth label file**
  listing real events (start/end time, what happens) and pure noise.
- Clips cover: insect/spider at the lens, rain, headlights sweeping, trees moving,
  cat/dog/bird, a car passing, and **staged intruders** (walking a perimeter,
  entering a door after hours, loitering at an entrance).
- A **stream simulator** (MediaMTX + ffmpeg) plays clips as looping RTSP cameras,
  one per demo site.
- **Demo clock**: the site-agent can run with a simulated site time (e.g. "23:00
  local"), so after-hours rules fire during a daytime call. It is shown clearly in
  the UI as DEMO TIME. Real deployments always use the real time.
- **Scoring**: after a run, compare verdicts with ground truth to produce the demo
  results view (caught / missed / false alerts / detection latency).

### 10.2 Live scenario (if the customer provides access)

- Read-only RTSP credentials for 1–2 test cameras.
- Connected via **Tailscale** (or a similar VPN) between a machine at their site and
  the laptop. No port forwarding on their recorder.
- Credentials stored only in the local secrets file.
- Adding a live camera = one entry in config; it appears as another site.
- *(My call)* The laptop runs **at most 4 detection streams at once**. Live cameras
  **replace** simulated ones during the call (a config profile switch), not add to
  them. Detection uses the camera's **sub-stream** (low resolution, e.g. 640×360)
  where one exists. Ask the customer early for camera codec (H.264 vs H.265) and
  sub-stream availability.

## 11. Metrics and success criteria (measured on our test footage)

| Metric | Target |
|---|---|
| Staged real events caught (recall) | ≥ 95%, and 100% of staged intruders in the scripted demo run |
| Reduction from motion triggers to ALERTs | ≥ 90% |
| False ALERTs (ALERTs with no real event) | ≤ 5% of ALERTs |
| Time from event start to ALERT in console | ≤ 5 s on the laptop |
| Continuous run without manual intervention | 24 h, including a simulated camera disconnect and reconnect |
| Site ↔ central outage | No incident lost across a 10-minute central outage (outbox replay) |
| Audit coverage | 100% of incidents and guard actions logged |

## 12. Security baseline

- Secrets in a git-ignored `.env`; a `.env.example` documents the variables.
- MQTT broker requires authentication and binds to the Docker network or localhost only.
- console-api: operator login (single account for PoC, hashed password), site
  API keys for ingestion, CORS locked down, inputs validated (Pydantic), uploaded
  snapshots size- and type-checked.
- Containers run as non-root where the image allows it. Image versions pinned.
- No camera, recorder or Frigate UI port exposed beyond localhost.
- Retention: recordings 3 days, snapshots 14 days by default (configurable).
- Logging excludes credentials and RTSP URLs with embedded passwords.
- Security review (security-guidance / claude-security / code-review) before the demo.

## 13. Repository layout (proposed)

```
poc/
  docker-compose.yml          # laptop demo: frigate, mosquitto, mediamtx, site-agent, console-api, (ollama)
  .env.example
  config/
    frigate/config.yml        # cameras, zones, detector (cpu|hailo8l)
    sites/*.yaml              # site name, type, timezone, cameras, overrides
    rules/templates/*.yaml    # per site type
  site_agent/                 # Python package + tests
  console/                    # API (FastAPI) + web UI + tests
  simulator/                  # MediaMTX config, clip playlist, ground-truth labels, scorer
  docs/
```

Data (outside OneDrive): `C:\cctv-data\{frigate,clips,db}`.

## 14. Quality approach

- Test-driven development for the rules engine, verdict logic, adapter (with recorded
  Frigate MQTT payloads as fixtures), outbox replay and scoring.
- Integration test: run the stack on a short labelled clip and assert expected verdicts.
- End-to-end console tests with Playwright (queue updates, guard actions, audit log).
- Type checking (pyright), linting (ruff) and multi-agent code + security review
  before the demo.

## 15. Decided vs left to the builder

**Decided**: Approach A; site node + central split; verdicts ALERT / REVIEW / DISMISSED
with the never-drop-a-person rule; YAML rule templates per site type; motion-trigger
counting as the "old way" baseline; recorded scenario with ground truth + demo clock;
Tailscale for live cameras; no face recognition, audio off; nothing in OneDrive;
Python 3.12 / FastAPI / SQLite; multi-arch images.

**Left to the builder**: frontend framework and styling (must be polished, with live
updates); exact zone geometry per clip; exact Frigate tuning values (motion
thresholds, min area, object filters); choice of the Ollama vision model; internal
module structure; how to source footage (see open items).

## 16. Open items

- **Footage**: clips must allow commercial demo use (e.g. Pexels/Pixabay licence, or
  self-recorded). Insect-at-lens and staged-intruder clips will probably need to be
  self-recorded.
- **Demo date**: assumed about 2 weeks; plan the scope to that.
- **Customer camera access**: request read-only test cameras early.
