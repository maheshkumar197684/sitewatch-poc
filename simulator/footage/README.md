# Demo footage

Clips feed the four fake cameras (`wh_dock`, `con_yard`, `ret_entrance`, `care_exit`)
through MediaMTX. Only `manifest.yaml` and `labels/*.yaml` are committed; video files
never are.

- Originals: `${SITEWATCH_DATA_DIR}/clips/src`
- Prepared clips: `${SITEWATCH_DATA_DIR}/clips` (made by `sitewatch-sim prepare <src> <dst>`:
  H.264, 640x360, 15 fps, keyframe every 1 s, no audio)
- Placeholders: `sitewatch-sim synth --out ${SITEWATCH_DATA_DIR}/clips` writes
  `<camera>_synth.mp4` (test pattern). `sitewatch-sim run` plays these when the manifest
  has no clips (or with `--synth`). They prove the plumbing only; they contain no people.

Every clip must be free for commercial demo use.

## manifest.yaml

```yaml
clips:
  - file: con_yard_intruder.mp4   # relative .mp4 path inside the clips dir
    camera: con_yard              # one of the four demo cameras
    description: Person walks the perimeter fence at night
    licence: self-recorded        # self-recorded | pexels | pixabay | cc0
    source_url: ""                # page the clip came from; required unless self-recorded
```

## labels/&lt;clip stem&gt;.yaml

One file per clip, named after the clip file without `.mp4`. Times are seconds from the
start of the clip.

```yaml
events:
  - id: e1                 # unique within the file
    kind: real             # real (a genuine intrusion) | noise (rain, insect, headlights, animal...)
    description: Person climbs fence, walks to equipment yard
    start_s: 12.0          # >= 0
    end_s: 41.5            # > start_s
    expected: ALERT        # ALERT | REVIEW | DISMISSED
    alert_due_s: 20.0      # required for kind: real (>= start_s); null for noise
  - id: n1
    kind: noise
    description: Headlights sweep across the yard
    start_s: 50.0
    end_s: 54.0
    expected: DISMISSED
    alert_due_s: null
```

`uv run pytest tests/sim` validates the manifest and every label file
(`sitewatch.sim.footage.load_manifest` / `load_labels`).

## Wanted clips

Noise: insect or spider at the lens, rain, headlights, swaying trees, cat/dog/bird, a
passing car. Staged intruders: perimeter walk (`con_yard`), door entry (`wh_dock`),
loitering at an entrance for over 2 minutes (`ret_entrance`), someone leaving the care-home
exit at night (`care_exit`).

## Disk use

Frigate records the fake cameras into `${SITEWATCH_DATA_DIR}/frigate` (on C:). The demo
profile (`config/frigate/demo.yml`) keeps motion/alert/detection recordings for 1 day
(`live.yml` keeps the spec's 3 days).

- Synth clips: ~21 kbit/s per camera (static frame, a moving tile ~10 s per minute), so under
  ~1 GB/day for all four cameras even if every segment were kept.
- Prepared real clips: ~0.5-1 Mbit/s per camera at 640x360/15 fps. Clips with constant
  motion, looped, can reach 5-10 GB/day per camera, i.e. 20-40 GB/day for four.

Run `docker compose --profile demo down` when you are not demoing (data and volumes are
kept). Frigate prunes recordings older than the retention on its hourly cleanup.

## Scoring a real run

Once real labelled clips are in `manifest.yaml` (with a label file each) and the demo stack
is up (`docker compose --profile demo up`), score a run like this:

```bash
# 1. Play every clip once (no --loop), cameras in parallel. Writes results/run-<ts>.json
#    when the last clip ends. Do not stop it early: the run file is written at the end.
uv run --env-file .env sitewatch-sim run --manifest simulator/footage/manifest.yaml

# 2. Wait a minute or two so the last incidents close, then score against the console.
#    Needs SITEWATCH_OPERATOR_USER and SITEWATCH_OPERATOR_PASSWORD (the plain password,
#    not the hash) in .env; the password is never logged.
uv run --env-file .env sitewatch-sim score \
  --run "$SITEWATCH_DATA_DIR/results/run-<ts>.json" \
  --console http://127.0.0.1:8080 \
  --manifest simulator/footage/manifest.yaml
```

This writes `results/score-<ts>.json` and `.md` and prints their paths. Open
`http://127.0.0.1:8080/results`; it shows the newest `score-*.json`.

- `--console` should be `localhost` or a trusted network: the operator password is sent over
  plain HTTP. Do not point it at an untrusted network.
- Run the clips on the same machine as the console (or with synced clocks): latency compares
  the console's receive time with the run file's wall clock. Incidents from a site with a
  skewed clock are listed as "times approximate" and left out of the latency figures.
- The scoring window is the first clip's start minus 5 s up to now (`--until <ISO time>` to
  fix the end; it bounds incidents and motion triggers alike). Motion
  triggers and incidents from outside the run but inside that window are counted, so score soon after the run and do not run other footage meanwhile.
- A real event is caught when an incident on the same camera, at or above its expected
  verdict, overlaps the labelled span by up to 5 s either side. A REVIEW does not satisfy
  an expected ALERT. A false ALERT is an ALERT overlapping no real event (a noise event
  counts as no real event; the report names the noise event). Extra ALERTs on a real event
  beyond the one counted as its catch are reported as `duplicate_alerts`: not false, not
  rewarded, and they still count in `alerts` and so lower `reduction`.
- With fewer than 5 real events the recall target shows "insufficient sample", not
  pass/fail. The report always states "Measured on N labelled events in M clips - test
  footage, not field data". Do not quote these numbers as field performance.
- `reduction` is 1 - ALERTs / motion triggers (the spec's metric); `to_check_reduction` is
  1 - (ALERTs + REVIEW) / motion triggers, the honest "fewer items to check" headline.
