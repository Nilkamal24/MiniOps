# MiniOps Architecture

MiniOps demonstrates a clean three-container service monitoring architecture orchestrated with Docker Compose. Both the API and the worker are built from a single custom Python image (`miniops-app:latest`) and run as separate containers with different startup commands.

## High-Level Architecture Diagram

```mermaid
flowchart LR
    User["User / Browser / HTTP Client"] -->|"HTTP :8000 (/docs, /api/v1/*, /health, /ready)"| API["api container (miniops-app:latest)<br/>Uvicorn + FastAPI"]

    subgraph Net["Docker Compose Bridge Network (miniops_net)"]
        API -->|"SQL / Psycopg 3<br/>db:5432"| DB["db container (postgres:16-alpine)<br/>PostgreSQL 16"]
        Worker["worker container (miniops-app:latest)<br/>python -m worker.main"] -->|"SQL / Psycopg 3<br/>db:5432"| DB
    end

    DB --- Vol[("Named Docker Volume<br/>postgres_data")]
    Worker -->|"HTTP/HTTPS GET<br/>(no redirects, timeout)"| Targets["External Websites & APIs"]
```

## Container Responsibilities

| Container | Image | Startup Command | Host Port | Primary Responsibility |
| --- | --- | --- | --- | --- |
| `api` | `miniops-app:latest` | `uvicorn app.main:app --host 0.0.0.0 --port 8000` (image default) | `8000:8000` | Accepts CRUD requests for monitored services, validates URLs, exposes check history, Swagger UI (`/docs`), `/health`, and `/ready`. |
| `worker` | `miniops-app:latest` | `python -m worker.main` (overridden in `compose.yaml`) | None | Periodically queries enabled services, validates resolved IPs, sends HTTP GET checks via HTTPX, and inserts results into `check_results`. |
| `db` | `postgres:16-alpine` | Official PostgreSQL entrypoint | None (internal only) | Stores `monitored_services` and `check_results` reliably with foreign-key constraints and UTC timestamps. |

## Internal Communication & Networking

- All three containers join the dedicated bridge network **`miniops_net`**.
- Docker Compose provides internal DNS resolution on this network, so `api` and `worker` connect to PostgreSQL using hostname **`db`** and port **`5432`**.
- PostgreSQL has **no `ports:` mapping** in `compose.yaml`. It cannot be reached directly from the Windows host or external networks, reducing unnecessary exposure.
- Only `api` publishes port `8000` (`"8000:8000"`).
- Both `api` and `worker` declare `depends_on` with `condition: service_healthy` on `db`, ensuring they wait until `pg_isready` succeeds before starting.
- `worker` additionally declares `depends_on` on `api` with `condition: service_healthy`. Only `api` runs `init_db()` during startup, avoiding concurrent DDL race conditions between `api` and `worker`.

## Data Flow

### API-to-Database Flow

1. A client sends a request such as `POST /api/v1/services` to `http://localhost:8000`.
2. FastAPI validates request fields with Pydantic schemas (`app/schemas.py`).
3. URL validation (`app/security.py`) rejects non-`http`/`https` schemes, embedded credentials, localhost/internal suffixes, non-public IP literals, and DNS results pointing to non-public IPs.
4. `app/main.py` opens a scoped SQLModel `Session` (`app/database.py`) and reads or writes rows in `db:5432`.
5. Deleting a service cascades deletion to its rows in `check_results` via `ON DELETE CASCADE` (and SQLModel relationship cascade).

### Worker-to-Database & Target Flow

```mermaid
sequenceDiagram
    participant W as worker container
    participant DB as db container (db:5432)
    participant T as External HTTP Target

    W->>DB: Wait until required tables exist (retry every 5s; no init_db)
    loop Every CHECK_INTERVAL_SECONDS
        W->>DB: SELECT * FROM monitored_services WHERE enabled = true
        DB-->>W: List of enabled services
        loop For each service
            W->>W: Re-validate URL & resolve DNS IPs (app/security.py)
            alt Target is safe/public
                W->>T: Stream HTTP GET (headers only, timeout, follow_redirects=False)
                T-->>W: HTTP status / timeout / error (close without reading body)
            else Target is blocked
                W->>W: Skip HTTP request and record DOWN error
            end
            W->>DB: INSERT INTO check_results (...)
        end
        W->>W: Wait remaining interval (interruptible by SIGTERM/SIGINT)
    end
```

## Database Schema

- **`monitored_services`**: `id` (PK), `name`, `url`, `enabled` (default `true`), `created_at` (UTC `TIMESTAMPTZ`).
- **`check_results`**: `id` (PK), `service_id` (FK -> `monitored_services.id` `ON DELETE CASCADE`), `is_up`, `status_code` (nullable), `response_time_ms` (nullable), `error_message` (nullable), `checked_at` (UTC `TIMESTAMPTZ`).

## Named Volume & Persistence

- `compose.yaml` defines a named volume called **`postgres_data`** mounted at `/var/lib/postgresql/data` inside the `db` container.
- Container filesystems are ephemeral: removing or recreating the `db` container destroys its writable layer, but the named volume persists independently on the Ubuntu Docker host.
- `docker compose down` stops and removes containers and the `miniops_net` network while **preserving** `postgres_data`.
- `docker compose down -v` **deletes** named volumes (wiping all stored services and check history).

## Shared Image Strategy & Security

- `api` builds `miniops-app:latest` from `Dockerfile` using `python:3.12-slim` and a non-root user (`appuser`).
- `worker` references the same `miniops-app:latest` image with `pull_policy: never` and overrides `command`.
- Because both containers share one image, code updates only require one image build, and there is no Dockerfile `HEALTHCHECK` (which would falsely mark `worker` unhealthy since it has no HTTP server). Instead, the HTTP healthcheck is attached only to `api` in `compose.yaml`.
- URL/IP validation is shared via `app/security.py`, with known prototype limitations documented in `README.md` (notably DNS rebinding TOCTOU between validation and connection, and no egress firewall isolation).
