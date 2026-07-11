# WissensDB

WissensDB is a small Python/FastAPI service for scoped project knowledge that coding agents can read and maintain automatically. PostgreSQL stores structured knowledge, vector embeddings, versions, roles, audit events and agent event streams.

## Architecture

- `FastAPI` exposes the LAN API for agents.
- `Typer` provides the `wissensdb` CLI for setup, migrations, scans and admin tasks.
- `PostgreSQL` stores projects, repos, areas, knowledge items, versions and roles.
- `pgvector` stores versioned embedding profiles for scoped semantic retrieval.
- Optional rerankers refine candidates without changing the client API.
- `TimescaleDB` stores time-series audit, ingestion and agent events as hypertables.
- Agent access is via Bearer tokens, not direct DB access.

Every read and write is scoped by `project + repo + optional area`. Ambiguous scope fails closed.

## Quick Start

```bash
cp .env.example .env
docker compose --profile db up -d postgres
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
wissensdb project create example-project "Example Project"
wissensdb repo add example-project example-repo /srv/repos/example-repo --area backend
uvicorn wissensdb.main:app --host 0.0.0.0 --port 8080
```

Agents can then call:

```bash
curl -H "Authorization: Bearer agent-token-contributor" \
  -H "Content-Type: application/json" \
  http://knowledge-server.local:8080/query \
  -d '{"project":"example-project","repo":"example-repo","query":"where is memory handled?"}'
```

## Automatic Agent Writes

Agents may write automatically when:

- the scope is explicit,
- their token role allows it,
- a source is present,
- the entry has a confidence score,
- the write is not a high-risk knowledge type.

High-risk types such as `goal`, `decision` and `architecture` become `needs_review` unless written by a maintainer. All writes create versions and audit events.

## Deployment

Docker Compose is the recommended API deployment. A systemd+venv unit is also included in `deploy/wissensdb.service`.

### Install From Public Image

The API image is published to GitHub Container Registry:

```text
ghcr.io/gewinnermatze/wissensdb:latest
```

On the server:

```bash
mkdir -p /opt/wissensdb
cd /opt/wissensdb
curl -fsSLO https://raw.githubusercontent.com/gewinnermatze/wissensdb/main/docker-compose.prod.yml
curl -fsSLO https://raw.githubusercontent.com/gewinnermatze/wissensdb/main/.env.example
cp .env.example .env
```

Set your PostgreSQL container name or LAN host in `.env`:

```env
WISSENSDB_POSTGRES_HOST=postgres
WISSENSDB_POSTGRES_PORT=5432
WISSENSDB_POSTGRES_DB=wissensdb
WISSENSDB_POSTGRES_USER=wissensdb
WISSENSDB_POSTGRES_PASSWORD=change-me
```

`WISSENSDB_POSTGRES_HOST` is the value that must match the PostgreSQL container
name when both containers share a Docker network. You can still set
`WISSENSDB_DATABASE_URL` directly if you need a fully custom connection string;
when present it overrides the individual PostgreSQL settings.

Then start the API:

```bash
docker compose -f docker-compose.prod.yml up -d
```

By default the container migrates all configured databases, completes any
required embedding-profile rebuild, and only then starts the API. Set
`WISSENSDB_RUN_MIGRATIONS=false` if migrations are managed separately.

Check the service:

```bash
curl http://localhost:8080/health
```

The response should report `pgvector: true` and `timescaledb: true`.

### Multiple Project Databases

One API container can route requests to separate PostgreSQL databases per
project. Put the structure in `projects.yaml` and keep real secrets in `.env`.

```yaml
projects:
  example-project:
    postgres:
      host: postgres
      port: 5432
      database: example_project_db
      user: example_project_user
      password: ${EXAMPLE_PROJECT_DB_PASSWORD}
    tokens:
      maintainer:
        codex: ${EXAMPLE_PROJECT_CODEX_TOKEN}
      # Optional:
      # contributor:
      #   worker: ${EXAMPLE_PROJECT_WORKER_TOKEN}
```

Enable it with:

```env
WISSENSDB_PROJECTS_CONFIG=/app/projects.yaml
WISSENSDB_PROJECTS_CONFIG_HOST=./projects.yaml
```

Validate and migrate configured project databases:

```bash
docker compose -f docker-compose.prod.yml --project-name wissensdb exec wissensdb-api \
  wissensdb projects validate-config
docker compose -f docker-compose.prod.yml --project-name wissensdb exec wissensdb-api \
  wissensdb project migrate --all
```

Existing `/query` and `/items` requests keep using their `project` payload field.
For item status changes in multi-project mode, prefer the unambiguous routes:

```text
POST /projects/{project}/items/{id}/mark-stale
POST /projects/{project}/items/{id}/archive
```

### Embeddings

The default embedding provider is `hash`, which is local and useful for setup
and smoke tests. For better semantic search, use one of the model-backed
providers.

OpenAI:

```env
WISSENSDB_EMBEDDING_PROVIDER=openai
WISSENSDB_EMBEDDING_MODEL=text-embedding-3-small
WISSENSDB_EMBEDDING_DIMENSION=1536
OPENAI_API_KEY=...
```

Ollama on the local network:

```env
WISSENSDB_EMBEDDING_PROVIDER=ollama
WISSENSDB_EMBEDDING_MODEL=nomic-embed-text-v2-moe
WISSENSDB_EMBEDDING_DIMENSION=768
WISSENSDB_OLLAMA_URL=http://ollama:11434
```

`WISSENSDB_EMBEDDING_DIMENSION` must match the selected embedding model.
Changing provider, model, or dimension triggers the automatic profile build
described below; no manual reindex command is required.

### Automatic model changes and reranking

Embedding models are tracked as versioned profiles. On container startup,
WissensDB detects a changed provider, model, or dimension, resumes a complete
reindex in batches, creates the matching HNSW index, and atomically activates
the new profile before accepting requests. Existing `/query` and `/items`
clients do not need to change. Models above 2,000 dimensions use a half-vector
HNSW expression index while the full vector remains stored.

Configure the desired model with:

```env
WISSENSDB_EMBEDDING_PROVIDER=ollama
WISSENSDB_EMBEDDING_MODEL=your-model
WISSENSDB_EMBEDDING_DIMENSION=2560
WISSENSDB_EMBEDDING_BATCH_SIZE=50
```

Reranking is optional and transparent. A timeout or provider error falls back
to the original vector ranking:

```env
WISSENSDB_RERANKER_PROVIDER=ollama
WISSENSDB_RERANKER_MODEL=dengcao/Qwen3-Reranker-4B:Q4_K_M
WISSENSDB_RERANKER_URL=http://ollama:11434/api/generate
```

The Ollama provider applies Qwen3's official yes/no prompt and converts the
returned token log probabilities into relevance scores.

For another API with the same `query`, `documents`, `top_n` request and
`results[].index` / `results[].relevance_score` response shape, use provider
`http` and set `WISSENSDB_RERANKER_URL`.

### Local Build Or Bundled Database

The API expects PostgreSQL with both `vector` and `timescaledb` extensions. Use an existing LAN PostgreSQL server by setting `WISSENSDB_POSTGRES_HOST` and the matching database credentials, or start the bundled database profile for local/server testing:

```bash
docker compose --profile db up -d postgres
docker compose up -d --build wissensdb-api
```

The bundled `postgres` service uses a TimescaleDB PostgreSQL image and the migration enables both required extensions. If your PostgreSQL image does not include `pgvector`, `alembic upgrade head` fails clearly.

### Publishing The Image

Images are built and pushed by `.github/workflows/container.yml` on every push to
`main`, plus version tags such as `v0.1.0`. The workflow publishes:

- `ghcr.io/gewinnermatze/wissensdb:latest`
- `ghcr.io/gewinnermatze/wissensdb:sha-<commit>`
- `ghcr.io/gewinnermatze/wissensdb:<tag>` for release tags

If GitHub creates the package as private on the first run, set the package
visibility to public once in the GitHub Container Registry package settings.

## Agent Skills

- Codex skill: `skills/codex/SKILL.md`
- OpenClaw skill/tool notes: `skills/openclaw/wissensdb.md`

Both skills require agents to query scoped context before work and store new project knowledge after relevant work.
