# Admin and setup mockup ("Next phase") — design

Date: 2026-12-23. Status: approved by the user in conversation. Size: small (short design).

## Intent and why

For the **customer demo**, show clearly *who controls what* in a production SiteWatch:
who creates users and passwords, who sets up sites, zones ("geo-fencing" = shapes drawn on a
camera picture, not GPS), and rules, what counts as an ALERT, and who gets messaged. The PoC
deliberately has a single operator login and file-based configuration (spec §3 non-goals,
§8 "option C"); this extends the existing `/next-phase` clickable mockup so the presenter
can move from "the live system" to "how your admin sets it up" without leaving the console.

## Goals

- A multi-screen clickable mockup under `/next-phase` inside the existing console, same look.
- Answer visually: who can do what (roles), what makes an ALERT vs REVIEW, who is messaged.
- Seed the mockup with the **real** sites and rules the live system uses, so it never
  contradicts what the demo does.

## Non-goals

- No real users, roles, permissions, password storage or second login. The real
  `operator` login and session are unchanged.
- Nothing is saved: no writes to the database, files or the site agent.
- No map / GPS geofencing.

## Anti-goals (failure even if it works)

- Anything a customer could mistake for a working feature: every screen carries the
  "Next phase — not live" banner; the mock login says any input works.
- Any wording implying identity recognition, "never misses", or AI decision-making.
- Any secret, password hash or RTSP URL appearing in the mockup or its page source.
- Breaking or slowing the live console, or adding a new published port.

## Approaches

- **A. Grow `/next-phase` inside the console (chosen by the user).** Same look and menu,
  can show real snapshots and real rules; costs a reviewed build after the 24 h soak.
- B. Standalone page (artifact). Faster and shareable, but a different look and no real
  snapshots; rejected for the demo flow.
- Real admin (logins, persistence, RBAC): ruled out — demo only, weeks of work.

## Decided by the user

Roles (presented as a proposal, accepted):

| Role | Who | Can |
|---|---|---|
| Admin | security company manager | users and passwords, sites, zones, rules, alert routing |
| Supervisor | shift lead | guarding hours and sensitivity for their sites, receives escalations, sees audit; no user management |
| Guard | desk operator | live console only: acknowledge, escalate, false alarm |

Screens (tabs under `/next-phase`, banner on every one, nothing saved):

1. **Login** — mock admin sign-in: user, password, "Forgot password" link, optional
   2-step code field; states that any input works (mockup).
2. **"Viewing as" switcher** — Admin / Supervisor / Guard; tabs a role cannot use are
   greyed out with a reason ("Admins only").
3. **Users** — list; "Add user" (name, email, role, sites, temporary password); reset
   password action.
4. **Sites** — name, site type (warehouse / construction / retail / care), time zone,
   guarding hours, cameras.
5. **Zones** — a snapshot from the site's camera; click points to draw a named shape
   (fence, door, yard).
6. **Rules** — who (person / vehicle), where (zone), how long, when → **ALERT** (message
   the guard now) or **REVIEW** (guard should look). Fixed note: "anything that might be a
   person is never silently dropped".
7. **Alert routing** — per site: which guards; ALERT → console + phone push + sound;
   REVIEW → console only; escalate to the supervisor's phone if not acknowledged in N
   minutes.

## Controller calls (the user may correct)

- Browser-only interaction (vanilla JS like the rest of the console, no new framework);
  state lives in the page and resets on reload.
- The existing site-setup mockup content (site type, schedule, sensitivity) is folded into
  the Sites / Rules tabs rather than kept as a separate page.
- **Real data seeding:** the console serves the mockup the current site files
  (`config/sites/*.yaml`) and rule templates (`config/rules/templates/*.yaml`), mounted
  read-only into the console container, as JSON embedded in the page (names, zones,
  schedules, rule fields only). A test asserts the mockup shows every real rule id.
- **Zone snapshot:** the newest stored incident snapshot for that camera if one exists,
  served through the existing authenticated media route; otherwise a neutral placeholder
  frame (labelled). Existing real zones from the Frigate demo config may be pre-drawn as
  an overlay if cheap; otherwise start empty.
- Pre-filled example users are obviously fictional (e.g. "Alex Admin", "Sam Supervisor",
  "Gita Guard") with `example.com` emails.
- The page stays behind the existing operator login (no new public route).
- Accessible: keyboard navigable tabs, labels on every field; works at 1920x1080 and 100 %
  zoom (demo screen).
- Build only after the 24 h soak ends (rebuild of the console image required).

## Left to the builder

Template structure, CSS, how the role switcher greys tabs, the drawing interaction,
JSON shape of the seed data, test layout (unit test for the seed endpoint/template, e2e
Playwright test clicking through every tab and role).

## Addendum 2026-12-23 — full create/edit/delete for Admin (user-approved)

The user, after clicking through the preview: "admin should be able to perform CURD on users, sites, zones, rules, alert routing". Design approved as presented ("yes, go ahead with the CRUD design"). Still a mockup: in-page state only, nothing saved, reload resets.

| Tab | Create | Edit | Delete |
|---|---|---|---|
| Users | Add user (exists) | name, email, role, sites; reset password | confirm; user also removed from alert routes |
| Sites | name, type (warehouse/construction/retail/care), time zone, hours, cameras | all of those, add/remove cameras | confirm; warning that its zones, rules and routes go too, and they are removed from the view |
| Zones | draw (exists) | rename, redraw | confirm; warning naming the rules that use the zone |
| Rules | Add rule (exists) | every field of any rule, incl. the real ones (marked `edited (mockup)`) | confirm |
| Alert routing | routes become a list: sites, verdict (ALERT/REVIEW), channels, people, escalation minutes; seeded with the two current defaults | any route | confirm |

- Delete confirmation is in-page (`Delete? Yes / Cancel`), keyboard reachable, not a browser dialog.
- Supervisor keeps only hours and sensitivity edits; every create/edit/delete control is hidden for Supervisor. Guard unchanged.
- Controller call: split `next_phase.js` (835 lines) into a shell plus one file per tab before adding CRUD, so each file stays readable.

### Addendum 2 — camera list for large sites (user-approved 2026-12-23)
User asked about sites with 20+ cameras and approved "yes, add the camera list to the mockup". The comma-separated cameras text box in the site add/edit forms becomes a camera list: one row per camera with an editable name (rename keeps its zones) and `Remove`, an `Add camera` input and button, and a `Search cameras` filter. Removing a camera asks `Delete?` (`Yes`/`Cancel`) and warns how many zones go with it and names any rule that would be left with no camera (an empty camera list would widen the rule). Renaming a camera updates rules that name it. The site card's camera table also gets a `Search cameras` filter. Admin-only, in-page state only, same constraints as before.

### Addendum 3 — "Find cameras" (user-approved 2026-12-23)
User asked whether cameras can be detected automatically; approved "yes, add the Find cameras screen to the mockup". Real discovery (ONVIF WS-Discovery + GetStreamUri on the site box) is a later build; this is the demo flow only.
- Admin-only `Find cameras` button on each site card. Clicking shows `Scanning the site network… (mockup)` for about 1.5 s, then a results table of fictional devices: address (192.168.10.x), device type (`IP camera (bullet)`, `IP camera (dome)`, `Recorder, 16 channels`), no real brand names; a device already on the site shows `Already added`.
- The admin ticks devices, edits a suggested name per device (same name rules as the camera list: non-empty, unique, `^[A-Za-z0-9_-]{1,64}$`), enters one camera login (user + password) and presses `Test login`: each ticked device shows `Reachable — 2 streams found (mockup)`, except one fixed example that shows `Login failed (mockup)` and cannot be added until retested.
- `Add selected` adds the reachable ticked devices as cameras of that site (in state; zones empty), clears the password field, and shows `N cameras added (mockup)`. The password is never shown, stored in state or put in the DOM after use.
- A note under the results: `Some cameras do not answer a scan (older models, or the standard switched off). Add those by hand in the camera list.`
- A banner line in the panel: `Mockup: no network scan happens.`
