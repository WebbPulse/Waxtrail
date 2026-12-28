# CLAUDE.md

Waxtrail: a hosted, multi-tenant, tamper-evident audit log API. A FastAPI
Lambda behind an API Gateway HTTP API, with DynamoDB and S3, serverless only
(no EC2, VPC or NAT). Standupless team AUDIT.

## Commands

### Backend (`backend/`)

```bash
uv sync --frozen
docker compose up -d
export DYNAMODB_ENDPOINT_URL=http://localhost:8001 AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local
uv run webbpulse-tables create-local --specs waxtrail.db:TABLES --prefix waxtrail-local --region us-west-2
uv run uvicorn waxtrail.main:app --reload    # every route
PORT=8013 uv run python -m waxtrail.lambda_api  # as deployed
ENVIRONMENT=local uv run python -m scripts.api_reference  # after changing a public route or model
```

The last command writes `frontend/public/openapi.json`, which the console shows
at `/reference`. A route or field without a description there stops it, and CI
fails when the file is out of date.

`webbpulse` resolves from the CodeArtifact `codeartifact` uv index. uv
authenticates through the `keyrings.codeartifact` keyring backend, so no token
ever appears on a command line: `UV_INDEX_CODEARTIFACT_USERNAME=aws uv sync --frozen`.
The username is required; without it CodeArtifact answers 401. Never run
`aws codeartifact get-authorization-token` or `keyring get`.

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
  `pip install --require-hashes` by the org `.github` `python-lambda-zip.yml`.
  Images are pinned by `@sha256`, third-party actions by commit SHA, platform
  modules by exact version; org workflows stay on `@v3`. The shared
  `dependency-pins` job gates `all-checks-passed`.

## Architecture

- **Runtime**: one FastAPI app served by the zip function `waxtrail-<env>-api`
  through its `live` alias (`module.api_lambda`, platform `lambda-api`). The
  Lambda Web Adapter execs `run.sh`, which runs `waxtrail.lambda_api`. Domains
  register in `waxtrail/wiring.py` (`webbpulse.composition`): `status`,
  `events`, `identity`, `exports`, `workloads` and `api_keys`
- **Routes**: `GET /`, `GET /health` (describes the main table, 503 on
  failure), `POST /v1/events` (batch ingest: Bearer API key with
  `events:write`, per-tenant rate limit that accepts when its table cannot be reached, up to 100 events and 1 MiB; the
  organization `waxtrail` and actions starting `waxtrail.` are refused, since only
  the service records those),
  `GET /v1/events` (Bearer API key with `events:read`, one organization,
  filters `actor`, `action`, `target_type`/`target_id`, `from`/`to`, newest
  first, cursor sealed under the tenant KEK; `include_total=true` adds `total` and
  `total_is_lower_bound`), `GET /v1/events/{seq}` (one
  event of one organization, same key and integrity check),
  `GET /v1/facets` (same key: one organization's recorded actions and target types,
  at most 500 of each with `truncated`), `GET /v1/verify` (Bearer API key with `events:read`, the caller's own
  tenant only, at most 500 events per call with `next_from_seq`; also
  `python -m waxtrail.cli verify`), `POST`/`GET /v1/verify-runs` (same key: record a
  check of one organization's whole chain, a page per call with `run_id` until it is no
  longer `unfinished`, and list them; an ended run is appended to the tenant's
  `waxtrail` stream, and its row expires after 400 days), `GET /v1/streams/{organization_id}/proof?date=`
  (Bearer API key with `events:read`, the caller's own tenant only: the stream's
  inclusion proof in that day's root with the signed statement and signature, 404
  for no signed root, no leaf or a shredded tenant; the API role reads `roots/*`
  but cannot list it, so S3's `AccessDenied` there means absent),
  `GET /v1/me` (any valid Bearer API key: its id, name, scopes and, with
  `events:read`, a page of its tenant's organizations),
  `POST`/`GET /v1/api-keys`, `DELETE /v1/api-keys/{key_id}` and
  `POST /v1/api-keys/{key_id}/rotate` (the shared
  `webbpulse.identity.api_key_routes` router; Bearer API key with `org:manage`,
  the caller's own tenant only, each change appended to the tenant's
  `waxtrail` stream before it is made),
  `POST`/`GET /v1/workload-identities` and
  `DELETE /v1/workload-identities/{identity_id}` (Bearer API key with
  `org:manage`: AWS roles and OIDC subjects the tenant trusts) and
  `POST /v1/auth/token` (public, rate limited per address, and refused through
  the console's CloudFront, whose address callers share: trades a signed STS
  request or an OIDC token for a 15-minute `wxt_` bearer token with the
  identity's scopes; AWS proofs must be signed for `WORKLOAD_AUDIENCE`; every refusal
  is the same 401, whether the proof is bad or the identity unknown), and
  `/v1/identity/*` (the shared `webbpulse.identity` issuer in
  `domains/identity/issuer.py`: password sign-in, refresh, sign-out and sessions for
  console users. Passkeys and TOTP are off, the refresh cookie is
  host-only on that path. Registration, email confirmation and password reset are served
  only where `IDENTITY_EMAIL_FROM` is set, never in production until accounts have plans
  and caps; confirming an address opens the person's own tenant (`domains/identity/hooks.py`).
  Staging can mail only `e2e-mail+<label>@staging.waxtrail.dev`, stored for a day
  (`infra/staging_inbound_mail.tf`). Staging alone
  serves `/v1/identity/e2e/users`, which creates the user the e2e run signs in as).
  Every route above that takes an API key, except `POST /v1/events`, also takes a
  signed-in person's access token (`domains/identity/membership.py`): their one tenant
  and role are read from the org tables with consistent reads on each request, so
  removing a member ends access at once. Owners and admins get `events:read` and
  `org:manage`, members and viewers `events:read`, billing nothing; a suspended tenant
  is read-only. Nobody signed in may record events, though an owner or admin may give
  `events:write` to a key or workload identity. The audit trail names them as actor
  kind `user` by id alone.
  API Gateway uses explicit route keys
  (`local.api_routes`, pinned by `infra/tests/api_routes.tftest.hcl`) and no
  `$default`
- **Database**: on-demand tables, specs in `waxtrail/db.py`, Terraform in
  `infra/dynamodb.tf`. `waxtrail-<env>-main` is the single table (string
  `PK`/`SK`, TTL `expires_at`, sparse GSIs `by_correlation` and the query
  indexes `by_organization`, `by_actor`, `by_action`, `by_target` sorted by
  `event_time`, all in `local.main_table_global_secondary_indexes`): event
  `S#<tenant>#<org>`/`E#<20-digit seq>`, stream head `S#<tenant>#<org>`/`HEAD`,
  idempotency marker `I#<tenant>#<org>#<key>`/`I` with a 7-day TTL, dirty
  mark `D#<tenant>#<org>`/`D`, recorded filter value
  `F#<tenant>#<org>`/`A#<action>` or `T#<target type>` (`domains/events/facets.py`,
  put once when new), verification run `V#<tenant>#<org>`/`<run id>` with a 400-day
  TTL (`domains/events/verify_runs.py`).
  `waxtrail-<env>-api-keys` is the shared `webbpulse.identity.api_keys` table
  `waxtrail-<env>-rate-limits` the `webbpulse.ratelimit` table, and
  `waxtrail-<env>-org-directory` and `waxtrail-<env>-org-members` the
  `webbpulse.tenancy` org tables, which the API role may only read
- **Append-only chain**: events are never updated or deleted; no role holds
  `UpdateItem` on the main table, and the only `DeleteItem` is the checkpoint
  role's, limited by `dynamodb:LeadingKeys` to `D#*` (`infra/tests`). Each
  stream is one SHA-256 hash chain over the RFC 8785 form of the plaintext event
  (`domains/events/chain.py`); the head is replaced by a conditional put on its
  `seq` and `hash`, so concurrent writers serialise into one linear chain. Each
  chunk's transaction also puts the stream's dirty mark (`dirty_shard`/
  `dirty_since`, sparse KEYS_ONLY GSI `dirty`) and carries a ClientRequestToken
  derived from the head seq and event ids. Reading an event recomputes its
  flat index attributes from the hashed record and refuses a mismatch
- **Encryption**: PLAT-241 pooled model. `waxtrail/sealing.py` puts Waxtrail's
  rules over the shared `webbpulse.tenancy` keyring: one KMS key per environment
  and wrapped KEKs per tenant in `waxtrail-<env>-tenant-keys` (7-day PITR, no
  backups), both from the platform `tenant-foundation` module. Tenant ids must be
  canonical ULIDs. The KEK is created lazily on first seal by the API; the
  checkpoint job seals with `create=False` and cannot write the key store. Every
  seal and open reads the key store consistently, so a shred stops every warm
  instance at once; the cache only saves the KMS Decrypt. Context, payload,
  before, after, reason and actor IP are sealed together in `sealed`; shredding a
  tenant deletes its KEK rows and leaves a tombstone that refuses a new key
- **Checkpoints**: `waxtrail-<env>-checkpoint` (`waxtrail.checkpoint_job`, same
  zip) runs every 15 minutes from EventBridge Scheduler and writes each dirty
  head, sealed, to `checkpoints/<tenant>/<org>/<seq>.json` in
  `waxtrail-<env>-checkpoints-<account>`, an Object Lock bucket with
  compliance-mode default retention (`checkpoint_retention_days`) whose policy
  denies any `PutObject` without `If-None-Match`. Anchoring deletes the dirty
  mark only if the head has not moved; a shredded tenant's marks are deleted.
  Each run emits `CheckpointFailed`/`CheckpointMoved` as EMF (namespace
  `Waxtrail`, only when non-zero) and `waxtrail-<env>-checkpoint-failures`
  alarms on any failure
- **Daily roots**: `waxtrail-<env>-daily-root` (`waxtrail.root_job`, same zip,
  own role) runs at 00:30 UTC for the day that closed. It takes each stream's
  latest checkpoint (listing after the one the previous manifest named), opens
  it to check the body matches its key, and builds an RFC 9162 SHA-256 Merkle
  tree (`waxtrail/merkle.py`) over `(tenant, org, seq, hash)` leaves in
  `(tenant, org)` order. It writes `roots/<date>/manifest.json` then the
  ECDSA P-256 KMS-signed `roots/<date>/root.json` (chained by
  `previous_root_hash`) to the checkpoint bucket with `If-None-Match`. A
  shredded tenant's leaves stay in as hashes alone. `prove`/`verify_proof` in
  `root_job.py` build and check inclusion proofs
- **Exports**: `POST /v1/exports` stores a job as
  `exports/<tenant>/<export_id>/status.json` in
  `waxtrail-<env>-exports-<account>` and invokes `waxtrail-<env>-export`
  (`waxtrail.export_job`, same zip, own role) asynchronously. The worker pages
  the same query as `GET /v1/events` into one CSV or JSONL file beside it, up
  to 400 MB. `GET /v1/exports/{export_id}` answers a 15-minute presigned URL.
  The files are plaintext under SSE-S3 and expire after a day; a shredded
  tenant gets 403
- **Identity purge**: deleting a user removes one row; the users table's
  `KEYS_ONLY` stream invokes `waxtrail-<env>-identity-purge`
  (`waxtrail.identity_purge_job`, same zip, own role), which removes the user
  from every tenant and deletes their password, sessions and other sign-in
  rows. A tenant whose only owner is deleted stays, with its events and API
  keys, and has no owner. One-time tokens (a day) and the sign-in attempt log
  (30 days) are left to their TTL
- **Config**: `ENVIRONMENT`, `DYNAMODB_TABLE_PREFIX`, `DYNAMODB_ENDPOINT_URL`,
  `LOG_LEVEL`, `INGEST_RATE_LIMIT` (default 600), `INGEST_RATE_WINDOW_SECONDS`
  (default 60), `TENANT_KMS_KEY_ID` (required when deployed; an in-memory
  stand-in locally), `CHECKPOINT_BUCKET` (checkpoint and daily root functions only),
  `ROOT_SIGNING_KEY_ID` (daily root function only), `EXPORT_BUCKET` (API and
  export functions), `EXPORT_FUNCTION_NAME` (API only), `EXPORT_RATE_LIMIT`
  (default 20), `EXPORT_RATE_WINDOW_SECONDS` (default 3600),
  `EXPORT_URL_SECONDS` (default 900)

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
- `deploy-backend.yml` fails, rather than skips, when the Environment lacks
  `LAMBDA_ARTIFACT_BUCKET` or `AWS_DEPLOY_ROLE_ARN`. Otherwise it builds the
  zip, publishes, moves `live` and smokes `GET /health`, then points the
  checkpoint function at the same zip.
- `terraform test` in `infra/` runs locally against mocks; CI only checks
  formatting, because the module registry needs a token.
- `all-checks-passed` uses the shared `all-needs-passed` action with
  `required-when-changed`, so a backend or infra job skipped on a PR that
  changed its area fails the gate. The backend job reads CodeArtifact through
  the org `CODEARTIFACT_READ_ROLE_ARN` fallback until `CI_AWS_ROLE_ARN` is set.
- The shared `Standards` job gates `all-checks-passed`; its exceptions live in
  `.github/standards.toml`, each with a ticket and an expiry.
- `e2e.yml` runs on completion of `Deploy Backend` through `workflow_run`.

### Environment variables (`staging`, `production`)

| Variable | From |
|---|---|
| `AWS_DEPLOY_ROLE_ARN` | output `github_actions_role_arn` |
| `CI_AWS_ROLE_ARN` | output `github_actions_ci_role_arn` (also at repo scope for PR CI) |
| `CODEARTIFACT_DOMAIN_OWNER` | `432410731887` |
| `LAMBDA_ARTIFACT_BUCKET` | `webbpulse-lambda-artifacts-<account>-us-west-2` |
| `E2E_API_BASE_URL` | output `api_url` |
