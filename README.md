# Aussie EcoGuard

**A multi-cloud, serverless platform that spots invasive pests and lost pets in wildlife photos and videos.**

Users upload photos and videos; the system finds the animals in them with computer-vision models, tags each
file with species and counts, and lets people search by tag, by thumbnail or by uploading a photo, find lost
cats and dogs by appearance, ask a chatbot in plain English, and get e-mail alerts when a species they watch
is seen.

[![CI](https://github.com/VLucasChen/aussie-ecoguard/actions/workflows/ci.yml/badge.svg)](https://github.com/VLucasChen/aussie-ecoguard/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-React-3178C6?logo=typescript&logoColor=white)
![AWS](https://img.shields.io/badge/AWS-Serverless-FF9900?logo=amazonaws&logoColor=white)
![Google Cloud Run](https://img.shields.io/badge/Google%20Cloud-Run-4285F4?logo=googlecloud&logoColor=white)

![Architecture](docs/architecture.png)

## Highlights

- **Two clouds, no shared secret.** AWS runs the serverless core; Google Cloud Run runs the ML, which needs
  more memory than Lambda allows (PyTorch plus 1.1 GB of models). Google Cloud verifies the same Cognito JWTs
  with Cognito's public keys (JWKS); service-to-service calls use an OAuth client-credentials token whose
  secret is read at runtime and never stored.
- **Event-driven pipeline.** Files go straight from the browser to S3 through a presigned URL; EventBridge
  then fans out to thumbnail, video-frame (1 frame / 10 s) and tagging functions. Nothing polls and nothing
  runs when there is nothing to do.
- **Three-model vision pipeline.** MegaDetector finds the animals, SpeciesNet names each one with an
  Australian geofence, and a zero-shot CLIP second opinion recovers what SpeciesNet is weak at (cane toads,
  pets in everyday photos) under strict, configurable rules.
- **Lost-pet search by appearance.** For cats and dogs CLIP also predicts colour and breed and stores an
  image embedding; a photo of a missing pet is ranked against recent public sightings by embedding
  similarity plus breed and colour agreement.
- **Cold start cut from about 7 minutes to about 1.** Loading the models straight from the Cloud Storage mount
  made thousands of small network reads; copying them to in-memory disk first and loading from there,
  behind a startup probe, means no request ever waits on a half-loaded instance.
- **Correct under concurrency.** Content-addressed storage (the SHA-256 is the key and is signed into the
  upload URL), atomic conditional writes for deduplication, and DynamoDB transactions with optimistic locking
  for tags and their index.
- **Private by default.** Private S3 bucket, short-lived signed links minted only after an access check, one
  least-privilege IAM role per function, uploaded query images never stored, private files never e-mailed.

## What it does

| Feature | How |
|---|---|
| Sign-up and sign-in | Cognito: temporary password by e-mail, own password at first sign-in, e-mail verification |
| Upload with deduplication | Browser hashes the file; presigned S3 upload checked against the hash; duplicates get `409` |
| Automatic tagging | Images and video frames are tagged with species and counts on Google Cloud |
| Rejecting bad files | Unsupported types get `415`; corrupted images or videos are marked invalid, removed, and reported to the uploader |
| Search | By species and minimum counts (AND), by thumbnail URL, or by uploading a photo or video (not stored) |
| Lost pets | Recent public sightings of cats and dogs, by description (colour, breed) or by photo |
| Chatbot | Amazon Lex: "show me all photos of foxes spotted yesterday", "help me find a lost ginger cat" |
| Tag management | Bulk add or remove tags on your own files; delete files with their thumbnails, frames and records |
| Alerts | Subscribe to species; SNS e-mails only the subscribers of the species that was seen |

## Tech stack

| Layer | Technologies |
|---|---|
| Web UI | React, TypeScript, Vite, AWS Amplify (Cognito), hosted on Vercel |
| AWS | Cognito, API Gateway (REST), Lambda (13 Python functions), S3, DynamoDB (single table, GSI, Streams, TTL), EventBridge, SNS, Lex V2, SAM / CloudFormation |
| Google Cloud | Cloud Run (detector, search), Cloud Storage (models), Cloud Build, Artifact Registry |
| ML | MegaDetector, SpeciesNet, OpenAI CLIP (zero-shot), PyTorch, OpenCV |
| Quality | pytest with moto (AWS mocked), locally signed tokens for auth tests, cfn-lint, GitHub Actions CI |

## Repository layout

| Path | Contents |
|---|---|
| `infra/aws/template.yaml` | The whole AWS side as code (SAM): auth, API, storage, events, alerts, chatbot, functions |
| `services/aws/` | Lambda functions; `common/` is a shared layer (file records, tag index, search) |
| `services/gcp/detector/` | Cloud Run ML service: model loading, the three-model pipeline, `model_config.json` |
| `services/gcp/search/` | Cloud Run service for search by file and lost-pet photo search |
| `services/gcp/common/` | Cognito JWT verification shared by both Cloud Run services |
| `web/` | The web UI ([web/README.md](web/README.md)) |
| `tools/auth_cli.py` | Command-line client for every API, including the sign-up and sign-in flow |
| `tests/` | Unit tests for every function and service |
| `docs/` | [Deployment and API guide](docs/deployment.md), [data model](docs/data-model.md), [design notes](docs/design-notes.md), architecture diagram |

## Run the tests

No cloud account is needed: AWS is mocked with moto and Cognito tokens are signed locally.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest tests                          # about 330 tests
cfn-lint infra/aws/template.yaml
cd web && npm ci && npm run build     # web UI
```

To deploy your own copy, follow [docs/deployment.md](docs/deployment.md) (AWS SAM, then the two Cloud Run
services, then the web UI).

## Design decisions

- **Why two clouds?** Lambda packages are capped at 250 MB and the models are about 1.1 GB plus PyTorch.
  Cloud Run gives the detector 4 GB and 2 CPUs and scales to zero; everything else stays serverless on AWS.
- **Why copy the models at start-up instead of baking them into the image?** The image stays small and a new
  model version is a configuration change (`MODEL_DIR`, `model_config.json`), not a rebuild. The cost is
  about 20 seconds of copying per cold start.
- **Why a second opinion instead of one model?** SpeciesNet is trained on camera-trap images. It rarely
  recognises cane toads and mixes up pet cats and dogs in ordinary photos. CLIP only re-checks those known
  weak spots, may only answer within an allowed set, and needs more confidence to overturn a named cat or dog.
- **Why store tags twice?** A map on the file answers "what is in this file"; one index item per tag
  (`TAG#fox`, `0002#<sha256>`) turns "at least two foxes" into a key-range query instead of a table scan.
  A transaction with a version check keeps both in step.

More in [docs/design-notes.md](docs/design-notes.md).

## Security notes

- Every route except sign-up needs a Cognito ID token (default deny); each service verifies tokens itself.
- The media bucket is private. Gallery links last ten minutes; "open original" requests a fresh
  60-second link at click time, after the access check. A signed link still works for whoever holds it until
  it expires; binding media to the session (for example CloudFront signed cookies) would close that gap.
- The detector only downloads from the project's own bucket (no SSRF) and caps each download at 25 MB.

## Known limits and next steps

- Accuracy was only checked on a small set of our own photos, so no figure is claimed for unseen data.
  **Next:** an evaluation harness on public camera-trap data, comparing SpeciesNet alone with the CLIP
  second opinion (per-species precision, recall and a confusion matrix).
- CPU inference takes about 7 seconds per image; GPUs, batching or a quantised model would speed it up.
- Video is sampled once every 10 seconds, so an animal seen only between samples is missed.
- Lost-pet search covers cats and dogs, and ranks by similarity of appearance; it does not identify an animal.
- Query results are not paginated.

## About

Originally built as a four-person team project for Monash University's FIT3184 (Cloud Computing), 2026.
This repository is my portfolio copy, maintained by **Yichen (Lucas) Huang**.

**My contributions:** I built the first version of the multi-cloud backend and ML pipeline: the AWS SAM
template, the Lambda functions, the S3 and DynamoDB design, and the integration between the tagger and the
Google Cloud detector. I also worked on Cognito authentication and the cross-cloud token checks, and fixed
front-end session handling and accessibility. After the course I made the service reject corrupted uploads,
added BMP support, shortened media links, and set up CI and these docs.
