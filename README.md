# MiniOps – Containerized Service Health Monitoring Platform

MiniOps is a beginner-friendly, professionally structured DevOps learning project that demonstrates multi-container Docker architecture using Python, FastAPI, a standalone background worker, and PostgreSQL.

## 1. Project Overview

MiniOps lets you register external websites or APIs over a REST API. A separate worker container periodically checks each enabled target with HTTPX and records availability, HTTP status code, latency, error details, and UTC timestamps in PostgreSQL.

Interactive API documentation is served directly by FastAPI Swagger UI at `/docs`—no separate frontend is needed.

## 2. Problem Statement

Teams running multiple websites and APIs need to know quickly whether their endpoints are reachable and how fast they respond. Putting monitoring loops directly inside a web API couples request handling to slow outbound HTTP calls. MiniOps solves this by separating:

- The **API** (fast CRUD operations and history queries)
- The **worker** (periodic outbound health checks)
- The **database** (durable state shared between both processes)

## 3. Architecture Explanation

MiniOps runs **three separate containers** connected over a private Docker Compose bridge network (`miniops_net`):

1. **`api`** — FastAPI + Uvicorn server, exposed on host port `8000`.
2. **`worker`** — Independent Python polling loop (`python -m worker.main`), reusing the exact same custom Docker image (`miniops-app:latest`) with an overridden command.
3. **`db`** — Official `postgres:16-alpine` image, reachable only inside `miniops_net` at `db:5432`, backed by the named volume `postgres_data`.

See [docs/architecture.md](docs/architecture.md) for Mermaid diagrams and sequence flows.

## 4. Technology Stack

- **Python 3.12**
- **FastAPI** + **Uvicorn** (REST API & Swagger UI)
- **SQLModel** (ORM / models over SQLAlchemy)
- **PostgreSQL 16** + **Psycopg 3** (`psycopg[binary]`)
- **HTTPX** (outbound health-check client)
- **Pydantic Settings** (environment variable configuration)
- **Pytest** (automated tests)
- **Docker** & **Docker Compose**

## 5. Project Directory Structure

```text
miniops/
├── app/
│   ├── __init__.py
│   ├── config.py        # Pydantic settings loaded from environment / .env
│   ├── database.py      # Lazy SQLAlchemy engine, sessions, init_db, readiness check
│   ├── models.py        # SQLModel tables: monitored_services & check_results
│   ├── schemas.py       # API request/response schemas and validation
│   ├── security.py      # Shared SSRF-safe URL validation & IP checks (API + worker)
│   └── main.py          # FastAPI routes and lifespan hooks
├── worker/
│   ├── __init__.py
│   └── main.py          # Periodic health-check worker with graceful shutdown
├── tests/
│   ├── __init__.py
│   └── test_api.py      # Isolated SQLite + mocked DNS/HTTP pytest suite
├── docs/
│   └── architecture.md  # Architecture and sequence diagrams
├── Dockerfile           # Shared Python 3.12 slim non-root image
├── compose.yaml         # 3-container orchestration (db, api, worker)
├── requirements.txt     # Python dependencies
├── .dockerignore        # Files excluded from the Docker build context
├── .env.example         # Template for environment variables
├── .gitignore           # Prevents committing .env, caches, venvs, IDE files
└── README.md
```

> **Note on `app/security.py`:** This single additional module centralizes SSRF-safe URL and resolved-IP checks so both `app/schemas.py` and `worker/main.py` reuse the exact same rules instead of duplicating security logic.

## 6. Main Features

- Register, list, view, update, enable/disable, and delete monitored services.
- Cascading deletion of check history when a service is removed.
- Periodic background HTTP checks with configurable interval and timeout.
- Explicit UTC timestamps stored as `TIMESTAMPTZ` in PostgreSQL.
- Separate `/health` (liveness) and `/ready` (database readiness) endpoints.
- Graceful worker shutdown on `SIGTERM` / `SIGINT` via `threading.Event`.
- SSRF-reducing URL and resolved-IP validation with redirects disabled.
- Non-root container execution and internal-only database networking.

## 7. Prerequisites (Ubuntu 24.04 VM)

Verify the required tools inside your Ubuntu terminal:

```bash
python3 --version
git --version
docker --version
docker compose version
```

Expected environment: Python 3.12.x, Git, Docker Engine, and Docker Compose v2.

## 8. Installation and Configuration

After transferring the project folder to Ubuntu (for example to `~/miniops`), enter the project directory:

```bash
cd ~/miniops
```

## 9. Environment Variable Setup

Create your local `.env` file from the example template:

```bash
cp .env.example .env
```

Edit `.env` and replace `POSTGRES_PASSWORD` with a strong password before starting the stack:

| Variable | Purpose | Default in `.env.example` |
| --- | --- | --- |
| `POSTGRES_DB` | Database name | `miniops` |
| `POSTGRES_USER` | Database username | `miniops_user` |
| `POSTGRES_PASSWORD` | Database password (change this!) | `change-me-to-a-strong-password` |
| `POSTGRES_HOST` | Internal database hostname | `db` |
| `POSTGRES_PORT` | PostgreSQL port | `5432` |
| `DATABASE_URL` | Optional explicit URL override (leave blank in Compose) | *(empty)* |
| `CHECK_INTERVAL_SECONDS` | Seconds between worker cycles (5–3600) | `30` |
| `REQUEST_TIMEOUT_SECONDS` | Per-request HTTP timeout in seconds (0.5–60) | `5.0` |
| `LOG_LEVEL` | Python logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) | `INFO` |

> **Tip:** Avoid leaving unescaped `$` characters inside `POSTGRES_PASSWORD` in `.env`, because Docker Compose may treat them as variable substitutions. Leaving `DATABASE_URL` blank lets `app/config.py` build and URL-encode the connection string safely from the `POSTGRES_*` variables.

## 10. Docker Image Build Instructions

Build the shared application image (`miniops-app:latest`):

```bash
docker compose build
```

Both `api` and `worker` reuse this single built image (`worker` sets `pull_policy: never` so it will never try to pull from Docker Hub).

## 11. Docker Compose Startup Instructions

Start all three containers in detached mode:

```bash
docker compose up -d
```

Check container status and health:

```bash
docker compose ps
```

Wait until `db` and `api` report `healthy` and `worker` is `Up`.

To stop the stack without deleting data:

```bash
docker compose down
```

## 12. API Documentation Access

Open FastAPI's interactive Swagger UI:

- `http://localhost:8000/docs` (on Ubuntu, or via your VirtualBox port-forwarding / VM IP)

Quick health checks from Ubuntu:

```bash
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

## 13. API Endpoint Reference

| Method | Path | Description | Success Status |
| --- | --- | --- | --- |
| `GET` | `/health` | Liveness check (API process running) | `200 OK` |
| `GET` | `/ready` | Readiness check (database reachable; `503` if down) | `200 OK` |
| `POST` | `/api/v1/services` | Register a new monitored service | `201 Created` |
| `GET` | `/api/v1/services` | List all registered services | `200 OK` |
| `GET` | `/api/v1/services/{service_id}` | Get one service (`404` if missing) | `200 OK` |
| `PATCH` | `/api/v1/services/{service_id}` | Update name, URL, or `enabled` (`404` if missing) | `200 OK` |
| `DELETE` | `/api/v1/services/{service_id}` | Delete service and cascade-delete checks (`404` if missing) | `204 No Content` |
| `GET` | `/api/v1/services/{service_id}/checks?limit=20` | Check history, newest first (`limit` 1–200; `404` if missing) | `200 OK` |

Example registration and history lookup:

```bash
curl -X POST http://localhost:8000/api/v1/services \
  -H "Content-Type: application/json" \
  -d '{"name": "Example Homepage", "url": "https://example.com"}'

curl http://localhost:8000/api/v1/services
curl "http://localhost:8000/api/v1/services/1/checks?limit=10"
```

## 14. Worker Explanation

`worker/main.py` runs continuously inside its own container:

1. Waits until the required database tables (`monitored_services` and `check_results`) exist, retrying every 5 seconds if needed (only `api` runs `init_db()` on startup, preventing concurrent schema initialization). In `compose.yaml`, `worker` also waits for both `db` and `api` to report `healthy`.
2. Every `CHECK_INTERVAL_SECONDS`, loads all services where `enabled = true`.
3. Re-validates each URL and resolves its DNS IP addresses before sending any HTTP request.
4. Opens a streaming HTTP `GET` request via HTTPX (`client.stream("GET", ...)`) with `follow_redirects=False` and `timeout=REQUEST_TIMEOUT_SECONDS`, reads `response.status_code`, and closes the stream immediately without downloading the full response body.
5. Records latency in milliseconds, HTTP status code, UTC timestamp, and any error message.
6. Handles network, DNS, timeout, concurrent deletion (`IntegrityError`), and temporary DB errors without crashing the loop.
7. Exits cleanly on `SIGTERM` or `SIGINT`.

### Success-Status Policy

- **HTTP `200–299`**: Recorded as **`UP`** (`is_up=true`).
- **HTTP `300–399`**: Recorded as **`DOWN`** (`is_up=false`) with message `"Redirect response (HTTP ...) was not followed"`. Register the final destination URL (for example `https://...` instead of `http://...`) if the site redirects.
- **HTTP `4xx` / `5xx`, timeouts, connection failures, or blocked URLs**: Recorded as **`DOWN`** with an explanatory `error_message`.

## 15. Testing Instructions

The test suite in `tests/test_api.py` uses an **isolated in-memory SQLite database** and **mocked DNS/HTTP calls**, so it never modifies PostgreSQL or contacts external websites.

### Option A: Local virtual environment on Ubuntu

```bash
cd ~/miniops
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -v
```

### Option B: Run inside a temporary container (no host venv required)

Because `tests/` is excluded from the runtime Docker image via `.dockerignore`, mount it read-only when running `pytest`:

```bash
docker compose run --rm --no-deps -v "$(pwd)/tests:/app/tests:ro" api pytest -v
```

## 16. Container Logs and Troubleshooting

View logs for all containers or a single service:

```bash
docker compose logs -f
docker compose logs -f api
docker compose logs -f worker
docker compose logs -f db
```

Common troubleshooting tips:

- **`api` or `worker` fails with missing environment variables:** Ensure `.env` exists (`cp .env.example .env`) and has non-empty `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`.
- **Service URL rejected with `422`:** Localhost, private IPs (`10.x`, `172.16–31.x`, `192.168.x`), link-local (`169.254.x.x`), `.internal`/`.local` domains, and unresolvable hostnames are blocked by `app/security.py`.
- **Registered site shows `DOWN` with HTTP `301`/`302`:** Redirects are intentionally not followed; update the service via `PATCH` to point directly to the final `https://` URL.
- **Worker image missing:** Run `docker compose build` before `docker compose up -d`.
- **Check DNS/internet inside Ubuntu VM:** Confirm VirtualBox networking (e.g., NAT) allows outbound HTTPS requests from containers.

## 17. Database Persistence Explanation

PostgreSQL stores its data in the Docker named volume `postgres_data` mounted at `/var/lib/postgresql/data`.

### `docker compose down` vs `docker compose down -v`

- **`docker compose down`**: Stops and removes the containers and the `miniops_net` network, **keeping** the `postgres_data` volume intact.
- **`docker compose down -v`**: Stops and removes containers, network, **and deletes the named volume (`postgres_data`)**, permanently erasing all stored services and check history.

### Persistence Test (Safe)

```bash
# 1. Register a service via POST /api/v1/services
# 2. Recreate containers without -v:
docker compose down
docker compose up -d
# 3. Confirm your service and check history still exist:
curl http://localhost:8000/api/v1/services
```

**Never use `docker compose down -v` during a persistence test** unless you intentionally want to wipe the database and start fresh.

## 18. Security Considerations

What MiniOps implements:

- No hardcoded credentials in Python code, `Dockerfile`, or `compose.yaml`.
- `.env` is ignored by both `.gitignore` and `.dockerignore`.
- Containers run the app/worker as a non-root user (`appuser`).
- PostgreSQL port `5432` is NOT published to the host.
- HTTP request timeouts are always enforced.
- Submitted and checked URLs are validated to reject non-`http`/`https` schemes, embedded credentials, localhost/loopback, private, link-local, reserved, multicast, unspecified, CGNAT, and IPv4-mapped IPv6 addresses.
- HTTP redirects are disabled (`follow_redirects=False`) so targets cannot bounce the worker to internal addresses.

**Known prototype limitations (not enterprise-grade security):**

- **No authentication/authorization:** Anyone who can reach port `8000` can manage services.
- **DNS rebinding (TOCTOU):** DNS is validated immediately before HTTPX connects, not pinned at the TCP socket layer. A malicious domain could theoretically switch DNS answers between validation and connection.
- **No egress firewall:** Network-level isolation (blocking private CIDRs via container firewall/proxy) is not configured in this learning project.
- **Unresolvable hostnames rejected:** Registration requires DNS resolution to succeed, so typos or offline environments return `422`.
- **Plain HTTP exposure:** Port `8000` serves HTTP without TLS (use a reverse proxy with HTTPS in real deployments).

## 19. Learning Outcomes

- Designing decoupled multi-container applications (API + worker + DB).
- Sharing a single custom Docker image across multiple services with different commands.
- Managing internal service discovery (`db:5432`), health checks, and `depends_on` readiness.
- Persisting stateful databases safely using Docker named volumes.
- Applying basic SSRF defense, non-root containers, and environment-based secrets handling.
- Writing isolated automated tests with mocked DNS and HTTP transports.

## 20. Future Improvements

- Add Alembic database migrations instead of relying only on `create_all()`.
- Pin validated DNS IPs at the HTTPX transport level or enforce outbound firewall rules.
- Add pagination and date-range filters to `/api/v1/services/{service_id}/checks`.
- Add alert notifications (email or webhook) on consecutive `DOWN` checks.
- Add API authentication and per-user ownership.
- Add a CI pipeline to run `pytest`, linting, and Docker image builds automatically.
- Add automatic retention/pruning for old `check_results` rows.
