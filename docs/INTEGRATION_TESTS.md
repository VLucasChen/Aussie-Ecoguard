# Live integration test

> **Status: written, not yet run.** The test has been checked against the source code of the services (routes and response
> shapes) and is skipped when the `ECOGUARD_*` variables are absent, but it has not yet been run against a real deployment.
> If it fails on its first run, the likely cause is a detail of a response format, not the services. Update this note after
> the first passing run.

The unit tests (`make test`) mock AWS with moto, so they cannot see problems in the wiring: a missing IAM permission, a
wrong EventBridge rule, the Cognito token check on Google Cloud, a presigned link that answers `AccessDenied`.
`tests/integration/test_live_smoke.py` checks those against a real deployment. It does not run in the normal CI.

## What it does

| Step | What it proves |
|---|---|
| `GET /me` without a token → 401, with the test user's token → 200 | the API Gateway authorizer |
| `GET /whoami` on the search service with the same token → 200; without → 401/403 | Google Cloud verifies Cognito's token |
| Upload a fox photo (bytes unique to the run), wait for `READY` | presigned PUT, S3 → EventBridge → thumbnail/tagger → Cloud Run detector → DynamoDB |
| `POST /query/tags {"fox": 1}` finds it; the thumbnail and file links open | the query path and signed links |
| Upload the same bytes again → 409 | duplicate detection |
| Upload a file that is not an image → `INVALID` | validation and clean-up of bad uploads |
| `POST /files/delete`, then the file is gone (query and `GET /uploads/{sha}` → 404) | delete removes storage and records |

Every upload is deleted at the end, even if a test fails. The photo is `web/public/demo/photos/326263979.jpg`.

## Set it up (once)

1. Deploy the stack and the Cloud Run services ([runbook](RUNBOOK.md)). Set the detector to one warm instance
   (`--min-instances 1`) before a run, or allow for the cold start of about a minute (the test waits up to 5 minutes).
2. Create a dedicated test user with a permanent password and a verified e-mail. Do not reuse a personal account.

   ```bash
   aws cognito-idp admin-create-user --user-pool-id "$POOL" --username smoke@example.com \
     --message-action SUPPRESS --user-attributes Name=email,Value=smoke@example.com Name=email_verified,Value=true
   aws cognito-idp admin-set-user-password --user-pool-id "$POOL" --username smoke@example.com \
     --password "$(read -rsp 'password: ' p; echo "$p")" --permanent
   ```

## Run it

Locally (the values come from the stack outputs and the Cloud Run URL; keep them out of the repository):

```bash
export ECOGUARD_API_URL=...  ECOGUARD_SEARCH_URL=...  ECOGUARD_USER_POOL_ID=...
export ECOGUARD_CLIENT_ID=...  ECOGUARD_REGION=...  ECOGUARD_TEST_USER=smoke@example.com
read -rs ECOGUARD_TEST_PASSWORD && export ECOGUARD_TEST_PASSWORD
make live-test
```

From GitHub: add the same seven names as repository secrets (Settings → Secrets and variables → Actions), then run the
**Live smoke test** workflow from the Actions tab. Without the variables the tests are skipped, so `make test` stays
green on a machine with no cloud.

## Cost and limits

One image upload and one detector call per run, a few cents at most. It tests the happy path and two failure cases; it
does not cover video, the chatbot, e-mail alerts (they need a confirmed SNS subscription) or load.
