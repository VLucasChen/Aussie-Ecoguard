<h1 align="center">Aussie EcoGuard</h1>

<p align="center">
  <b>Which animals are on camera, answered from photos and videos.</b><br>
  A multi-cloud, serverless platform that finds invasive pests and lost pets in wildlife footage, tags every upload
  automatically, and lets people search, ask a chatbot and get alerts.
</p>

<p align="center">
  <a href="https://vlucaschen.github.io/Aussie-Ecoguard/demo/"><b>Interactive demo</b> (simulated backend)</a> ·
  <a href="https://vlucaschen.github.io/Aussie-Ecoguard/"><b>Project page</b></a> ·
  <a href="docs/video/ecoguard-demo.mp4"><b>Demo video</b></a> ·
  <a href="#run-the-tests"><b>Run it</b></a> ·
  <a href="docs/ARCHITECTURE.md"><b>Architecture</b></a> ·
  <a href="docs/DECISIONS.md"><b>Decisions</b></a> ·
  <a href="docs/RUNBOOK.md"><b>Runbook</b></a> ·
  <a href="docs/FAQ.md"><b>FAQ</b></a>
</p>

<p align="center">
  <a href="https://github.com/VLucasChen/Aussie-Ecoguard/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/VLucasChen/Aussie-Ecoguard/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="TypeScript and React" src="https://img.shields.io/badge/TypeScript-React-3178C6?logo=typescript&logoColor=white">
  <img alt="AWS serverless" src="https://img.shields.io/badge/AWS-Serverless-FF9900?logo=amazonaws&logoColor=white">
  <img alt="Google Cloud Run" src="https://img.shields.io/badge/Google%20Cloud-Run-4285F4?logo=googlecloud&logoColor=white">
  <img alt="PyTorch" src="https://img.shields.io/badge/ML-PyTorch%20%2B%20CLIP-EE4C2C?logo=pytorch&logoColor=white">
  <img alt="Lint: ruff" src="https://img.shields.io/badge/lint-ruff-261230">
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-blue"></a>
</p>

Feral pigs, foxes and cane toads damage Australian ecosystems, and a lost cat or dog is hard to find. Both problems start
with the same thing: a pile of camera photos nobody has time to look through. Aussie EcoGuard takes the uploads, finds and
names the animals in them, and turns the pile into something you can query: "at least two foxes", "a ginger cat seen this
week", or "e-mail me when a cane toad appears". The hard part is not one model but the system around it: a 1.1 GB model
that must not make anyone wait, uploads that must never be stored twice, and two clouds that must trust each other
without sharing a secret.

*Built with a four-person team: I built the backend and the machine-learning pipeline, then continued the project on my own after the group project ended. See [My role](#my-role).*

<p align="center">
  <a href="docs/video/ecoguard-demo.mp4"><img src="docs/images/tour.gif" width="85%" alt="A tour of the web UI: uploading a photo and seeing the detected species, searching by tag, matching a lost cat by photo, and asking the chatbot about foxes"></a>
  <br><sub>Upload, search, lost-pet matching and the chatbot in the web UI (backend mocked, see <a href="#screens">Screens</a>).</sub>
</p>

<p align="center">
  <img src="docs/architecture.png" width="100%" alt="Architecture: the browser talks to API Gateway and S3 on AWS; EventBridge fans each upload out to thumbnail, video-frame and tagging functions; the tagger calls a detector on Google Cloud Run with a Cognito machine token; results go to DynamoDB, and DynamoDB Streams drive e-mail alerts through SNS. Failed asynchronous events go to an SQS dead-letter queue watched by CloudWatch alarms. A search service on Cloud Run handles search by uploaded file and lost-pet search by photo.">
</p>

## Highlights

- **Two clouds, no long-lived shared secret.** AWS handles uploads, data and alerts; Google Cloud Run runs the models and
  verifies Cognito tokens with their public keys.
- **Cold start cut from about 7 minutes to about 1** by copying the 1.1 GB of models to in-memory disk behind a startup
  probe.
- **Cane toad recall from 0% to 74%** by adding a constrained CLIP second opinion, measured on 420 photos, with 95% to 100%
  precision across the six target species.
- **About 340 tests at 90% line coverage**, with AWS mocked by moto, plus Playwright tests for the web UI.

## My role

Aussie EcoGuard began as a four-person group project (2026).

**During the group project** I built the backend and the machine-learning pipeline:

- **AWS:** the SAM infrastructure, SHA-256 deduplicated uploads, the event-driven thumbnail, video-frame and tagging
  functions (building on a teammate's first versions of the upload, thumbnail and frame modules), the DynamoDB tag index,
  SNS species alerts and the Lex chatbot.
- **Google Cloud:** the Cloud Run detector (MegaDetector, SpeciesNet, CLIP), the search service and the lost-pet search.
- **Deployment and testing:** deployment on both clouds, and automated tests written with teammates.
- **Authentication, API authorisation and IAM controls**, including the checks between the two clouds: built together with
  a teammate.
- **Web front end:** built mainly by teammates; I also fixed its session handling and accessibility.

**Afterwards** I continued the project on my own. I measured the detector on 420 photos, built the browser demo
published to GitHub Pages, added the web unit and Playwright tests, the failed-event queue with alarms, database
backups, coverage and dependency-audit checks in CI, and restructured the documentation.

## How it works

1. The browser hashes the file (SHA-256), asks for a presigned URL, and uploads straight to S3. The hash is signed into
   the URL, so S3 refuses content that does not match it, and a duplicate is recognised before any bytes move.
2. S3 emits an event. EventBridge starts a thumbnail function and, for video, a frame extractor (one frame every 10 s),
   then the tagger.
3. The tagger hands the detector short-lived download links and a Cognito machine token. The detector runs
   **MegaDetector** (where are the animals), **SpeciesNet** with an Australian geofence (which species), and a zero-shot
   **CLIP** second opinion on the cases SpeciesNet is weak at. Cats and dogs also get a colour, a breed and an image
   embedding.
4. One DynamoDB transaction saves the tags and a per-tag index. Queries such as "at least two foxes" become key-range
   lookups, not scans.
5. DynamoDB Streams feed SNS, and only subscribers of the species that was seen get an e-mail.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the full flow, the trust model between the clouds and the access rules.

## What it does

| Feature | How |
|---|---|
| Sign-up and sign-in | Cognito: temporary password by e-mail, own password at first sign-in, e-mail verification |
| Upload with deduplication | Content-addressed keys, atomic conditional writes, presigned upload checked against the hash |
| Automatic tagging | Species and counts for images, and for videos one frame every 10 s |
| Rejecting bad files | Unsupported types get `415`; a corrupted image or video is marked invalid, removed and reported |
| Search | By species and minimum counts (AND), by thumbnail URL, or by uploading a photo or video that is never stored |
| Lost pets | Recent public sightings of cats and dogs, by description or by a photo of the missing pet |
| Chatbot | Amazon Lex: "show me all photos of foxes spotted yesterday", "help me find a lost ginger cat" |
| Tag management | Bulk add or remove tags on your own files; delete files with their thumbnails, frames and records |
| Alerts | Subscribe to species; private files are never e-mailed |

## Screens

<p align="center">
  <img src="docs/images/upload.jpg" width="49%" alt="Upload page: a fox photo uploaded, and the server's verdict, 'Upload complete and processed. Detected: fox x 1'">
  <img src="docs/images/search.jpg" width="49%" alt="Search results: four fox photos with their tags, and the bulk tag management panel">
</p>
<p align="center">
  <img src="docs/images/lost-pet.jpg" width="49%" alt="Lost-pet search by photo: three sightings ranked by match, 97%, 71% and 52%">
  <img src="docs/images/chatbot.jpg" width="49%" alt="Chatbot: 'show me all photos of foxes spotted in the last 7 days' answered with four links and the matching photos">
</p>
<p align="center"><sub>These are screenshots of the real web UI. The backend is mocked in the browser by
<a href="web/scripts/capture-screens.cjs"><code>capture-screens.cjs</code></a>, so the sightings and match scores are
illustrative. The photos are openly licensed from iNaturalist; <a href="docs/images/CREDITS.md">credits</a>.</sub></p>

## Engineering decisions

Each value below came from running the deployed services; [DECISIONS.md](docs/DECISIONS.md) has the reasoning and the costs.

- **Cold start from about 7 minutes to about 1.** Loading the models from the Cloud Storage mount made thousands of small
  network reads. Copying them to in-memory disk first (about 20 s) and loading from there (about 30 s), behind a startup
  probe, means no request ever waits on a half-loaded instance.
- **A second model only where the first fails.** SpeciesNet rarely recognises cane toads and confused a pet dog with a
  cat in ordinary video. CLIP re-checks only those boxes, may only answer from a short list, and needs 0.6 confidence
  (0.8 to overturn a cat or dog). Letting it choose freely called emu chicks "cat".
- **One inference at a time, in batches of four.** About 7 s per image on the two CPU cores, so a lock queues requests
  instead of letting threads fight over the cores, and four images per request keeps each call far inside the timeout.
- **Content-addressed storage.** The SHA-256 is the key and is signed into the upload URL, so deduplication is free and
  a client cannot claim one hash and upload other bytes.
- **Tags stored twice, changed in one transaction.** A map answers "what is in this file", an index answers "which files
  have at least two foxes", and an optimistic version check keeps them in step under concurrent edits.
- **No long-lived shared secret between clouds.** Google Cloud verifies Cognito's JWTs with its public keys. For service
  calls the Lambda reads its OAuth client secret from Cognito at run time and exchanges it for a short-lived token;
  nothing is hard-coded or sent to Google Cloud.
- **Short-lived media links, minted after the access check.** Gallery links last ten minutes; "open original" asks for a
  fresh 60-second link at click time.

Problems found by running it, such as a clock difference that made fresh tokens look "not yet valid", are in the table at
the end of [DECISIONS.md](docs/DECISIONS.md).

## Evaluation

Measured on 420 openly licensed photos taken in Australia: six target species (50 photos each) and 120 photos of native
animals that must not get a target tag. [Method, limits and how to reproduce](docs/EVALUATION.md).

| Species | SpeciesNet alone: recall | + CLIP second opinion: recall | Precision, + CLIP |
|---|---|---|---|
| fox | 74% | 74% | 95% |
| feral pig | 62% | 62% | 100% |
| **cane toad** | **0%** | **74%** | 97% |
| rabbit | 78% | 78% | 100% |
| cat | 76% | 76% | 97% |
| dog | 60% | 60% | 100% |

- **The second opinion earns its place.** SpeciesNet never named a cane toad (0 of 50); with CLIP the pipeline finds 37 of
  50. The cost is small: across the 300 target-animal photos CLIP added 3 wrong tags (two dogs named fox, one cat named cane
  toad), and across the 120 native-animal photos it added none.
- **It rarely names the wrong animal; it misses some.** Precision is 95% to 100%, and most misses are photos where the
  detector found no animal at all. None of the 120 native-animal photos got a target tag.
- Only 50 photos per species, and they are ordinary photos rather than camera-trap frames, so the intervals are wide
  (for example dog 46% to 72%).

## Try the demo

**[vlucaschen.github.io/Aussie-Ecoguard/demo](https://vlucaschen.github.io/Aussie-Ecoguard/demo/)** runs the real web UI
with the backend simulated in your browser, so it needs no account and costs nothing. Upload a sample photo, search by
species, match a lost cat by photo, ask the chatbot, and edit or delete your own uploads. The sample photos carry the
real detector's output (tags, colours, breeds and CLIP embeddings, from `web/scripts/build-demo-data.py`), and the
query, access and lost-pet ranking rules are ported from the backend. The models themselves do not run in the browser,
so a photo of your own gets no tags there.

## Run the tests

No cloud account is needed: AWS is mocked with moto and Cognito tokens are signed locally.

```bash
make test        # about 340 tests, 90% line coverage (CI fails below 85%)
make lint        # ruff, and cfn-lint on the template
make web         # format, lint, type-check, unit tests and build the web UI
make live-test   # smoke test against a deployed copy (written, not yet run: needs a deployment, see docs/INTEGRATION_TESTS.md)
make web-e2e     # Playwright tests: upload, duplicate, search, lost pet, chatbot, alerts (demo build)
```

To deploy your own copy (AWS SAM, then two Cloud Run services, then the web UI), follow [docs/RUNBOOK.md](docs/RUNBOOK.md).

> **Cost.** An idle deployment costs very little, but it is not free: storage for the uploads and the 1.1 GB of models, and
> Cloud Run if you keep an instance warm. Set a budget alert first and see [Cost and Clean up](docs/RUNBOOK.md#cost) in the runbook.

## API

All routes except sign-up need a Cognito ID token. Full reference in the [runbook](docs/RUNBOOK.md#api-reference).

| Endpoint | What it does |
|---|---|
| `POST /signup` | Create an account; Cognito e-mails a temporary password |
| `POST /uploads` | Check a file's hash for duplicates and return a presigned upload URL |
| `GET /uploads/{sha256}` | Processing status of your upload: `PENDING`, `READY` (with tags) or `INVALID` |
| `POST /query/tags` | Files with at least the given counts of each species (AND) |
| `GET /query/thumbnail` | The full-size file for a thumbnail URL |
| `GET /query/link` | A fresh 60-second link for a file you may see |
| `POST /query/lost-pet` | Recent public sightings of a cat or dog, by description or by photo description |
| `POST /tags`, `POST /files/delete` | Bulk tag edits and deletes on your own files |
| `GET /subscriptions`, `POST /subscriptions` | Read and change the species you get alerts for |
| `POST /chat` | Talk to the Lex chatbot |
| `POST /search/by-file`, `POST /search/lost-pet` (Cloud Run) | Search by an uploaded file or photo; the file is never stored |

## Documentation

| | |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Components, one upload end to end, how the clouds trust each other |
| [Decisions](docs/DECISIONS.md) | What was chosen, why, what it costs, and the problems found by running it |
| [Evaluation](docs/EVALUATION.md) | How the detector was measured on 420 photos, with limits and how to reproduce |
| [Runbook](docs/RUNBOOK.md) | Deploying to your own AWS and Google Cloud accounts, API reference, **cost and clean-up** |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | Symptoms, causes and fixes |
| [Development guide](docs/DEVELOPMENT.md) | Code and test layout, adding a function or a species |
| [Live integration test](docs/INTEGRATION_TESTS.md) | A smoke test of a deployed copy: sign-in, cross-cloud token, upload to tags, delete (written, not yet run) |
| [Data model](docs/DATA_MODEL.md) | The DynamoDB table, items and query patterns |
| [FAQ](docs/FAQ.md) | Questions people usually ask about the design |

## Tech stack

| Layer | Choice |
|---|---|
| Web UI | React, TypeScript, Vite, AWS Amplify; a static site (deployed on Vercel in the runbook) |
| AWS | Cognito, API Gateway (REST), 13 Python Lambda functions, S3, DynamoDB (single table, GSI, Streams, TTL), EventBridge, SNS, Lex V2, SQS and CloudWatch alarms for failed events, SAM |
| Google Cloud | Cloud Run (detector and search services), Cloud Storage for models, Cloud Build, Artifact Registry |
| ML | MegaDetector, SpeciesNet, CLIP, PyTorch (CPU), OpenCV |
| Quality | pytest and moto (about 340 tests, 90% coverage), Vitest and Playwright for the UI, cfn-lint and an offline SAM translation check, ruff, pip-audit and npm audit, GitHub Actions, an [evaluation harness](docs/EVALUATION.md) for the models |

## Status and limitations

- **The models are used as published.** MegaDetector, SpeciesNet and CLIP were not trained or fine-tuned here; the work
  is the system around them. Accuracy is measured on 420 ordinary photos (see [Evaluation](#evaluation)); it has not been
  measured on camera-trap footage. **Next:** the same comparison on public camera-trap data, and a box-level check of counts.
- **No automated test has run against a live deployment yet.** The system was deployed and exercised by hand (the
  figures under [Engineering decisions](#engineering-decisions) come from that); the automated tests use mocked AWS
  (moto) and, for the UI, a backend simulated in the browser. [A live smoke test](docs/INTEGRATION_TESTS.md) is written
  but not yet run, the failed-event queue, alarms and backups were added after the last deployment, and the hosted demo
  has no real backend. **Next:** deploy a copy and run the smoke test.
- **Inference is CPU-only**, about 7 s per image. GPUs, batching across requests or a quantised model would speed it up.
- **Video is sampled once every 10 s**, so an animal visible only between samples is missed.
- **Lost-pet search covers cats and dogs** and ranks by similarity of appearance; it does not identify an animal.
- **A signed media link works for whoever holds it** until it expires. The window is short, but closing it needs media
  bound to the session, for example CloudFront signed cookies.
- Query results are not paginated, and sign-up has throttling but no CAPTCHA or WAF.

## Contact

**Lucas Huang** · [github.com/VLucasChen](https://github.com/VLucasChen) · [linkedin.com/in/lucasvchen](https://www.linkedin.com/in/lucasvchen)

MIT licence, see [LICENSE](LICENSE).
