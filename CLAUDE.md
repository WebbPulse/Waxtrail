# CLAUDE.md

Waxtrail: a hosted, multi-tenant, tamper-evident audit log API. A FastAPI
Lambda behind an API Gateway HTTP API, with DynamoDB and S3, serverless only
(no EC2, VPC or NAT). Standupless team AUDIT.

## Commands

### Backend (`backend/`)

```bash
uv sync --frozen
docker compose up -d
export DYNAMODB_ENDPOINT_URL=http://localhost:8001
uv run python scripts/create_local_tables.py
uv run uvicorn waxtrail.main:app --reload    # every route
PORT=8013 uv run python -m waxtrail.lambda_api  # as deployed
```

`webbpulse` resolves from the CodeArtifact `codeartifact` uv index; export
`UV_INDEX_CODEARTIFACT_USERNAME=aws` and a token in
`UV_INDEX_CODEARTIFACT_PASSWORD`, straight from the CLI without echoing it:
`export UV_INDEX_CODEARTIFACT_PASSWORD="$(aws codeartifact get-authorization-token --profile WebbPulse-Artifacts/AgentToolkit --region us-west-2 --domain webbpulse --query authorizationToken --output text)"`.

### Infra (`infra/`)

```bash
terraform init -backend=false
terraform fmt -check -recursive
terraform validate
```

Regenerate `.terraform.lock.hcl` after a provider change with
`terraform providers lock -platform=linux_amd64 -platform=linux_arm64 -platform=darwin_arm64 -platform=darwin_amd64`.

## Standards

- **Targeted tests.** `uv run pytest tests/test_x.py::test_name -o addopts=`
  (the `pytest.ini` addopts add coverage). moto-backed, no AWS needed.
- **Lint and format.** `uv run ruff check .`, `uv run ruff format --check .`,
  `uv run pyright`. Ruff selects `ALL`; pyright runs at `standard`.
- **Docstrings.** Python: Google style. Terraform: a `description` on every
  variable and output.
- **Hash pinning.** `uv.lock` and `infra/.terraform.lock.hcl` are committed and
  installs are frozen. The Lambda zip is built from `uv export --frozen` into
  `pip install --require-hashes` by WebbPulse-Artifacts `python-lambda-zip.yml`.
  Images are pinned by `@sha256`, third-party actions by commit SHA, platform
  modules by exact version; org workflows stay on `@v3`. The shared
  `dependency-pins` job gates `all-checks-passed`.

## Architecture

- **Runtime**: one FastAPI app served by the zip function `waxtrail-<env>-api`
  through its `live` alias (`module.api_lambda`, platform `lambda-api`). The
  Lambda Web Adapter execs `run.sh`, which runs `waxtrail.lambda_api`. Domains
  register in `waxtrail/wiring.py` (`webbpulse.composition`); `status` is the
  only one so far
- **Routes**: `GET /`, `GET /health` (describes the main table, 503 on
  failure). API Gateway uses explicit route keys and no `$default`
- **Database**: one single-table DynamoDB table, `waxtrail-<env>-main`
  (string `PK`/`SK`, on-demand, TTL `expires_at`). Definition in `waxtrail/db.py`
- **Config**: `ENVIRONMENT`, `DYNAMODB_TABLE_PREFIX`, `DYNAMODB_ENDPOINT_URL`,
  `LOG_LEVEL`

## Deployment

Follows the global delivery pipeline. Repo-specific facts:

- State lives on the WebbPulse Terraform control plane, workspaces
  `Waxtrail-staging` and `Waxtrail-production`, working directory `infra/`,
  declared in WebbPulse-Platform (PLAT-275). Each passes
  `env/<environment>.tfvars`. `aws_account_id` is required and has no value
  yet: the accounts are pending, and PLAT adds the ids to the tfvars once
  WebbPulse-Organization records them. The plan fails if the run role resolves
  to another account.
- Terraform never ships application code: the API function is created from
  `lambda/waxtrail-api/bootstrap.zip` in the account's
  `webbpulse-lambda-artifacts-<account>-us-west-2` bucket, and CI publishes.
- `deploy-backend.yml` builds the zip when the Environment sets
  `LAMBDA_ARTIFACT_BUCKET`, publishes, moves `live` and smokes `GET /health`.
- Until `CI_AWS_ROLE_ARN` is set, `ci.yml` skips the backend job and
  `all-checks-passed` counts the skip as success.
- `e2e.yml` runs on completion of `Deploy Backend` through `workflow_run`.

### Environment variables (`staging`, `production`)

| Variable | From |
|---|---|
| `AWS_DEPLOY_ROLE_ARN` | output `github_actions_role_arn` |
| `CI_AWS_ROLE_ARN` | output `github_actions_ci_role_arn` (also at repo scope for PR CI) |
| `CODEARTIFACT_DOMAIN_OWNER` | `432410731887` |
| `LAMBDA_ARTIFACT_BUCKET` | `webbpulse-lambda-artifacts-<account>-us-west-2` |
| `E2E_API_BASE_URL` | output `api_url` |
| `STAGING_DEPLOY_ENABLED` | `true` on staging |
