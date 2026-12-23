# Demo: phone push for ALERTs (ntfy over Tailscale)

When an incident is first stored as **ALERT** (a new ALERT, or a REVIEW raised to ALERT), the
console sends one push notification to a phone. It goes through a **self-hosted ntfy server** on
this laptop (compose profile `notify`). The push is only a heads-up: the guard still handles
the incident in the console.

What the phone shows:

- **Title:** `Wardline · ALERT · <site name> · <camera>`, at high priority with a 🚨.
- **Body:** the rule, the top reasons, and the site-local time (`DEMO TIME` when the site runs
  on the demo clock; "times approximate" if the site clock was off).
- **Snapshot:** the JPEG is attached if it reaches the console within 15 s of the ALERT, and only
  while `NTFY_ATTACH_SNAPSHOT=true` (the default; see Privacy).

If the iPhone is the camera (docs/demo-iphone.md), a **second phone** should receive the push.
The same iPhone also works, but the RTSP camera app must stay in front, so you would only see
the banner.

**How the phone reaches the laptop: Tailscale.** ntfy speaks plain HTTP. On a shared Wi-Fi,
anyone on that network could read the phone's login, the alert text and the snapshot. So the
phone talks to the laptop over **Tailscale**, an encrypted private network (WireGuard) between
your own devices. Plain Wi-Fi is a fallback for when Tailscale is impossible, and you must
switch it on explicitly (see "Fallback: plain Wi-Fi" below).

## 1. Tailscale (once)

1. Install Tailscale on the **laptop** (https://tailscale.com/download, Windows) and sign in.
2. Install **Tailscale** from the App Store on the **phone that will receive the push**. Sign in
   with the **same account** and turn the VPN on (allow the VPN configuration when iOS asks).
3. On the laptop, get its Tailscale address: `tailscale ip -4`, e.g. `100.101.102.103`. It also
   appears in the Tailscale app on the phone, next to the laptop's name. The address belongs to
   the range 100.64.0.0/10 and stays the same across networks, so a change of Wi-Fi or a hotspot
   does not affect it.

   **CGNAT caveat:** some phone hotspots and mobile carriers also hand out addresses in
   100.64.0.0/10 (carrier-grade NAT) to the laptop's Wi-Fi adapter. Wardline treats every
   100.64/10 address as "Tailscale", so make sure the address comes from `tailscale ip -4`, or
   from the "Tailscale" adapter in `ipconfig`, and not from the Wi-Fi adapter. Binding ntfy to a
   CGNAT Wi-Fi address would expose cleartext HTTP on that network.

## 2. Laptop: settings (`.env`)

The push variables are documented in `.env.example`. Real secrets are already generated in your
local `.env`: the random topic (at least 24 characters, required), and the publisher and phone
accounts. The phone password is also in `C:\cctv-data\ntfy-phone-password.txt` (outside the
repo).

For the demo, publish ntfy on the Tailscale address:

```
NTFY_BIND=100.101.102.103
NTFY_BASE_URL=http://100.101.102.103:2586
```

`NTFY_BASE_URL` must match, character for character, the server URL you type into the phone.
ntfy builds the snapshot links from it, and iOS instant delivery matches on it.

Start (or restart) the stack with the notify profile:

```
docker compose --profile demo --profile notify up -d
```

The console must be (re)started after any change to the `NTFY_*` values; the command above does
that. The console header then shows **Push on**. Both ntfy and the console **refuse to start**
when `NTFY_BIND` is neither loopback nor a Tailscale address (unless you use the fallback below),
and always refuse `0.0.0.0`.

After the demo, set `NTFY_BIND=127.0.0.1` and `NTFY_BASE_URL=http://127.0.0.1:2586` again, and
run `docker compose --profile notify up -d ntfy console` (or `docker compose --profile notify down`).

## 3. Phone: the ntfy app

1. Install **ntfy** from the App Store (the publisher is Philipp Heckel). Keep **Tailscale
   connected** on the phone.
2. In ntfy, open **Settings → Users → Add user**:
   - Service URL: `http://<laptop-tailscale-ip>:2586` (exactly `NTFY_BASE_URL`)
   - Username: the `NTFY_PHONE_USER` value (default `guard-phone`)
   - Password: the contents of `C:\cctv-data\ntfy-phone-password.txt`
3. Tap **+** (subscribe to topic):
   - Topic: the `NTFY_TOPIC` value from `.env`
   - Turn on **Use another server** and enter the same `http://<laptop-tailscale-ip>:2586`
4. Allow notifications when iOS asks. If you missed the prompt, go to Settings → Notifications
   → ntfy → Allow Notifications.
5. Make sure the push is not silenced: turn off Focus / Do Not Disturb during the demo, or allow
   ntfy in the Focus mode (Settings → Focus → *mode* → Apps → add ntfy). You can also turn on
   **Time Sensitive Notifications** for ntfy, so a high-priority push breaks through a Focus.

The phone account can only **read** this one topic. The console's account can only **write**
it. Nobody can do anything without logging in.

## 4. Test

From the repo folder on the laptop:

```
uv run --env-file .env sitewatch push-test
```

It publishes to `NTFY_BASE_URL` (default `http://127.0.0.1:2586`), never to the
compose-internal `NTFY_URL`. It prints `push-test sent to http://<ip>:2586/<topic>: HTTP 200`, and the phone shows
"Wardline test" within a few seconds. Then play an intruder clip, or walk in front of the
iPhone camera. The ALERT appears in the console and on the phone. The Audit page records each
attempt: "push sent", "push failed", or "push deferred".

## Delivery guarantees

- **One push per incident.** The push is stored in the console database together with the
  ALERT, in the same transaction, and its state (pending → sent / failed) is persisted. Later
  upserts, guard actions and restarts never send a second one.
- **Retries.** A failure **before** the request reaches ntfy (connection refused or timed out),
  or an answer of 5xx or 429, is retried twice (after 15 s and 1 min). That makes 3 attempts in
  all, and none later than 10 minutes after the ALERT.
- **No retry when ntfy may already have it.** A timeout or a dropped connection **after** the
  request was sent is final ("outcome unknown"), so the guard never gets a duplicate.
- **No retry on other errors.** 401, 403 and similar errors are usually a configuration
  problem and are not retried.
- **Everything is audited.** Every attempt and every unexpected internal error is recorded in
  the Audit page.
- **Snapshot too big or over quota.** If ntfy rejects the attachment (413, a size or bandwidth
  limit, attachments disabled), the same push is resent at once **without** the snapshot.
- **Attachment budget.** Each site attaches at most 30 snapshots per hour. Further pushes from
  that site that hour are text-only, and this is audited once per hour.
- **Fairness.** If one site floods alerts, the others still get theirs: each site has its own
  small queue, and the queues are served in turn. Overflow is deferred, not dropped (audited once
  per push), and the sweeper picks deferred pushes evenly across sites.
- **Stop and restart.** On a normal stop, a send in progress gets up to 5 s to finish.
  - Pending pushes are sent after the console restarts.
  - A push still being sent when the console stopped is marked **failed** in the audit, not
    resent. The same applies to a send stuck for longer than the HTTP timeout plus 30 s.
  - The reason: ntfy may already have delivered it, and a duplicate alarm is worse than one
    visible, audited miss.

## Privacy

- **The iOS relay.** iOS does not let the ntfy app keep a connection to our server in the
  background. So our server sends a **poll request** to `https://ntfy.sh`
  (`upstream-base-url`). It carries only the **message ID** and a hash of the topic URL, never
  the title, text or snapshot. ntfy.sh wakes the phone through Apple's push service. The phone
  then fetches the real message, and the snapshot, from the laptop over Tailscale. For this the
  laptop needs internet access.
- **Snapshots are capability URLs.** ntfy serves an attachment (`/file/<id>.jpg`) **to anyone
  who has the link, without a login**. Topics and messages need a login; attachment files do
  not. This was verified live on v2.38.4 and in its source code. The ID is 12 random letters
  and digits (about 71 bits). It appears in the message, which needs the phone login, and in
  the iOS poll request. Over Tailscale, only your own devices can reach the server at all.
- **How long it is kept.** The snapshot shows a person. ntfy keeps it on this laptop for **at
  most 1 hour** (`attachment-expiry-duration`, `cache-duration`), under
  `C:\cctv-data\ntfy\attachments`, and then deletes it. The console keeps its own copy as usual.
- **The trade-off.** With snapshots, the guard sees what triggered it before opening the console. But
  for that hour, whoever obtains the link can fetch the image. If that is not acceptable, set
  `NTFY_ATTACH_SNAPSHOT=false` and restart the console: pushes are then text-only, and the
  snapshot stays in the console.
- **Licence.** ntfy (Apache-2.0 / GPLv2) runs as its own container. Wardline only sends it
  HTTP requests and does not include its code.

## Fallback: plain Wi-Fi (cleartext; avoid)

Use this only if Tailscale is impossible, and only on a network you control: **not** a café,
guest or shared Wi-Fi. Everything between phone and laptop travels **unencrypted**: the phone's
password (on every connection), the alert text and the snapshot. Anyone on that Wi-Fi can read
them.

1. Find the laptop's Wi-Fi IPv4 address: `ipconfig`, under "Wireless LAN adapter Wi-Fi",
   e.g. `192.168.1.20`.
2. In `.env`:

   ```
   NTFY_BIND=192.168.1.20
   NTFY_BASE_URL=http://192.168.1.20:2586
   NTFY_ALLOW_CLEARTEXT_LAN=true
   ```

   Without `NTFY_ALLOW_CLEARTEXT_LAN=true`, the ntfy container, the console and
   `sitewatch push-test` all refuse to run. The same check applies to `NTFY_URL` and
   `NTFY_BASE_URL`: loopback, Tailscale, the compose service `ntfy` and `https://` are fine;
   any other plain-HTTP address needs the flag. With it, each of them prints a
   `WARNING: CLEARTEXT LAN MODE` at every start. Never use `0.0.0.0`: it is always refused.
3. Follow steps 3 and 4 above with `http://<laptop-wifi-ip>:2586`; Tailscale is not needed on
   the phone.
4. After the demo, set `NTFY_BIND=127.0.0.1`, `NTFY_BASE_URL=http://127.0.0.1:2586` and
   `NTFY_ALLOW_CLEARTEXT_LAN=false` again.

## Troubleshooting

| Symptom | Check |
|---|---|
| ntfy or the console exits at start: "... is a LAN address" | `NTFY_BIND`, `NTFY_URL` or `NTFY_BASE_URL` is a plain-HTTP LAN address. Use `tailscale ip -4` (and `http://ntfy:80` for `NTFY_URL`), or the fallback above on purpose. |
| Console exits at start: "NTFY_TOPIC must be random and at least 24 characters" | Generate a topic (see `.env.example`), then update the subscription on the phone. |
| `push-test` says connection refused or timed out | `docker compose --profile notify ps`: is ntfy healthy? Are `NTFY_BIND` and `NTFY_BASE_URL` the laptop's current Tailscale (or Wi-Fi) IP? Is Tailscale running on the laptop? |
| `push-test` says HTTP 401 / 403 | The publisher user or password in `.env` changed while ntfy was running. Run `docker compose --profile notify up -d ntfy` (users are re-created from `.env` at every start). |
| The phone cannot add the server, or the subscription stays empty | Is Tailscale **connected** on the phone, with the same account as the laptop? In Safari on the phone, `http://<ip>:2586/v1/health` should show `{"healthy":true}`. In fallback mode: same Wi-Fi as the laptop, not mobile data, not a guest network (guest networks usually isolate clients). |
| Windows Firewall prompt when ntfy starts | Allow access on **Private networks only**. Never Public. Tailscale's adapter and your home Wi-Fi should be set to the Private profile. |
| It worked yesterday, not today | Tailscale was off on the laptop or the phone. In fallback mode: the laptop's Wi-Fi IP changed (DHCP); update `NTFY_BIND` and `NTFY_BASE_URL`, run `docker compose --profile notify up -d ntfy console`, and change the server URL in the phone app (user entry and subscription). |
| The push arrives late on iPhone | `upstream-base-url` needs internet access from the laptop (to ntfy.sh). Check that Focus is not holding it back. |
| Console header shows Push off | `NTFY_URL` is empty in `.env`, or the console was not restarted after setting it. |
| Push shows without the photo | The snapshot reached the console more than 15 s after the ALERT, ntfy rejected the attachment (Audit: `attachment_rejected`), the site used its 30 snapshots this hour (Audit: "push snapshot skipped"), or `NTFY_ATTACH_SNAPSHOT=false`. The snapshot is in the console either way. |
| Audit shows "push failed … final" | All retries failed, the error was a 4xx, or the console restarted mid-send. The incident is in the console as usual. |
