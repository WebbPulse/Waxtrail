# Waxtrail

Waxtrail is a hosted, multi-tenant audit log API. Applications send it the
events their users and systems produce, and Waxtrail stores them in a
tamper-evident chain each tenant can query and verify. It runs serverless on
AWS: FastAPI on Lambda behind an API Gateway HTTP API, with DynamoDB and S3.

| Path | What it is |
|---|---|
| `backend/` | The FastAPI service, run on Lambda through the Lambda Web Adapter |
| `infra/` | Terraform for the staging and production environments |

## Running the tests

`webbpulse` installs from the WebbPulse CodeArtifact index, so export a token
first (see `CLAUDE.md`), then:

```bash
cd backend
uv sync --frozen
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

The unit tests mock AWS with moto and need no account.
