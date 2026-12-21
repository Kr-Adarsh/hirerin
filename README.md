# Hirerin

An AI voice interviewer for first-round technical screens. Set the bar, share a link, then review what the candidate actually demonstrated.

> **Candidate:** “I'd check whether the order exists before charging.”
> **Rin:** “Suppose two requests both finish that check before either writes. What happens?”
> **Candidate:** “Right, that check alone isn't enough. I'd enforce a unique order key in the database.”

That correction should count. It should also leave a question open: what happens if the payment provider charged the card but the server lost the result?

Hirerin keeps both statements, separates demonstrated knowledge from missing evidence, and lets the reviewer jump from a claim to its exact transcript quote. This example is synthetic; hiring decisions stay with a person.

![hireRin application showing a synthetic interview report, supporting assessment summary and recruiter decision panel](docs/images/application-review.png)

## Explore without API keys

```bash
npm ci --prefix frontend
npm run dev --prefix frontend
```

Open [the synthetic report](http://localhost:3000/sample) or [the architecture walkthrough](http://localhost:3000/architecture). Both are public pages and work without starting an interview. The sample decision stays in your browser.

## Run the full application

Use Python 3.12+, Node 24 and PostgreSQL 18. The optional local database below is isolated from a system PostgreSQL installation.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-test.lock
npm ci --prefix frontend
npm ci --prefix tests
cp .env.example .env
```

In the ignored `.env`, set:

- `DATABASE_URL=postgresql://hirerin:local-test-only@127.0.0.1:55432/hirerin`
- `PUBLIC_ORIGIN=http://localhost:3000` and `COOKIE_SECURE=false` for local HTTP only.
- A generated `JWT_SECRET` of at least 32 characters, plus your Gnani, Groq and Gemini credentials. The [configuration template](.env.example) lists the provider settings and limits. Never commit credentials.

Generate a secret locally with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`. Then start these in three terminals, database first:

```bash
node tests/postgres.mjs
```

```bash
LOCAL_DEVELOPMENT_LOGIN=true .venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8100
```

```bash
npm run dev --prefix frontend
```

Open [localhost:3000](http://localhost:3000). Development sign-in works only on the permitted localhost origins. Google sign-in instead needs an OAuth web client with the callback `http://localhost:3000/api/auth/callback`. Production Compose disables development sign-in and requires HTTPS cookies.

Migrations and LangGraph tables are applied under a lock on API startup. Restarting preserves published plans, committed answers, original deadlines and queued evaluations. Stop with Ctrl+C; the local PostgreSQL data is persistent.

## Try one interview

1. Create a blank draft or choose the explicit backend example. Review criteria, five rating descriptions, weights and required questions. Optional Auto Configure accepts instructions and a text-based PDF, DOCX or TXT; a proposal fills a genuinely blank editable draft with an undo option. Existing drafts use selective review, and both generation and refinement preserve newer manual edits.
2. Save, review, then publish that exact revision. The published interview is read-only; Duplicate creates a fresh draft with settings only. Existing attempts and reports keep their frozen rubric.
3. Open the link in a separate browser context. Consent and check the microphone and speakers. Rin gives a short unscored welcome, then waits for spoken readiness or **Begin questions**; a brief optional introduction comes before technical questions. The original clock keeps running. Speak, pause, correct yourself and interrupt. Refresh reconnects the private attempt without repeating onboarding or resetting its clock; browsers that require an audio gesture show one Resume action. Unsaved speech may need continuing.
4. Finish and open the recruiter's report. Inspect coverage, follow a quote, and record a separate human decision. Incomplete assessment has no final score; historical rubrics retain their original labels.

## Verify the implementation

Default tests are offline. They reset only the dedicated `hirerin_test` database; never point `TEST_DATABASE_URL` at application or production data.

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check backend tests
npm run typecheck --prefix frontend
node tests/voice_playback.cjs
npm run build --prefix frontend
.venv/bin/python -m tests.browser_smoke
```

The browser smoke requires the local app and Chrome, uses synthetic setup data, and starts no paid interview. Live provider checks require explicit `HIRERIN_LIVE=1`; the reusable voice campaign has a durable launch ledger. Failed starts count. Do not reset the ledger or raise provider limits to obtain a passing result. Audio experiments and private reports are excluded from Git.

## Why these boundaries matter

The [engineering walkthrough](docs/architecture.md) follows a turn through acoustic and semantic completion, streaming speech, interruption, recovery and audited scoring. The [public architecture page](http://localhost:3000/architecture) keeps the visual overview short, including the proposed path to 10,000 concurrent interviews.

FastAPI owns audio and cancellation; LangGraph runs at turn boundaries. PostgreSQL owns committed evidence. Only the live interviewer speaks. The optional analyst remains off and experimental. Provider quotas, STT/TTS capacity and attempt ownership are separate limits, not interchangeable counts.

English is currently supported. The application runs one API process; synthetic isolation checks are not a production-capacity claim. Generated assessments can still overinterpret incomplete answers, so inspect their cited evidence. Human listening, external Google sign-in, HTTPS/WebSockets and provider retention policies remain release checks. Raw candidate audio is not retained; attempt records expire after 30 days or earlier recruiter deletion.

[Azure deployment instructions](deploy/README.md) cover Docker Compose, Caddy, the exact environment variables and remaining production checks. A public deployment and demo recording are separate release steps; no live URL or production benchmark is claimed here.
