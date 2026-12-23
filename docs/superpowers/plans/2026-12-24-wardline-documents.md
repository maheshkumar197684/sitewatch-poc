# Wardline Documents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One command builds the Wardline catalogues (2 PDFs), decks (2 PPTX) and guides (2 PDF + 2 DOCX) from sources in the repo.

**Architecture:** Structured content (YAML per document) plus `brand.yaml` feed three renderers: Jinja2 HTML → PDF through Playwright Chromium, `python-pptx` for decks, `python-docx` for guides. Screenshots come from the committed `docs/wardline/screens/` (redesign plan Task R4).

**Tech Stack:** Python 3.12, Jinja2, Playwright (existing dev dependency), python-pptx (MIT), python-docx (MIT), pypdf (BSD) for checks — all dev-only.

**Spec:** docs/superpowers/specs/2026-12-24-wardline-documents-design.md (including its builder-check answers)

## Global Constraints

- Output to `dist/docs/` (add `/dist/` to `.gitignore`); command `uv run wardline-docs` (script entry `sitewatch.docs.build:main`).
- Deliverables, formats and targets (±2 pages/slides): catalogue-business.pdf 8 pp; catalogue-technical.pdf 10 pp; deck-business.pptx 12 slides; deck-technical.pptx 12 slides; user-guide.pdf/.docx; admin-install-guide.pdf/.docx. US Letter for PDF/DOCX, 16:9 for PPTX.
- Packages: Wardline Alert, Wardline Pro, Wardline Guarded (text per spec); every package shows `Contact us for pricing`.
- Feature flags in `brand.yaml` (`available` | `coming_soon`): live_cameras available; live_video coming_soon until its live check passes; admin_setup, user_management, camera_discovery, alert_routing_editor, self_service_zones_rules coming_soon. `coming_soon` renders the label `Coming soon`.
- Claims: only built features; no invented customers, testimonials, statistics, certifications or guarantees; every number in technical editions has a footnote to its repo source (README, docs/demo-runbook.md, `config/rules/templates`, measured 2026-12-23).
- Privacy lead in every edition: no facial recognition, no license-plate reading, no biometrics, no audio; console keeps incident snapshot and short clip only; continuous recordings stay on the site box. BIPA/CUBI mentioned as context with "not legal advice".
- Brand: navy `#0f2238`, white, grays, red `#c62828` only for alerts; IBM Plex Sans (fonts from the console's `static/fonts/`); no gradients, emoji, stock or AI-generated imagery; diagrams as simple vector shapes. PPTX/DOCX name the font `IBM Plex Sans` and ship the TTFs in `dist/docs/fonts/` with a README line; fallback Arial.
- Placeholders `[Company legal name]`, `[Website]`, `[Email]`, `[Phone]`, `[Address]` in `brand.yaml`; build lists every unresolved placeholder and stamps footer `DRAFT` while any remain.
- US English, 12-hour times. Never write secrets, real camera URLs or customer data into documents.

## Review Focus

1. A screenshot referenced by content is missing → build fails naming the file (no blank box).
2. A feature flagged `coming_soon` mentioned anywhere without the label → build check fails (scan rendered text for feature names vs flags).
3. PDF without embedded IBM Plex (font fallback) → build check fails.
4. Long package/feature text overflows a slide placeholder → check text frames fit (python-pptx: estimated lines × line height ≤ frame height) or auto-size is set.
5. Placeholders filled with `&`, `<` or quotes render correctly in PDF, PPTX and DOCX (escaping).

---

### Task D1: Build tool, brand data and checks

**Files:**
- Create: `src/sitewatch/docs/__init__.py`, `build.py` (`main() -> int`), `model.py` (Pydantic models: `Brand`, `Package`, `Feature`, `DocContent`, `Section`, `Slide`), `render_pdf.py` (`render_pdf(html: str, out: Path) -> None`), `render_pptx.py`, `render_docx.py`, `checks.py` (`check_pdf_fonts(path) -> list[str]`, `check_page_count(path, target, tol=2)`, `unresolved_placeholders(brand) -> list[str]`, `coming_soon_violations(text, brand) -> list[str]`)
- Create: `docs/wardline/brand.yaml`, `docs/wardline/templates/base.html.j2` + `print.css`
- Modify: `pyproject.toml` (dev deps python-pptx, python-docx, pypdf; script `wardline-docs`), `.gitignore`
- Test: `tests/docs/test_build.py`, `tests/docs/test_checks.py`

**Interfaces:**
- Produces: `load_brand(path) -> Brand`, `load_content(path) -> DocContent`, renderers taking `(DocContent, Brand, screens_dir, out)`; content YAML schema (sections with `heading`, `body` (markdown subset: paragraphs, bullets, bold), `screenshot`, `caption`, `feature` refs; slides with `title`, `bullets`, `screenshot`, `notes`).

- [ ] **Step 1: Failing tests** — every Review Focus line as a test on tiny fixtures (missing screenshot → `BuildError` naming it; coming_soon violation found; font check flags a PDF rendered with a non-Plex font; placeholder list and `DRAFT` footer; escaping of `A & B <C> "D"` in all three outputs); a smoke build of a 1-section fixture document produces PDF, PPTX and DOCX.
- [ ] **Step 2: Run** `uv run pytest tests/docs -q` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** focused then full suite, ruff, format, pyright → clean.
- [ ] **Step 5: Commit.**

### Task D2: Catalogues (business + technical)

**Files:** Create `docs/wardline/content/catalogue-business.yaml`, `catalogue-technical.yaml`, `docs/wardline/templates/catalogue.html.j2`; Test: `tests/docs/test_catalogues.py`

- [ ] **Step 1: Failing tests** — both build; page counts 8±2 / 10±2; package table has the three packages each with `Contact us for pricing`; privacy section present; technical edition has architecture diagram, network requirements, sizing, retention, security, Coming soon list; every number in technical has a footnote; checks pass except DRAFT.
- [ ] **Step 2–4:** Run → FAIL; write content (facts only from README, runbook, specs, rule templates) and template; run → PASS, full suite clean.
- [ ] **Step 5: Commit.**

### Task D3: Decks (business + technical)

**Files:** Create `docs/wardline/content/deck-business.yaml`, `deck-technical.yaml`, `docs/wardline/templates/deck-master.pptx` (generated by code if not hand-made); Test: `tests/docs/test_decks.py`

- [ ] **Step 1: Failing tests** — 12±2 slides each; title slide, problem, how it works, screenshots, privacy, packages (`Contact us for pricing`), next steps/contact; speaker notes on every slide; no text frame overflow (Review Focus 4); only brand colors used in shapes.
- [ ] **Step 2–4:** Run → FAIL; implement; run → PASS, full suite clean.
- [ ] **Step 5: Commit.**

### Task D4: Guides (user + admin/installation)

**Files:** Create `docs/wardline/content/user-guide.yaml`, `admin-install-guide.yaml`, `docs/wardline/templates/guide.html.j2`; Test: `tests/docs/test_guides.py`

- [ ] **Step 1: Failing tests** — user guide covers signing in, the two looks, the alert queue, acknowledging/escalating/false alarm, phone alerts, live cameras, audit, what "Coming soon" items mean; admin guide covers site box requirements and install, camera connection (RTSP), network (outbound HTTPS only; Tailscale for remote live video), configuration via `.env`/site and rule files (never secrets in documents — placeholders only), updates, backups, troubleshooting; DOCX has Word heading styles, the same headings and screenshots as the PDF.
- [ ] **Step 2–4:** Run → FAIL; implement; run → PASS, full suite clean.
- [ ] **Step 5: Commit.**

### Task D5: Final build and visual review

- [ ] Run `uv run wardline-docs`; controller opens every output (PDF pages rendered to PNG, PPTX via rendered slide images, DOCX via LibreOffice-free check of structure) and reviews against the brand and "not AI built" rules; defects become findings.
