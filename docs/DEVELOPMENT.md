# Development guide

How the code and the tests are organised, and how to change things. Setup and commit conventions are in
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Layout

```
infra/aws/template.yaml        the whole AWS side as code (SAM)
services/aws/<function>/       one folder per Lambda function (app.py is the handler)
services/aws/common/python/eco_common/   shared code, deployed as a Lambda layer
services/gcp/detector/         Cloud Run ML service
services/gcp/search/           Cloud Run search service
services/gcp/common/           token verification shared by both, copied into each image
web/                           React + TypeScript UI
tools/auth_cli.py              command-line client for every API
tests/{aws,gcp,tools}/         unit tests
tests/integration/             live smoke test of a deployed copy (skipped without credentials)
eval/                          model evaluation harness
```

Functions are small and share the same shape: parse and validate the request, check who the caller is, do one thing,
return a response built by `eco_common.http.json_response`. The record-keeping that several functions need (file
records, the tag index, access rules, signed links, search) lives in `eco_common`, so there is one copy of each rule.

## Tests

```bash
make test                                   # everything
.venv/bin/python -m pytest tests/aws -q     # one area
.venv/bin/python -m pytest tests -q -k tagger
```

- **AWS is mocked with [moto](https://github.com/getmoto/moto).** Each test builds the DynamoDB table and bucket it needs,
  so no account or network is involved.
- **Handlers are loaded by path** (`tests/aws/aws_helpers.py: load_function`), because every function's file is called
  `app.py`. `api_event` builds the API Gateway event, with the Cognito claims a request would carry.
- **Tokens are signed locally.** The Cloud Run tests generate a key pair, serve its public half as a JWKS and sign test
  tokens with the private half, so the real verification code runs.
- **The ML models are never loaded in tests.** `model.py` and `clip_check.py` import PyTorch inside functions, and the
  tests pass fake scorers and describers.
- A test for a bug fix should fail without the fix. Several tests in `tests/aws/test_notifications.py` and
  `tests/aws/test_media.py` came from real failures.

## Add an API function

1. Create `services/aws/<name>/app.py` with a `handler(event, context)`.
2. Add a `AWS::Serverless::Function` to `infra/aws/template.yaml` with its **own** least-privilege policy (name the
   actions and the resources; no `*`), and an `Api` event. Routes need a Cognito token unless you opt out, and only
   sign-up opts out.
3. Check who the caller is with `user_claims(event)`, and check access with `can_view_file` before creating any signed link.
4. Write the tests, then `make lint` (it runs `cfn-lint` on the template). `make test` also translates the template with
   SAM offline (`tests/aws/test_template_transform.py`), which catches SAM-only mistakes `cfn-lint` misses.

## Add a species

Tags come from `services/gcp/detector/model_config.json`, not from code:

- `labelMap` turns SpeciesNet's names into ours (`"red fox": "fox"`).
- `secondOpinion` lists which boxes CLIP may re-check (`trusted`, `accept`, `refine`), its thresholds, and one text prompt
  per class. Include distractor classes: CLIP picks among the prompts it is given.
- `pets` gives colours and breeds for the species that get a description (only cats and dogs today).

Run `eval/run_eval.py` on a few photos of the new species before you trust the change ([EVALUATION.md](EVALUATION.md)).
Older files are not re-tagged; a pet's description is computed when the file is uploaded.

## Change the web UI

```bash
cd web && cp .env.example .env     # fill in the stack outputs
npm ci && npm run dev              # http://localhost:5173
```

The UI is formatted with Prettier and linted with ESLint (`npm run format`, `npm run lint`); CI fails on unformatted
code or any lint warning. `make demo` builds and serves the demo, which needs no cloud account.

The APIs answer one web origin at a time, so a local dev server needs the stack deployed with
`AllowedOrigin=http://localhost:5173` (see the [runbook](RUNBOOK.md#allowed-web-origin-cors)).
`web/scripts/capture-screens.cjs` runs the UI with a mocked backend and takes the README screenshots.

**Demo mode.** `VITE_DEMO=1 npm run build -- --base ./` builds the UI against a backend simulated in the browser
(`web/src/demo/backend.ts`): same routes and response shapes, the access, query and lost-pet rules ported from
`eco_common`, and sample photos whose tags, colours, breeds and embeddings come from the real detector
(`web/scripts/build-demo-data.py`, which writes `web/public/demo/`). The `pages` workflow publishes it at `/demo/`.
If a route or response shape changes in the backend, change the demo backend too.

**Web tests.** `npm test` runs Vitest unit tests on the pure logic (`web/tests/unit`: tag-query validation, lost-pet
scoring, float16 embedding decoding, chatbot parsing). `npm run test:e2e` builds the demo and drives it in Chromium with
Playwright (`web/tests/e2e`): upload, duplicate refusal, search by tag, lost-pet ranking, search by uploaded file,
chatbot and alerts. Both run in CI. They exercise the UI against the simulated backend, not against real AWS or
Google Cloud. Set `PW_CHROMIUM` to a Chromium binary if `npx playwright install` is not possible.

## Change the model evaluation

`eval/fetch_dataset.py` builds the photo list, `eval/run_eval.py` runs the detector's own code, `eval/score.py` and
`eval/plot_results.py` produce the tables and charts. Re-run all four and commit the new `eval/results/` together with the
README and [EVALUATION.md](EVALUATION.md) numbers they change.
