# Demo: phone push for ALERTs (ntfy)

When an incident is first stored as **ALERT** (a new ALERT, or a REVIEW raised to ALERT), the
console sends one push notification to a phone. It goes through a **self-hosted ntfy server** on
this laptop (compose profile `notify`). The push is only a heads-up: the guard still handles
the incident in the console.

What the phone shows:

- **Title:** `ALERT · <site name> · <camera>`, at high priority with a 🚨.
- **Body:** the rule, the top reasons, and the site-local time (`DEMO TIME` when the site runs
  on the demo clock; "times approximate" if the site clock was off).
- **Snapshot:** the JPEG is attached if it reaches the console within 15 s of the ALERT.
  Otherwise the push goes without it, and the snapshot is only in the console.

If the iPhone is the camera (docs/demo-iphone.md), a **second phone** should receive the push.
The same iPhone also works, but the RTSP camera app must stay in front, so you would only see
the banner.

## 1. Laptop: settings (`.env`)

The push variables are documented in `.env.example`: `NTFY_URL`, `NTFY_TOPIC`, the publisher
and phone accounts, `NTFY_BIND`, `NTFY_BASE_URL`, `CONSOLE_PUBLIC_URL`. Real values are already
generated in your local `.env`. The phone password is also in
`C:\cctv-data\ntfy-phone-password.txt` (outside the repo).

For the demo, and only for the demo, let the phone reach ntfy over the Wi-Fi:

1. Find the laptop's Wi-Fi IPv4 address: `ipconfig`, under "Wireless LAN adapter Wi-Fi",
   e.g. `192.168.1.20`.
2. In `.env`, set:

   ```
   NTFY_BIND=192.168.1.20
   NTFY_BASE_URL=http://192.168.1.20:2586
   ```

   **Never use `0.0.0.0`.** That would publish ntfy on every network adapter, including VPN
   and virtual ones. `NTFY_BASE_URL` must match, character for character, the server URL you
   type into the phone. ntfy builds the snapshot links from it, and iOS instant delivery
   matches on it.
3. Start the stack with the notify profile:

   ```
   docker compose --profile demo --profile notify up -d
   ```

   The console must be (re)started after a change to the `NTFY_*` values:
   `docker compose up -d console`. The console header shows **Push: on**.

After the demo, set `NTFY_BIND=127.0.0.1` and `NTFY_BASE_URL=http://127.0.0.1:2586` again, and
run `docker compose --profile notify up -d ntfy` (or `docker compose --profile notify down`).

## 2. Phone: the ntfy app

1. Install **ntfy** from the App Store (the publisher is Philipp Heckel). On Android, use Google
   Play or F-Droid.
2. Open the app, then go to **Settings → Users → Add user**:
   - Service URL: `http://<laptop-wifi-ip>:2586` (exactly `NTFY_BASE_URL`)
   - Username: the `NTFY_PHONE_USER` value (default `guard-phone`)
   - Password: the contents of `C:\cctv-data\ntfy-phone-password.txt`
3. Tap **+** (subscribe to topic):
   - Topic: the `NTFY_TOPIC` value from `.env`
   - Turn on **Use another server** and enter the same `http://<laptop-wifi-ip>:2586`
4. Allow notifications when iOS asks. If you missed the prompt, go to Settings → Notifications
   → ntfy → Allow Notifications.
5. Make sure the push is not silenced: turn off Focus / Do Not Disturb during the demo, or allow
   ntfy in the Focus mode (Settings → Focus → *mode* → Apps → add ntfy). You can also turn on
   **Time Sensitive Notifications** for ntfy, so a high-priority push breaks through a Focus.

The phone account can only **read** this one topic. The console's account can only **write**
it. Nobody can do anything without logging in.

## 3. Test

From the repo folder on the laptop:

```
uv run --env-file .env sitewatch push-test
```

It prints `push-test sent to http://<ip>:2586/<topic>: HTTP 200`, and the phone shows
"SiteWatch test" within a few seconds. Then play an intruder clip, or walk in front of the
iPhone camera. The ALERT appears in the console and on the phone.

## How iOS gets the push, and privacy

- iOS does not let the ntfy app keep a connection to our server in the background. So our server
  sends a **poll request** to `https://ntfy.sh` (`upstream-base-url` in
  `config/ntfy/server.yml`). It carries only the **message ID** and a hash of the topic URL, never
  the title, text or snapshot. ntfy.sh wakes the phone through Apple's push service. The phone
  then fetches the real message, and the snapshot, from the laptop over the Wi-Fi. That is why
  the phone must be on the same network.
- The snapshot shows a person. It is kept by ntfy **on this laptop** for **3 hours**
  (`attachment-expiry-duration`), under `C:\cctv-data\ntfy\attachments`, and then deleted.
  Messages are also cached for 3 hours (`cache-duration`). The console keeps its own copy as
  usual.
- ntfy serves an attachment, like any `/file/<id>` link, to whoever knows its random ID, without
  a login. The ID is only in the message, which needs the phone login. It is also in the iOS poll
  request, but ntfy.sh cannot reach the laptop's private Wi-Fi address.
- ntfy (Apache-2.0 / GPLv2) runs as its own container. SiteWatch only sends it HTTP requests and
  does not include its code.

## Troubleshooting

| Symptom | Check |
|---|---|
| `push-test` says connection refused or timed out | `docker compose --profile notify ps`: is ntfy healthy? Are `NTFY_BIND` and `NTFY_BASE_URL` the current Wi-Fi IP? |
| `push-test` says HTTP 401 / 403 | The publisher user or password in `.env` changed while ntfy was running. Run `docker compose --profile notify up -d ntfy` (users are re-created from `.env` at every start). |
| The phone cannot add the server, or the subscription stays empty | The phone must be on the **same Wi-Fi** as the laptop. Not mobile data, and not a **guest network**: guest networks usually isolate clients. Try `http://<ip>:2586/v1/health` in Safari on the phone; it should show `{"healthy":true}`. |
| Windows Firewall prompt when ntfy starts | Allow access on **Private networks only**. Never Public. The Wi-Fi must be set to the Private profile (Settings → Network → Wi-Fi → *network* → Private). |
| It worked yesterday, not today | The laptop's IP changed (DHCP). Update `NTFY_BIND` and `NTFY_BASE_URL`, run `docker compose --profile notify up -d ntfy`, and in the phone app change the server URL in both the user entry and the subscription. |
| The push arrives late on iPhone | `upstream-base-url` needs internet access from the laptop (to ntfy.sh). Check that Focus is not holding it back. |
| Console header shows Push: off | `NTFY_URL` is empty in `.env`, or the console was not restarted after setting it. |
| Push shows without the photo | The snapshot reached the console more than 15 s after the ALERT. It is in the console. |
| Console log `push ... failed` | The console retries 3 times on 5xx, 429 and network errors, then records "push failed" in the Audit page. Other 4xx answers are not retried. |
