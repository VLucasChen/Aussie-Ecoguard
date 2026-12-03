# Architecture

![Architecture](architecture.png)

Source: [`architecture.drawio`](architecture.drawio) (open in [draw.io](https://app.diagrams.net)).

## The shape of the system

| Part | Runs on | Job |
|---|---|---|
| Web UI | Vercel (static React site) | Upload, search, tag management, chatbot, alerts. Uses no cloud service of its own |
| Identity | AWS Cognito | Admin-created users with a temporary password, e-mail verification, short-lived JWTs, a machine client for service calls |
| API | API Gateway (REST) + 13 Lambda functions | Every route except sign-up is behind a Cognito authorizer |
| Storage | S3 (private) + DynamoDB (single table) | Original files, thumbnails and frames; file records and a per-tag index |
| Events | EventBridge, DynamoDB Streams | Fan out an upload to thumbnail, video-frame and tagging functions; turn tag changes into alerts |
| Alerts | SNS | One topic; each subscription carries a per-species filter policy |
| Chatbot | Amazon Lex V2 + a fulfilment Lambda | Intents and slots in, the same searches as the REST API out |
| ML detector | Google Cloud Run | MegaDetector, then SpeciesNet with an Australian geofence, then a CLIP second opinion |
| Search service | Google Cloud Run | Search by an uploaded file and lost-pet search by photo, without storing the query file |
| Models | Cloud Storage bucket | About 1.1 GB, mounted read-only and copied to memory at start |
| Operations | SQS, CloudWatch | Failed background events kept for 14 days; alarms on them, on tagger errors and on API 5xx |

## Why two clouds

The models are about 1.1 GB plus PyTorch. A Lambda package is capped at 250 MB, and the detector wants 4 GB and two
CPUs. Cloud Run gives that and scales to zero when idle. Everything else stays serverless on AWS, which keeps the idle
cost close to nothing.

## One upload, end to end

1. **Hash.** The browser computes the file's SHA-256 and sends only the hash and metadata to `POST /uploads`.
2. **Presign.** The function writes a `PENDING` record with a conditional put (the check and the write are one atomic
   step) and returns a presigned S3 URL with the checksum signed in. A duplicate gets `409`.
3. **Upload.** The browser sends the file straight to S3, which rejects content that does not match the hash.
4. **Fan out.** S3 emits `Object Created`; EventBridge rules on the `images/` and `videos/` prefixes start the
   thumbnail function (longest side 256 px, aspect ratio kept) and, for videos, the frame extractor (one frame every
   10 s). Anything they write goes to `thumbnails/` or `frames/`, which the rules do not match, so nothing loops.
5. **Tag.** The tagger signs short-lived download links, gets a machine token from Cognito and calls the detector. The
   detector never holds AWS credentials and downloads only from the project's own bucket.
6. **Detect.** MegaDetector finds animal boxes, SpeciesNet names each one, and CLIP re-checks the boxes SpeciesNet is
   weak on. Cats and dogs also get a colour, a breed and an image embedding.
7. **Save.** One DynamoDB transaction writes the tags and their index items under an optimistic version check, marks
   the file `READY` and adds it to the recent-files index.
8. **Notify.** The change reaches DynamoDB Streams; the notifier publishes to SNS, and only subscribers of that species
   get an e-mail. Private files are never e-mailed.

A file that cannot be decoded is marked `INVALID` with a reason and its object is deleted. Nothing is retried, because
corruption is permanent.

## How the clouds trust each other

There is no long-lived shared secret between the clouds. Cognito signs its tokens with a private key and publishes the
public keys (JWKS), and Google Cloud verifies them itself. The tagger Lambda reads its own OAuth client secret from
Cognito at run time and exchanges it for a short-lived machine token.

| | User token | Machine token |
|---|---|---|
| Used by | The browser, towards the search service | The tagger Lambda, towards the detector |
| Type | ID token, audience must be the web client | Access token from the client-credentials flow |
| Checked for | Signature, issuer, audience, expiry | Signature, issuer, client id and the `ecoguard-ml/detect` scope |
| Lifetime | 15 minutes | 60 minutes |
| Secret | None | Read from Cognito at run time, held in memory only |

For search by file the user's own token is forwarded from the search service to the detector and then to the AWS API, so
each service checks the user itself and AWS applies its access rules to the real caller.

## Who can see what

A file is `public` (every signed-in user) or `private` (its uploader only). Private files never appear in lost-pet
search or in e-mail, and a record without a visibility counts as private. Access is checked before a signed link is
created, never after. Data model: [DATA_MODEL.md](DATA_MODEL.md). Deploying it: [RUNBOOK.md](RUNBOOK.md).
