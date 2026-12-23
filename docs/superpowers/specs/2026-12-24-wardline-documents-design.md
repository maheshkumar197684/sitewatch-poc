# Wardline sales and training documents — design

Date: 2026-12-23. Status: decisions made in conversation; awaiting approval of this document.

## Intent and why

Sell Wardline monitoring services to US businesses (construction, warehouses, retail, care homes) and train the people who use it. Every document comes in a version for non-technical readers and one for technical readers. They must look professionally produced, consistent with the redesigned console (`2026-12-24-wardline-console-redesign-design.md`), and stay true to what the product does.

## Decisions (user)

- Audience: US end customers; goal is to sell the service.
- Two editions each: **non-technical** (owners, site/operations managers, staff) and **technical** (customer IT/security, installers).
- Pricing: packages shown, **"Contact us for pricing"**, no prices.
- Selling model **both**: self-monitored and fully monitored by the user's monitoring center.
- Built **from source in the project** (approach A), re-generated with one command.

## Deliverables

| # | Document | Format | Reader |
|---|---|---|---|
| 1 | Product catalogue — Business edition | PDF, US Letter, ~8 pages | owners, managers |
| 2 | Product catalogue — Technical edition | PDF, US Letter, ~10 pages | IT, security, installers |
| 3 | Sales deck — Business | PPTX (editable), 16:9, ~12 slides | buyer meetings |
| 4 | Sales deck — Technical | PPTX (editable), 16:9, ~12 slides | IT review meetings |
| 5 | User guide (non-technical) | PDF + DOCX | customer staff and the user's monitoring operators |
| 6 | Admin and installation guide (technical) | PDF + DOCX | IT, installers |

## Packages (my naming; user may rename)

- **Wardline Alert** — self-monitored: AI person/vehicle detection on existing cameras, phone alerts with photo, the console, incident history.
- **Wardline Pro** — self-monitored: Alert + live cameras and live video, audit trail, custom zones and rules, multiple sites.
- **Wardline Guarded** — fully monitored: Pro + the user's operators watching around the clock and calling the customer or police per the customer's call list.

## Content rules

- **Only claim what exists today.** Mockup-only features (admin setup screens, user management, camera discovery, alert routing editor) are labeled **"Coming soon"**. No invented customers, testimonials, statistics, certifications or response-time guarantees; measured numbers only where the project has measured them (e.g. alert to console in about 2 s after the rule's wait), with the rule wait explained.
- **Privacy lead:** no facial recognition, no license-plate reading, no biometrics, no audio — stated plainly as a benefit (Illinois BIPA, Texas CUBI context, not legal advice). Data stays: incident snapshot and short clip on the console; continuous recordings on the site box.
- US English, US Letter, 12-hour times; placeholders for company legal name, website, email, phone, address in one data file.
- Screenshots are real console captures (light mode for print, Control room look where it illustrates night shifts) from the seeded e2e data, never stock art or AI-generated imagery; diagrams drawn as simple vector shapes in the brand palette.
- Same look as the console: navy `#0f2238`, white, grays, red only for alerts; IBM Plex Sans; no gradients, emoji or decorative icons.

## Approaches considered

- **A (chosen):** sources in the repo — HTML/CSS pages rendered to PDF with Playwright (already a dev dependency); PPTX generated with `python-pptx` (MIT); DOCX with `python-docx` (MIT); one command `uv run wardline-docs` writes everything to `dist/docs/` (git-ignored). Both are dev-only dependencies.
- B: hand-made Office files — drift from the console, screenshots fixed by hand.
- C: online design tools — uploads product material to an outside service.

## How it works

- `docs/wardline/content/*.md` (or YAML) holds the words per document; `docs/wardline/brand.yaml` holds names, contacts and package text; templates in `docs/wardline/templates/`.
- Screenshots come from `capture_screens.py` output; the build fails loudly if a referenced screenshot is missing.
- Each technical edition includes: architecture (site box with Frigate, agent, encrypted link to console), network requirements (outbound HTTPS only from the site box; cameras on RTSP; Tailscale for live video at remote sites), hardware sizing (4 streams per laptop-class box; accelerator or several boxes for 20+ cameras), data retention, security (site keys, operator sign-in, audit trail, CSP), and what is "Coming soon".

## Non-goals

Website, price sheets, contracts, legal privacy policy text, printing/vendor work, translations.

## Left to the builder

Page layouts, slide layouts, exact page counts within ±2, diagram style.

## Builder-check answers

1. **Sequencing (answered):** the console redesign is built first; its plan updates `tests/e2e/capture_screens.py` to write every page in both looks to named files (`<page>-navy.png`, `<page>-control-room.png`). Documents are built after it.
2. **Live video (answered):** Live cameras (refreshing pictures) is built. Live video (smooth video) is being built now; it is claimed as available only after its live check on the real stack passes — otherwise every document marks it "Coming soon". The build reads one flag per feature from `brand.yaml` (`available` / `coming_soon`) so this is one switch.
3. **What is built (my call, from the code):** multiple sites — built. Zones and rules — built, set up by Wardline staff during installation (Frigate zones + rule files), not yet customer self-service; documents say "configured for you" and the self-service editors are "Coming soon". The Guarded call list is an operating procedure of the user's monitoring center (agreed at onboarding), not a product screen.
4. **Numbers (my call):** sources of truth are README, docs/demo-runbook.md and measured results recorded in the repo (alert to console about 2 s after the rule's wait, measured 2026-12-23; rule waits from `config/rules/templates`). Sizing as the README states (Raspberry Pi 4 GB: 2–3 sub-streams; laptop-class box: 4 streams measured; 20+ cameras: accelerator or several boxes). No number without a source; each technical figure carries a footnote to its source.
5. **Placeholders (my call):** `brand.yaml` ships with bracketed placeholders (`[Company legal name]`, `[phone]`, …). The build succeeds but prints every unresolved placeholder and stamps "DRAFT" in the footer until all are filled.
6. **One content source (my call):** one structured content source per document feeds all renderers; the DOCX guides are styled, editable twins of the PDFs (same headings, text and screenshots, Word styles for headings/body/captions), not plainer copies.
7. **Clean machine (my call):** screenshots are produced from the seeded e2e data (no docker stack needed) and committed as PNG under `docs/wardline/screens/`; `uv run wardline-docs` runs on any machine with the dev dependencies and Playwright Chromium. The build checks that IBM Plex is embedded in each PDF and that page counts are within the target ±2.
