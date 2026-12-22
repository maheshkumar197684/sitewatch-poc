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
