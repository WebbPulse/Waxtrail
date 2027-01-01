# Waxtrail

Waxtrail is a hosted, multi-tenant audit log API. Applications send it the events their users and systems produce, and Waxtrail stores them in a tamper-evident chain that each tenant can query, export and verify.

- Each stream is a SHA-256 hash chain, so a changed or missing event breaks verification
- Chain checkpoints go to an Object Lock bucket every 15 minutes, and a KMS-signed Merkle root is published daily
- Event contents are encrypted per tenant
- Filters and facets for queries, and CSV or JSONL exports
- Scoped API keys, or short-lived tokens for AWS roles and OIDC workloads

It runs serverless on AWS: FastAPI on Lambda behind an API Gateway HTTP API, with DynamoDB and S3.

## Status

Waxtrail is in early development and **not open to the public**.

- The API is deployed at `https://api.waxtrail.dev`. Every data route needs an API key, and there is no sign-up or self-serve way to get one.
- The web console is **not deployed in production yet**. It runs on staging, which is behind an access gate, and signs in with an API key.
- Billing is turned off in both environments.

## Layout

| Path | What it is |
|---|---|
| `backend/` | The FastAPI service, run on Lambda through the Lambda Web Adapter. `e2e/` holds the end-to-end suite. |
| `frontend/` | The console, React and Vite |
| `infra/` | Terraform for the staging and production environments |

## Run locally

You need Python 3.13, uv, Node 22 or newer, pnpm and Docker. You also need read access to WebbPulse's private CodeArtifact packages (`webbpulse` and `@webbpulse/*`). uv signs in through the `keyrings.codeartifact` keyring backend, so you never handle a token; `CLAUDE.md` has the details.

Start the API on port 8000:

```sh
cd backend
docker compose up -d
UV_INDEX_CODEARTIFACT_USERNAME=aws uv sync --frozen
export DYNAMODB_ENDPOINT_URL=http://localhost:8001 AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local
uv run webbpulse-tables create-local --specs waxtrail.db:TABLES --prefix waxtrail-local --region us-west-2
uv run uvicorn waxtrail.main:app --reload
```

To work on the console without a backend, run it on sample data:

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev:fixtures
```

`pnpm dev` runs it against an API instead.

After changing a route, regenerate the API reference from `backend/` with `uv run python -m scripts.api_reference`, which writes `frontend/public/openapi.json`.

## Verify a chain

The command line client checks one stream through the public API. It exits 0 when the range is intact, 1 at the first broken link and 2 when it could not verify.

```sh
cd backend
export WAXTRAIL_API_URL=https://api.waxtrail.dev
WAXTRAIL_API_KEY=<key> uv run python -m waxtrail.cli verify --organization <organization>
```

## Test

```sh
cd backend
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

The unit tests mock AWS with moto and need no account.

```sh
cd frontend
pnpm test && pnpm lint && pnpm type-check && pnpm format:check
```

CI also lints and tests the Terraform and runs an end-to-end suite against a local stack.

## Delivery

Pull requests target `staging` and must pass `all-checks-passed`. Merges to `staging` deploy to the staging account and run `e2e (staging)`; a `staging` to `main` release PR deploys production. The Terraform workspaces apply on merge.
