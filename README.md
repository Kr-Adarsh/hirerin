# hirerin

An AI voice interviewer for first-round technical screens. A recruiter sets the criteria, shares one link and reviews an assessment grounded in candidate statements. Candidates join without an account.

The first priority is an attentive conversation: adaptive follow-ups, corrections, interruption, honest recovery and evidence a person can inspect. English is the only supported language in this release. Interview caps can be set up to 30 minutes.

> “I'd check whether the order exists before charging.”
>
> “Suppose two requests both finish that check before either writes. What happens?”
>
> “Right, that check alone isn't enough…”

That synthetic correction case runs through the harness. The report preserves the original answer, credits the correction and leaves untested guarantees open. Try `/sample` for an inspectable example, or `/architecture` to follow one interview from speech to evidence.

## Run locally

Requires Python 3.12+, Node 24 and PostgreSQL 18. The optional isolated local database below avoids changing a system PostgreSQL installation.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-test.lock
npm ci --prefix frontend
npm ci --prefix tests
cp .env.example .env
node tests/postgres.mjs
```

In `.env`, set `DATABASE_URL=postgresql://hirerin:local-test-only@127.0.0.1:55432/hirerin`, `PUBLIC_ORIGIN=http://localhost:3000`, `COOKIE_SECURE=false` and a generated JWT secret of at least 32 characters. Set the Gnani, Groq and Gemini credentials. Never commit `.env`.

```bash
# Generate locally and paste into the ignored .env; never share the result.
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Start the API and frontend in separate terminals:

```bash
.venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8100 --no-access-log
```

```bash
cd frontend
npm run dev
```

Open [localhost:3000](http://localhost:3000). PostgreSQL migrations and LangGraph checkpoint tables are applied on API startup under a migration lock. Restarting the API preserves plans, committed answers, deadlines and pending evaluations.

Google OAuth uses `openid email profile` and the callback `http://localhost:3000/api/auth/callback`. Configure an external Google OAuth web client and its authorized redirect URI. Signed-in users immediately have the recruiter workspace. No invitations or application-level approval are required. The application's JWT session is distinct from Google's ID token.

For private local development only, `LOCAL_DEVELOPMENT_LOGIN=true` enables a clearly labelled development sign-in. It is refused outside the localhost development origins and forced off by the production Compose configuration. It must never be enabled on a public preview.

## Use the product

1. Sign in and create a blank interview, or choose the backend example explicitly. Edit criteria, five rating descriptions and relative weights. Auto Configure accepts instructions, job text or a text-based PDF/DOCX/TXT; review a proposal, refine it and apply selected changes. Manual questions, qualifications and weights stay unless you accept their replacement.
2. Save and review the draft, then publish that exact revision. Published interviews are read-only; duplicate settings to make changes with a fresh link. Existing attempts retain their original plan and rubric.
3. Open the candidate link in a separate browser context. Consent, check the microphone and speakers, then start. Refresh offers the same private attempt and never resets its clock.
4. Speak, interrupt, correct yourself and finish. The receipt confirms saved committed answers while evaluation continues.
5. Open the attempt as its recruiter. New rubrics show a weighted score only with full assessment coverage; otherwise they show coverage, earned points and unresolved criteria. Legacy reports retain their original labels. Expand evidence, jump from quotes to original turns and record a separate human decision.

The landing page, `/architecture`, `/sample` and `/privacy` are public. The sample is explicitly synthetic. A share link grants no recruiter or report access.

## Verify

Default tests are offline and use an isolated `hirerin_test` PostgreSQL database. **The test fixture resets that database's public schema.** Never point `TEST_DATABASE_URL` at application or production data.

```bash
.venv/bin/python -m pytest -q tests
.venv/bin/ruff check backend tests
cd frontend
npm run typecheck
npm run build
```

With the local preview running and a Chrome installation available:

```bash
.venv/bin/python -m tests.browser_smoke
```

Live provider checks are explicit, bounded and use synthetic content:

```bash
HIRERIN_LIVE=1 .venv/bin/python -m tests.live_probe
HIRERIN_LIVE=1 .venv/bin/python -m tests.live_interview
HIRERIN_LIVE=1 .venv/bin/python -m tests.live_quality
HIRERIN_LIVE=1 .venv/bin/python -m tests.live_concurrency
```

Run live checks separately. The text harness paces cases across quota windows; use `QUALITY_CASES=pause,uncertain_stt,injection` for a bounded subset. A quota or protocol rejection fails the run.

Additional offline checks: `.venv/bin/python -m pytest -q -s tests/benchmark.py` compares simulated one/five sessions; `.venv/bin/python -m tests.process_recovery` kills/restarts an isolated test API through a browser connection.

The browser interview test injects synthetic speech into the actual AudioWorklet path. It exercises the speech services but does not replace a microphone and headphone check. Generated results and screenshots are excluded from Git.

## Engineering boundaries

- FastAPI owns sockets, audio, VAD, cancellation and playback. Audio never enters LangGraph.
- One controller writes interview progression. Background analysis is advisory, disabled by default and versioned by source turn and plan.
- PostgreSQL committed turns are authoritative; graph checkpoints do not replace the application record. Candidate requests and evaluation jobs are deduplicated.
- Only confirmed candidate text can support an assessment. Quotations are checked against stored turns; a separate model audit checks whether claims follow from the evidence.
- Model, STT, TTS and active-session limits are separate. Multiple authorized keys can be configured with explicit quota-pool identities; keys in one pool do not multiply capacity. Budget ledgers do not observe other applications using the same provider account. Keep other workloads accounted for during live measurements.
- No raw candidate audio is retained. Attempt transcripts, reports, diagnostics and checkpoints expire after 30 days from creation, or earlier recruiter deletion. A background sweep runs every five seconds. Interrupted deletion is retried after restart.

See [architecture](docs/architecture.md) for the design and recovery model. Docker Compose and Caddy configuration are included for HTTPS deployment.

## Current limitations

English is the only supported language. Background analysis is disabled by default. Current synthetic concurrency checks demonstrate isolated histories and recoverable reports, with remaining speech-recognition and model-output failures. These checks do not establish production capacity.

Before public use, verify HTTPS audio, Google sign-in and the configured providers' data-retention policies.

No screen monitoring, webcam analysis, resume parsing, coding IDE, calendars or cheating scores are included.
