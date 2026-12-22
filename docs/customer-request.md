# What we need from you (for a live test)

Thanks for the call. To run SiteWatch against one of your real cameras (instead of our test
footage), we need the items below. Nothing here requires changes to your recorder, port
forwarding or a firewall opening, and we only ever read video.

## 1. One or two test camera streams, read-only

- **RTSP access to 1-2 cameras** at a site where a short test is acceptable. Ideally one
  outdoor camera that sees night-time nuisance motion (lights, animals, weather) and, if
  possible, a door or perimeter.
- A **dedicated read-only (viewer/operator) account** on the camera or recorder, created for
  this test, which you can delete afterwards. Please not an admin account.
- Please send the username and password **separately** from this list (e.g. by phone or a
  password-sharing link), not in the same email.
- We keep credentials only in a local secrets file on the demo machine, never in code,
  chat or logs, and delete them after the test.

## 2. Camera details (per camera)

- **Make and model** (e.g. Hikvision DS-2CD2143G2-I) and the **recorder** make/model if the
  stream comes through an NVR.
- **Codec** of each stream: H.264 or H.265 (HEVC).
- Whether a **sub-stream** is available (a second, lower-resolution stream, e.g. 640x360 or
  704x480) and its RTSP path. We run detection on the sub-stream to keep CPU low.
- Frame rate and resolution of the main stream (for information).

## 3. A machine on site that can run Tailscale

- A small always-on computer on the camera network (Windows, macOS, Linux or a Raspberry
  Pi) where you can install **Tailscale** (https://tailscale.com), a free, encrypted
  point-to-point VPN.
- Ideally configured as a **subnet router for the camera subnet only**, so we reach just the
  test cameras. You can switch it off at any time; nothing else on your network changes.
- If Tailscale is not acceptable, tell us what remote access you already use for camera
  maintenance and we will adapt.

## 4. Your sites

- The **site types** you monitor (e.g. construction sites, warehouses/logistics, retail,
  care homes, car dealerships, utilities) and roughly how many of each.
- For each type: **monitoring hours** (e.g. 18:00-06:00, weekends), and what counts as an
  alarm (any person after hours? vehicles? loitering at doors?).
- The camera brands you see most across your customer base.

## 5. An example false-alarm night

- How many **alarms per night** an operator handles today (per site and per operator, if you
  have it), and roughly what share are false (insects, spiders, rain, headlights, animals,
  trees, shadows).
- If you can share it: an **export or screenshot of one busy night's alarm log**
  (anonymised is fine), or a few short clips of typical false alarms and one real event,
  with permission to use them for testing only.
- How alarms reach your operators today (monitoring software / alarm receiving centre,
  email, app) and how quickly you need to act on one.

## What you get back

- A short live session where your test camera appears as a site in the SiteWatch console,
  with the alerts, the noise count and the reasons for each decision.
- A written summary of what it caught and what it filtered on your camera, clearly marked as
  a short test on one or two cameras, not a field performance figure.
