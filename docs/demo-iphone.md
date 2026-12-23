# Demo with an iPhone as the live camera

In the demo the phone replaces the simulated `care_exit` camera of site `care-d` (rule CARE-01,
"person leaving through the exit door at night"). The other three sites keep playing clips.
Detection stays at 4 streams.

## 1. Install on the phone (not the laptop)

Install an iOS app that runs an **RTSP server with a username and password**, for example
iRTSP. Free alternatives exist, but check that they support a password before using them. The
laptop needs nothing extra beyond the stack (Docker, `uv`, `ffprobe`).

In the app:
- Join the **same Wi-Fi** as the laptop (not a guest network that isolates clients).
- Set a username and password.
- Hold or mount the phone in landscape.
- Set the resolution to **720p** if the app allows (lower CPU on the laptop).
- Start streaming and note the URL: `rtsp://user:password@<phone-ip>:<port>/<path>`.

## 2. Put the URL in `.env`

URL-encode special characters in the password (`@` as `%40`, `/` as `%2F`), and avoid `$`
(Compose interpolates it). Easiest: use a plain alphanumeric password.

Edit `.env` yourself. Never paste the URL into chat or a commit. It is a secret.

```
FRIGATE_RTSP_PHONE=rtsp://user:password@<phone-ip>:<port>/<path>
FRIGATE_PROFILE=demo-phone
SIM_SKIP_CAMERAS=care_exit
```

`SIM_SKIP_CAMERAS=care_exit` stops the simulator publishing a care_exit clip that nothing
would read (saves CPU). Keep the app in the foreground while you test.

## 3. Check the stream

```
uv run --env-file .env sitewatch check-rtsp --env FRIGATE_RTSP_PHONE
```

The URL is read from the variable, never from the command line. The output shows the URL with
its credentials hidden, whether the phone is reachable, the codec, size and fps, and whether
there is an audio track (recordings strip audio; none is stored). It exits non-zero with hints
if the phone is unreachable.

## 4. Start the stack

```
docker compose --profile demo up -d
```

Open the Frigate UI at https://127.0.0.1:8971 and confirm `care_exit` shows the phone view.

## 5. Draw the exit_door zone

The Frigate config is mounted read-only, so the UI cannot save zones by default. Use the
editable copy:

1. `docker compose --profile demo down`
2. `uv run --env-file .env sitewatch-sim zones-edit --profile demo-phone` (needs
   `SITEWATCH_DATA_DIR` from `.env`; copies the profile to
   `$SITEWATCH_DATA_DIR/frigate-edit/config.yml`; add `--force` to overwrite an earlier copy).
3. `docker compose -f docker-compose.yml -f docker-compose.zones.yml --profile demo up -d`
4. In the Frigate UI (Settings, Masks / Zones) draw `exit_door` on the phone's view and save.
5. Copy only the `zones:` coordinates of `care_exit` from
   `$SITEWATCH_DATA_DIR/frigate-edit/config.yml` into `config/frigate/demo-phone.yml`. Write
   `1` as `1`, never `1.000` (Frigate 0.18 mis-reads it).
6. `docker compose --profile demo down`, then start again **without** the override file.

Keep the phone fixed after drawing: if it moves, redraw.

## Demo time

CARE-01 is only active at night. The console shows the demo clock as "Demo time"; its start
comes from `DEMO_SITE_TIME` in `.env` (for example `23:00`), so the alert fires during the day.

## Mounting

Tripod or stand, on a charger, auto-lock off, Do Not Disturb on (a call or notification stops
the stream). Keep the app in the foreground.

## Privacy and legal

- Point the phone only at your own premises.
- No audio is recorded.
- Recordings are kept for 1 day in the demo profile.
- Do not film people who have not agreed.

## If the phone drops

Set `FRIGATE_PROFILE=demo`, clear `SIM_SKIP_CAMERAS`, and run
`docker compose --profile demo up -d`. The simulated care_exit takes over.

## Troubleshooting

- `check-rtsp` says unreachable: same Wi-Fi? App in the foreground and streaming? Auto-lock
  off? Credentials, port and path right? The phone's IP can change; re-read it in the app.
- `care_exit` offline in the console, or "No frames" in Frigate: run `check-rtsp` again, then
  `docker compose logs frigate` (Frigate hides credentials in its logs).
- High CPU: lower the app's resolution to 720p or less, and lower its frame rate.
- Zone not triggering: redraw `exit_door` on the current phone view (step 5).
- Compose complains about `FRIGATE_RTSP_PHONE`: it is optional; it only matters in the
  `demo-phone` profile.
