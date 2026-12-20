# One-VM production deployment

Target: Azure Ubuntu 24.04 **x64**, 2 vCPU / 4 GB RAM, Docker Engine with the Compose plugin, and Caddy. Run **one API container with one Uvicorn worker**. In-process voice admission and inference slots are not a multi-worker architecture.

Only Caddy publishes ports. The browser uses one HTTPS origin for pages, `/api/*` and `wss://…/api/candidate/…/voice`. API, Next and PostgreSQL remain on the private Compose network.

## Environment

Create `.env` from `.env.example` on Azure if it does not already exist; do not overwrite an existing file. Keep it out of Git and readable only by the operator (`chmod 600 .env`). Configure these values:

```dotenv
PUBLIC_HOST=interviews.example.com
POSTGRES_PASSWORD=<generated-URL-safe-password>
JWT_SECRET=<generated-secret-at-least-32-characters>
GOOGLE_CLIENT_ID=<Google-web-client-id>
GOOGLE_CLIENT_SECRET=<Google-web-client-secret>
GNANI_API_KEY=<speech-provider-key>
GROQ_API_KEY=<interviewer-and-independent-audit-key>
GEMINI_API_KEY=<evaluation-and-fallback-key>
```

Generate the password and JWT secret **separately**, for example with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`. Use URL-safe characters in `POSTGRES_PASSWORD` because it is embedded in the internal PostgreSQL URI. Keep `JWT_SECRET` stable across restarts to preserve signed sessions.

Compose derives `PUBLIC_ORIGIN=https://PUBLIC_HOST` and the internal `DATABASE_URL`. It overrides local `.env` values for those two settings and forces `COOKIE_SECURE=true`, `LOCAL_DEVELOPMENT_LOGIN=false`, and `TRUST_PROXY_HEADERS=true`. A copied local/tunnel URL therefore cannot silently become the production callback. `PUBLIC_HOST` must be a hostname only, with no scheme, port or path.

These settings have suitable defaults; normally leave them unchanged:

| Variable | Default / purpose |
| --- | --- |
| `TRUSTED_ORIGINS` | Blank: only the canonical public origin. Optional extra exact HTTPS origins, comma separated; no wildcards or paths. This is shared by CORS, CSRF and WebSockets. |
| `COMPOSE_PROJECT_NAME` | `hirerin`; keep stable to reuse the same named volumes. |
| `WEB_BACKEND_URL` | `http://api:8100`, passed to the Next build and runtime. Rebuild web after changing it: Next rewrites are compiled during build. |
| `API_UPSTREAM` | `api:8100`, Caddy's API destination. |
| `WEB_UPSTREAM` | `web:3000`, Caddy's page/static-asset destination. |
| `HTTP_PORT`, `HTTPS_PORT` | `80`, `443`; retain these for a direct Azure VM deployment and automatic certificate issuance. |
| `WEB_BUILD_NODE_OPTIONS` | `--max-old-space-size=1536`; limits Node's build heap on the 4 GB VM. |
| Provider models, quotas, admission and voice settings | Retained from `.env.example`; do not raise limits to work around provider quota failures. Analyst remains disabled by default. |

`BACKEND_URL`, `PUBLIC_ORIGIN`, `DATABASE_URL` and `DEV_ALLOWED_ORIGINS` in `.env` also support direct local development. The Node 24 dev command loads the repository `.env`; development origins are used only by `next dev`. Production images contain neither `.env` nor a personal development hostname. Container health probes use their own loopback interfaces, not public localhost endpoints.

## DNS, HTTPS and OAuth

Point the canonical hostname's DNS A record at the VM's stable public IPv4 address. Add an AAAA record only if IPv6 actually reaches this VM. Allow inbound TCP **80 and 443** in Azure networking and the host firewall; keep database/API/web ports private. Runtime needs outbound DNS and HTTPS for certificate issuance, OAuth and providers. Docker installation instructions: [Ubuntu Docker Engine](https://docs.docker.com/engine/install/ubuntu/).

Caddy obtains and renews the public certificate and redirects HTTP to HTTPS. Its `/data` and `/config` directories are named volumes. Caddy forwards WebSocket upgrades automatically; there is no short proxy read timeout that cuts off an interview. Reloading/restarting the proxy can still disconnect a call; use the existing bounded recovery behavior.

Configure a Google **Web application** OAuth client with:

- Authorized JavaScript origin: `https://<PUBLIC_HOST>`.
- Authorized redirect URI: **`https://<PUBLIC_HOST>/api/auth/callback`**.

The API uses that exact callback for authorization and token exchange; it never infers the callback from incoming proxy headers. Recruiter, OAuth and candidate-resume cookies remain Secure, HttpOnly and SameSite=Lax; the CSRF cookie is Secure and intentionally readable by the client. Extra trusted origins do not change the canonical OAuth callback or turn host-only cookies into cross-site sessions. Prefer the single-origin setup.

Caddy overwrites `X-Hirerin-Client-IP` with its direct client's address. Only the private API trusts this header in Compose; Uvicorn's generic forwarded-header processing is disabled. This configuration assumes Caddy is directly reachable from clients, without another CDN/load balancer in front. A different proxy chain needs an explicit trust review.

## Build and start

From the repository root on Azure, after Docker/Compose, DNS and `.env` are ready:

```bash
docker compose config --quiet
# Build sequentially to avoid competing build heaps on a 4 GB VM.
docker compose build api
docker compose build web
docker compose up -d
docker compose ps
```

These commands are deployment instructions; the audit does not execute them against Azure. Configuration errors for a missing public hostname, database password or JWT secret fail before startup. Use `config --quiet` rather than printing a resolved configuration containing secrets.

The API image uses pinned Python dependencies, installs the native C++ runtime required by ONNX, and checks both bundled CPU models at image build time. No model download is needed at runtime. Next uses `npm ci` and its standalone output, including public fonts and static assets; the runtime image runs as the unprivileged Node user. The API also runs unprivileged.

The database health gate precedes API startup. `Store.open()` applies the bundled idempotent SQL migrations under a PostgreSQL advisory transaction lock; LangGraph initializes its tables before API readiness. The web health gate then precedes Caddy. There is no separate migration service or extra API worker.

## Persistence and acceptance

PostgreSQL 18 mounts **`postgres_data:/var/lib/postgresql`** (its version-aware parent directory), not the older `/var/lib/postgresql/data` layout. It retains plans, attempts, confirmed turns, reports, evaluation jobs and quota accounting. Raw candidate audio is not persisted. Caddy certificate/account state is retained separately. Logs rotate at 10 MB × 3 files per service.

Keep the Compose project name and volume names stable. Ordinary restarts/recreates reuse these volumes; **do not use `docker compose down -v`** for an update. Back up the database before changing images or schema; reverting source does not undo data changes. This audit introduces no database migration or volume relocation.

Before opening to candidates: verify the public health endpoint and HTTPS redirect, real Google sign-in/cookies, microphone permission, a spoken interview with interruption, WebSocket reconnect and final report. A restart must preserve the attempt and original deadline; unconfirmed speech may need repeating. The 2 CPU / 4 GB target is not a measured five-interview capacity guarantee.

Local audit: real Compose interpolation and Caddy configuration validation, clean Next production build, locked-dependency checks and offline origin/CSRF/WebSocket regressions. Actual Docker image builds, public certificate issuance, Azure networking and live OAuth/provider/device checks must still run on the target: this workstation has no Docker daemon.

References: [Caddy reverse proxy/WebSockets](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy), [PostgreSQL image volume layout](https://github.com/docker-library/docs/tree/master/postgres), [Next self-hosting](https://nextjs.org/docs/app/guides/self-hosting), [FastAPI CORS](https://fastapi.tiangolo.com/tutorial/cors/).
