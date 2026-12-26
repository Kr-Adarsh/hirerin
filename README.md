<div align="center">

# HireRin

**A voice-first AI technical interviewer that listens, adapts, and shows its work.**

Set your rubric, share one link, and review every rating next to the candidate's exact words.

[Live app](https://hirerin.duckdns.org/) · [Sample report](https://hirerin.duckdns.org/sample) · [Architecture](docs/architecture.md) · [Deploy on Azure](deploy/README.md)

</div>

---

![hireRin landing page with interactive sample exchange](assets/hero.png)

## Why hireRin

Most automated screens turn a conversation into a checklist or a score you can't inspect. **hireRin** tries to feel like a real first-round call, while keeping every rating tied to what was actually said.

- **It listens like an interviewer.** Pauses, thinking out loud, self-corrections, and interruptions are handled without talking over the candidate.
- **Every quote is verbatim.** Instead of retyping messy speech-to-text output, evaluation picks numbered spans directly from the transcript and copies them word for word.
- **Unasked doesn't mean wrong.** Coverage and score stay separate, so anything that wasn't tested stays unassessed with a clear range instead of pulling the score down.
- **A person makes the call.** Publishing freezes the rubric so everyone gets judged on the same bar, and recruiter decisions live separately from the report.

## Inside the product

| Candidate onboarding | Evidence-linked transcript |
| :---: | :---: |
| ![Candidate onboarding and privacy consent](assets/candidate-onboarding.png) | ![Interactive waveform and quote-linked exchange](assets/sample-exchange.png) |
| *No account required. Clear disclosure before mic access, 30-day retention, and zero stored audio.* | *Corrections are credited while earlier reasoning and untested areas stay visible.* |

### The assessment report

![Sample assessment report showing partial coverage, critical flags, and separate human decision](assets/sample-report.png)

## How it works

![alt text](assets/overview.png)

| Area | How it works |
| --- | --- |
| **Turn detection** | Local Silero VAD + SmartTurn v3.2 (`COMPLETE` fastpath, `1.8s` `WAIT`, silent `listen` when a thought is unfinished) |
| **Live streaming & barge-in** | Provider-enforced dynamic JSON schema streamed with `spoken_text` last, response-scoped TTS, and generation-tagged interruption clearing |
| **Resilience** | Configurable `LIVE_INTERVIEW` routing (Groq default, Gemini fallback), jittered backoff honoring `Retry-After`, background completion review with staleness fencing, and silent capture-gap progression |
| **Scoring & evidence** | Numbered clause `span_ids` hydrated verbatim in Python, condition-level Gemini audit, and exact `Fraction` weighted `0–4` scoring |
| **Privacy & ownership** | Single-owner 30s leases, HTTP-only resume cookies, no raw audio saved, and automatic 30-day expiry or earlier recruiter deletion |

> Currently supports **English** interviews up to **30 minutes**, running as a single API process with private parallel sessions. See [docs/architecture.md](docs/architecture.md) for the full design walkthrough and scaling notes.

## Stack

`Python 3.12` · `FastAPI` · `LangGraph` · `PostgreSQL 18` · `Next.js 16` · `Silero VAD` · `SmartTurn v3.2` · `Gnani` · `Groq` · `Gemini` · `Docker & Caddy`

---

<details>
<summary><strong>Run locally & verify</strong></summary>

Requires **Python 3.12+**, **Node 24**, and **PostgreSQL 18** (or the isolated local database in `tests/`).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-test.lock
npm ci --prefix frontend
npm ci --prefix tests
cp .env.example .env
```

In `.env` (gitignored), configure:
- `DATABASE_URL=postgresql://hirerin:local-test-only@127.0.0.1:55432/hirerin`
- `PUBLIC_ORIGIN=http://localhost:3000` and `COOKIE_SECURE=false` *(local HTTP only)*
- A 32+ char `JWT_SECRET` (`python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`)
- Your Gnani, Groq, and Gemini keys (see [.env.example](.env.example))

Start the database, API, and frontend in three terminals:

```bash
# 1. PostgreSQL (port 55432)
node tests/postgres.mjs

# 2. Backend API (port 8100)
LOCAL_DEVELOPMENT_LOGIN=true .venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8100

# 3. Frontend (port 3000)
cd frontend
DEV_ALLOWED_ORIGINS="$(grep -E '^DEV_ALLOWED_ORIGINS=' ../.env | cut -d= -f2-)" \
  ./node_modules/.bin/next dev --hostname 127.0.0.1
```

Open [localhost:3000](http://localhost:3000). Google sign-in uses callback `http://localhost:3000/api/auth/callback`; production Compose disables development sign-in and requires HTTPS cookies.

**Offline checks** *(uses a dedicated `hirerin_test` DB)*:

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check backend tests
npm run typecheck --prefix frontend
node tests/voice_playback.cjs
npm run build --prefix frontend
```

Live provider checks require explicit `HIRERIN_LIVE=1`.

</details>

---

[Architecture walkthrough](docs/architecture.md) · [Azure deployment guide](deploy/README.md) · [Live app](https://hirerin.duckdns.org/) · [PolyForm Noncommercial License 1.0.0](LICENSE)
