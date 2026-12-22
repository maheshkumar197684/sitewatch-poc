# AI descriptions (optional, profile `enrich`)

A separate `enricher` service asks a **local** vision model (Ollama, on the laptop) to describe
each REVIEW/ALERT snapshot in at most 3 sentences. The console shows the text under
"AI description — verify visually". It is a premium add-on, shown as such: it never delays an
alert (separate process, polled every 5 s, alerts and phone pushes go out without it), and it
does not run usefully on a Raspberry Pi.

## Model and licence

| | |
|---|---|
| Default `OLLAMA_MODEL` | `qwen3-vl:2b-instruct` (Ollama library, Q4_K_M, 1.9 GB) |
| Licence | **Apache-2.0** (commercial use allowed) |
| Source | Model card: https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct (`license: apache-2.0`); Ollama: https://ollama.com/library/qwen3-vl:2b-instruct (licence layer: Apache License 2.0) |
| Runtime | Ollama `ollama/ollama:0.40.25` (MIT) |

Checked and **not** used:

- `qwen2.5vl:3b` (the plan's first choice): **Qwen Research License**, non-commercial
  (`license_name: qwen-research` on https://huggingface.co/Qwen/Qwen2.5-VL-3B-Instruct). Do
  not use it for a commercial pitch.
- `qwen2.5vl:7b`: Apache-2.0 (https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct) but about
  6 GB; not measured, but the 4B already takes ~145 s per image here, so it would be slower.
- `qwen3-vl:4b-instruct`: Apache-2.0 (https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct).
  Better wording, but ~145 s per image here (vs ~95 s). Fine on a faster machine: set
  `OLLAMA_MODEL=qwen3-vl:4b-instruct` and `OLLAMA_TIMEOUT_S=240`.
- The bare tags `qwen3-vl:2b` / `qwen3-vl:4b` are the **thinking** variants: they spend the
  token budget reasoning and returned an empty answer. Always use an `-instruct` tag.
- `gemma3:4b`: Gemma Terms of Use (https://ai.google.dev/gemma/terms): commercial use is
  possible, but it is a custom licence with a flow-down prohibited-use policy and a remote
  restriction right. Not chosen to keep the dependency list to plain open licences.
- `moondream`: Apache-2.0 (https://huggingface.co/vikhyatk/moondream2). Small and fast, but
  not measured here; a fallback if CPU time matters more than wording.

## Run it

```
uv run sitewatch new-enricher-key          # adds ENRICHER_KEY + its hash to .env (if absent)
docker compose --profile demo --profile enrich up -d --build
docker compose exec ollama ollama pull qwen3-vl:2b-instruct    # once, ~1.9 GB
docker compose logs -f enricher            # "incident ... described in N s"
```

Until the model is pulled the enricher logs the pull command and spends no attempts.

## Measured speed (this laptop)

Intel Core i7-8550U (4 cores / 8 threads, 2017), 16 GB RAM, Docker Desktop (WSL2, 8 vCPU,
7.7 GB), Ollama limited to 4 CPUs (`OLLAMA_CPUS`), with the demo stack (Frigate, sim) running.
Synthetic 1280x720 night snapshots (from the e2e frame generator, no real people):

| Image | Seconds (end to end, warm model) |
|---|---|
| ALERT, person at yard fence | 99.6 |
| ALERT, person on dock | 92.0 |
| REVIEW, car | 94.5 |

**About 95 s per image** with `qwen3-vl:2b-instruct`; almost all of it is encoding the image
(~1200 image tokens: Ollama resizes internally, so sending a smaller JPEG does not help). The
first request after a start also loads the model (~11 s). One at a time, so a burst of
incidents is described over minutes: fine for a premium "after the fact" add-on, not a live
feature. A machine with a GPU would take a few seconds.

Example output (person at the yard fence):

> A person is standing in the yard, partially obscured by a red box indicating an 84% detection
> rate. The individual is positioned near a white fence, and there are no visible vehicles or
> open doors or gates.

## How it works and what it may do

- **Service key, not the operator login.** The console accepts `X-Service-Key` (argon2 hash
  in `SITEWATCH_ENRICHER_KEY_HASH`) on four routes only: `GET /api/v1/enricher/pending`
  (incident id, verdict, start time, attempts), `POST /api/v1/enricher/incidents/{id}/attempt`,
  `GET /api/v1/enricher/incidents/{id}/snapshot` (only while the incident still waits for a
  description) and
  `PUT /api/v1/incidents/{id}/description` (once per incident: a second one is 409). Operator
  routes refuse the service key; these routes refuse an operator session. Each description is
  audited as `ai description added` (actor `service:enricher`, model name). A key that is not
  43 characters long (the generated length) is refused before any argon2 work.
- **Order and age (R44)**: ALERTs before REVIEWs, then newest first, and only incidents the
  console received in the last `ENRICH_MAX_AGE_H` hours (default 6). At ~95 s per image (~38 an
  hour) a backlog of old REVIEWs would otherwise starve a fresh demo ALERT. Age and recency use
  the console's receive time, because `started_at` can be on a site's demo clock.
- **At most 3 attempts per incident**, counted in the console database, so restarting the
  enricher does not reset them. A failed incident waits 60 s before its next attempt, and
  other incidents go first meanwhile. Timeouts (`OLLAMA_TIMEOUT_S`: program default 120;
  `.env.example` and compose use 180 for this laptop) are logged and the loop carries on. A
  finished description is not thrown away on a console hiccup: the PUT is retried twice
  (2 s, 4 s) on a 5xx or connection error. The enricher healthcheck allows
  `OLLAMA_TIMEOUT_S + 180` seconds between loop cycles.
- **Prompt**: people, vehicles, actions, open doors/gates, at most 3 sentences; do not guess
  identity, age, gender, ethnicity or other appearance-based traits, do not describe faces,
  say when unsure; ignore the detector's boxes, labels and numbers drawn on the snapshot. The
  enricher also cuts the reply to 3 sentences / 1000 characters and strips control characters;
  the console strips them again.
- **The identity guard is prompt-only.** Nothing on the server checks the text for identity,
  age, ethnicity or appearance claims; a model can ignore its instructions. That is why the text
  is labelled "AI description — verify visually" and is never used for a verdict, a push or
  any decision.
- **Ollama is not published** to the host (compose network only) and runs as uid 1000 (a
  one-shot `ollama-init` container hands it the models volume; the image defaults to root).
