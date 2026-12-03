# Runbook

How to deploy Aussie EcoGuard to your own AWS and Google Cloud accounts, how each part works, and the API reference. For the overview see the [README](../README.md).

## Contents

- [Deploy the AWS core](#deploy-the-aws-core-from-aws-cloudshell)
- [How it works](#upload-pipeline): upload pipeline, API reference, access rules, lost-pet search, chatbot, notifications
- [Deploy Google Cloud](#google-cloud-in-one-step-from-google-cloud-shell)
- [Deploy the web UI](#deploy-the-web-ui-vercel)
- [Try every feature](#try-every-feature-from-the-command-line)
- [Cost](#cost), [Failures and alarms](#failures-and-alarms), [Back up and restore](#back-up-and-restore) and [Clean up](#clean-up)

## Deploy the AWS core (from AWS CloudShell)

1. Sign in to your AWS account in `ap-southeast-2` (or the region you prefer, and change it everywhere below) and open CloudShell.
2. Get the code: `git clone https://github.com/VLucasChen/Aussie-Ecoguard`.
3. Deploy. Only the media functions need a third-party library (OpenCV), which the build script
   downloads into a Lambda layer, so `sam build` and Docker are not needed
   (if CloudShell has no SAM CLI: `pip install aws-sam-cli`):

   ```bash
   cd Aussie-Ecoguard/infra/aws
   bash build_layers.sh  # once, and again only if opencv-layer-requirements.txt changes
   sam deploy --guided   # stack name: ecoguard-dev, region: ap-southeast-2
   ```

   Answer **y** when SAM warns that `SignUpFunction` has no authorization: `/signup` is the only public route.
   `AllowedOrigin` defaults to the local web dev server (`http://localhost:5173`); once the web UI is hosted, set it to
   that URL (`--parameter-overrides AllowedOrigin=https://<your site>`, see [Allowed web origin](#allowed-web-origin-cors)).
4. Note the outputs (`ApiUrl`, `UserPoolId`, `UserPoolClientId`, `CognitoIssuer`, `TokenEndpoint`,
   `MachineClientId`, `MediaBucketName`, `FilesTableName`, `ChatBotId`). They are not secret.

## Upload pipeline

1. `POST /uploads` with `{sha256, contentType, size, fileName}` (the browser hashes the file;
   optional `"visibility": "private"` makes the file visible to its uploader only, see
   [Who can see what](#who-can-see-what)).
   A duplicate returns **409**. Its response carries the existing URLs only when that file is public or belongs to the
   caller; for another user's private file it holds just a generic "already uploaded" message. Files are de-duplicated by
   SHA-256 across all users, so a private file someone else has uploaded makes the same content return 409 without a link.
   Otherwise the response holds a presigned `PUT` URL and the exact headers to send. S3 checks the content against the SHA-256 in the URL.
   A record whose upload never arrives expires after an hour (DynamoDB TTL); once the object is in
   S3 the media function removes that expiry, so a slow detector cannot lose a real upload.
   A file that is still untagged after 10 minutes (say the detector was down or not configured) is
   not treated as a duplicate when its original uploader sends it again, which re-runs the thumbnail
   and tagging functions (anyone else gets a duplicate answer, so no one can take over a file).
   Accepted types: JPEG, PNG, WebP and BMP images; MP4, MOV and AVI videos (anything else gets **415**).
   The browser also decodes an image before sending it, so an obviously corrupted file is stopped
   there; the server checks again, because the API cannot see the bytes (see "Corrupted uploads" below).
2. The file lands in `images/<sha256>.<ext>` or `videos/<sha256>.<ext>`; EventBridge then calls
   - `thumbnail` for images: longest side 256 px, aspect ratio kept, JPEG quality 75, saved as `thumbnails/<sha256>.jpg`;
   - `video_frames` for videos: one frame every 10 s in `frames/<sha256>/`, the first one also as the thumbnail.
3. `tagger` sends the image (or the video's frames, in batches of 4) to the Google Cloud detector
   as presigned links with a Cognito machine token, then saves species and counts (a video counts
   the most animals seen in any one frame), marks the file `READY` and updates the tag index.
   For images it also keeps each animal's box and, for cats and dogs, the colour, breed and CLIP
   embedding the detector worked out: that is what the lost-pet search compares.

**Corrupted uploads.** The upload API only sees the hash and metadata, and S3's checksum proves the
bytes match the hash, not that they form a valid image. So the thumbnail / video-frames function (or
the detector, which reports an image it cannot read) marks an unreadable file `INVALID` with a reason,
deletes the stored object and stops: corruption is permanent, so nothing is retried. The record stays
for a day (TTL) so the uploader can see why. Uploading the same bytes again returns **422**, and
`GET /uploads/{sha256}` (uploader only) reports `PENDING`, `READY` (with the tags) or `INVALID`,
which is what the web UI polls after an upload. A file that already has tags is never marked invalid.


## API reference

All routes except `POST /signup` need the Cognito **ID token** as the `Authorization` header value
(API Gateway's Cognito authorizer takes the token itself; the Cloud Run services below take
`Bearer <token>`). File URLs in requests can be the canonical URL, a signed URL from a response,
or the thumbnail URL.
Responses carry canonical URLs (`fileUrl`, `thumbnailUrl`) to identify files and signed links
(`fileSignedUrl`, `thumbnailSignedUrl`, `previewUrl`) that open in a browser for ten minutes.
A signed link works for whoever holds it until it expires, so the web UI's "open original" does not use
those: it asks `GET /query/link?sha=<sha256>&kind=file|thumbnail` for a fresh 60-second link at click
time, and that request is checked against the signed-in user like every other query. Links inside
alert e-mails last an hour, because they are read later.

| Route | Body / query | Result |
|---|---|---|
| `POST /signup` | `{"email", "firstName", "lastName"}` | Account created; Cognito emails a temporary password |
| `GET /me` | | The signed-in user's profile |
| `GET /uploads/{sha256}` | | Processing status of your own upload: `PENDING`, `READY` (with `tags`) or `INVALID` (with a `message`); anyone else's, or an unknown hash, is 404 |
| `GET /query/link` | `?sha=<sha256>&kind=file\|thumbnail` | A 60-second signed link for a file you may see (404 otherwise) |
| `POST /uploads` | `{"sha256", "contentType", "size", "fileName"}` | Presigned upload URL, or **409** if the content already exists |
| `POST /query/tags` | `{"fox": 2, "cane toad": 1}`, or `["cat"]` for species only | Files with at least 2 foxes **and** at least 1 cane toad; `previewUrl` is the thumbnail for images and the video for videos |
| `GET /query/species` | `?name=cat` (repeat or comma-separate for several, AND) | Files containing those species |
| `GET /query/thumbnail` | `?url=<thumbnail URL>` | The full-size file's URL |
| `POST /query/lost-pet` | `{"species": "cat", "colour": "ginger", "breed": "...", "days": 30}` (any of the three words) | Recent public sightings of a matching pet, best match first, with the pet's box in each image |
| `POST /tags` | `{"url": [...], "tags": ["fox,2", "rabbit"], "operation": 1}` | `1` adds (count defaults to 1); `0` removes that many, or the whole tag without a count; tags a file does not have are ignored |
| `POST /files/delete` | `{"urls": [...]}` | Deletes the file, thumbnail and video frames, and its DB entries in one transaction |
| `GET /subscriptions` | | Species you get alerts for, and whether the subscription is confirmed |
| `POST /subscriptions` | `{"species": ["fox", "cane toad"]}`, or `[]` to unsubscribe | Subscribes your own verified e-mail; AWS sends a confirmation e-mail first |
| `POST /chat` | `{"message": "show me all photos of foxes spotted yesterday"}` | The chatbot's reply, the intent and slots it understood, and the matching files with signed links |

Search service (Google Cloud, `Authorization: Bearer <ID token>`, multipart form field `file`).
It passes the same user token on to the detector and to the AWS API, and never stores the file:

| Route | Upload | Result |
|---|---|---|
| `POST /search/by-file` | An image, or a video (one frame per 10 s is checked, up to 16) | The species found (`detectedTags`) and every stored file that contains that set of species |
| `POST /search/lost-pet` | A photo of the missing cat or dog; optional form field `days` (default 30) | The pet as described (species, colour, breed) and recent public sightings that look like it |

Tag edits and deletes are allowed only for the file's uploader; the response lists each URL as
`updated`/`deleted`, `notFound`, `forbidden` or `invalid`.

## Who can see what

Each file is either `public` (default) or `private`, chosen at upload.

| | `public` | `private` |
|---|---|---|
| Tag, species, thumbnail queries, chatbot, search by file | every signed-in user | the uploader only |
| Lost-pet search (words or photo) | every signed-in user | never searched, not even for the uploader (it looks for public sightings) |
| E-mail alerts to subscribers | sent | **not sent** (alerts carry signed links) |
| Edit tags, delete | uploader only | uploader only |

The check runs before any signed link is created, a thumbnail URL of a file you may not see answers
exactly like an unknown one, and a duplicate-upload answer reveals another user's file only if it is
public. Records without a visibility are treated as private. `python3 tools/security_smoke_check.py`
runs a quick check of these rules.

## Lost-pet search

When a cat or dog is detected in an uploaded image, the detector also asks CLIP for its colour
and breed (top three of each, from the lists in `model_config.json`) and computes an image
embedding of the animal. Searching:

- **by words** (`POST /query/lost-pet`, or the chatbot): every word given must be among the
  pet's top colours or breeds; owners' words are mapped first ("orange" means ginger, "staffy"
  a Staffordshire bull terrier, "lab" a labrador retriever).
- **by photo** (`POST /search/lost-pet`): the photo is described the same way, then every sighting
  of that species is returned, ranked by half embedding similarity, a quarter breed agreement and a
  quarter colour agreement. Any two dogs already have a raw similarity of about 0.7, so that part is
  rescaled from 0.6-1.0. A weak match is ranked lower, never hidden: the owner sees the whole
  range and decides. The API returns at most 20; the web page shows the 10 closest for a photo.

Only `public` uploads from the last 30 days (up to 365 with `days`) are searched, newest first
through the `GSI1` recent-files index.

## Chatbot (Lex V2)

The stack creates the bot `ecoguard-<stage>-bot` (locale `en_AU`); `fulfil.py` answers every intent:

| Intent | Example | Slots |
|---|---|---|
| `FindSightings` | "Show me all photos of foxes spotted yesterday", "show photos of foxes from last week", "find photos with at least 2 feral pigs" | `species` (asked for if missing), `date` (AMAZON.Date: yesterday, last week, this month...), `count` |
| `FindUploads` | "Show me all animals uploaded on October 31", "what was uploaded yesterday" | `date` (optional: without a time, the last 7 days) |
| `FindLostPet` | "Help me find a lost ginger cat", "I lost my black labrador" | `petSpecies`, `colour`, `breed` (all optional) |
| `FallbackIntent` | anything else | explains what the bot can do |

Synonyms are resolved by Lex ("foxes", "wild boar", "toads", "bunny"). Dates are read in
`Australia/Melbourne` time (the `TIME_ZONE` setting, which `/chat` also tells Lex). "Spotted"
means uploaded: the search uses the upload time. `AMAZON.Date` holds a single day, week, month or
year, so the fulfilment function first reads the time from what the user typed: ranges ("today and
yesterday"), "this week", "last month", recent times ("the last 24 hours", "2 days ago") and dates
without a year ("29th October", "October 31", "31/10"), which are taken as the most recent such day,
never a future one. A number that belongs to the time is not taken as a count. The reply lists the
files' URLs; `POST /chat` returns the same files with signed links for the web UI.

The bot is served through its built-in test alias (`TestBotAlias`, ID `TSTALIASID`), which always
runs the latest build, so redeploying the template is all a bot change needs. To try it without
the API: Lex console -> `ecoguard-dev-bot` -> English (AU) -> **Test**.

## Tag-based notifications

1. A user subscribes with `POST /subscriptions`. The subscription to the SNS topic carries a
   filter policy such as `{"species": ["cane toad", "fox"]}`, and SNS sends a confirmation e-mail.
2. Whenever a file item is created or changed, DynamoDB Streams calls `notifier` (stream filter:
   file items only). It compares the tags before and after and publishes one message listing the
   species that are new or whose count changed, as the `species` message attribute.
3. SNS delivers the message only to subscribers whose filter matches one of those species. A new
   upload says "spotted", a manual tag change says "updated"; removing a tag sends nothing.

## Google Cloud in one step (from Google Cloud Shell)

`services/gcp/setup.sh` does everything below for you. Take the values from the AWS stack
outputs (CloudFormation → `ecoguard-dev` → Outputs; none of them is secret):

```bash
git clone https://github.com/VLucasChen/aussie-ecoguard && cd aussie-ecoguard
# detector (first run uploads about 1 GB of models, 10+ minutes) and search:
USER_POOL_ID=<UserPoolId> WEB_CLIENT_ID=<UserPoolClientId> API_URL=<ApiUrl> \
  MACHINE_CLIENT_ID=<MachineClientId> MEDIA_BUCKET=<MediaBucketName> services/gcp/setup.sh --detector
# later, to redeploy only the search service:
USER_POOL_ID=<UserPoolId> WEB_CLIENT_ID=<UserPoolClientId> API_URL=<ApiUrl> services/gcp/setup.sh
```

It deploys the detector first, so the search service gets its URL, prints both URLs and checks
that `/whoami` without a token answers 401. Then tell AWS the detector's URL (see below). To test the
cross-cloud check with a real user, sign in and call it with the Cognito **ID token**:
`curl -H "Authorization: Bearer <ID token>" <search URL>/whoami`, or
`python3 tools/auth_cli.py configure --stack ecoguard-dev --search-url <search URL>` then `gcp-whoami`.

## Deploy the search service (from Google Cloud Shell)

The service accepts only Cognito ID tokens, which it verifies with the user pool's public keys
(JWKS), so Cloud Run's own IAM check is turned off for it.

```bash
gcloud config set project "$GCP_PROJECT"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
services/gcp/deploy.sh search --allow-unauthenticated --memory 1Gi --timeout 600 --max-instances 2 \
  --set-env-vars COGNITO_REGION=ap-southeast-2,COGNITO_USER_POOL_ID=<UserPoolId>,COGNITO_WEB_CLIENT_ID=<UserPoolClientId>,ALLOWED_ORIGIN=<AllowedOrigin>,AWS_API_URL=<ApiUrl>,DETECTOR_URL=<detector URL>
```

If an organisation policy blocks `--allow-unauthenticated`, use `--no-invoker-iam-check` instead.

## Deploy the detector (from Google Cloud Shell)

The detector runs MegaDetector (finds animals) -> SpeciesNet (names each box, with the
Australian geofence) -> CLIP (second opinion for boxes SpeciesNet does not put in a target
species; this is what recognises cane toads). The models live in a Cloud Storage bucket
mounted read-only into Cloud Run, so a new model version only changes `MODEL_DIR` / `CLIP_DIR`.

`services/gcp/detector/model_config.json` maps SpeciesNet labels to our tags. When the
geofence rejects SpeciesNet's top guess it falls back to a higher group; two of those groups
have only one member in Australia, so `rabbit and hare family` counts as `rabbit` and
`canis species` as `dog`.

CLIP re-checks only where SpeciesNet is known to be weak, and may only answer with species that
make sense for the box (its top choice, at least 0.6; at least 0.8 to overturn a cat or dog that
SpeciesNet named, as a photo of a cat carrying a rabbit showed):

| SpeciesNet said | CLIP may answer | Why |
|---|---|---|
| anything not a trusted species | cane toad | SpeciesNet rarely recognises cane toads |
| `domestic cat`, `domestic dog` | cat, dog | trained on camera traps, it mixed up a pet dog in a home video (cat in 2 of 6 frames) |
| `carnivorous mammal` | cat, dog, fox | it often names only the group for pets |
| `canine family` | dog, fox | |

Anything still named only by a group (`animal`, `mammal`, `carnivorous mammal`) is dropped, as a
group is not a species to monitor: the tags are species only. CLIP is not given a free choice for
other groups because in testing it called emu chicks "cat".

```bash
BUCKET="$GCP_PROJECT-models"
gcloud storage buckets create gs://$BUCKET --location=australia-southeast1 --uniform-bucket-level-access
services/gcp/detector/upload_model.sh $BUCKET        # both models, ~1.1 GB; or add "speciesnet" / "clip" for one
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --role=roles/storage.objectViewer \
  --member=serviceAccount:$(gcloud projects describe "$GCP_PROJECT" --format='value(projectNumber)')-compute@developer.gserviceaccount.com

services/gcp/deploy.sh detector --allow-unauthenticated --execution-environment gen2 \
  --memory 4Gi --cpu 2 --concurrency 4 --timeout 900 --max-instances 2 --cpu-boost \
  --startup-probe=httpGet.path=/ready,periodSeconds=10,timeoutSeconds=5,failureThreshold=60 \
  --add-volume name=models,type=cloud-storage,bucket=$BUCKET,readonly=true \
  --add-volume-mount volume=models,mount-path=/models \
  --set-env-vars COGNITO_REGION=ap-southeast-2,COGNITO_USER_POOL_ID=<UserPoolId>,COGNITO_WEB_CLIENT_ID=<UserPoolClientId>,COGNITO_MACHINE_CLIENT_ID=<MachineClientId>,MEDIA_BUCKET_HOST=<MediaBucketName>.s3.ap-southeast-2.amazonaws.com,MODEL_DIR=/models/speciesnet/4.0.3a,CLIP_DIR=/models/clip/clip-vit-base-patch32
```

The template's `DetectorUrl` default is empty, so until AWS is told where the detector is, the tagger skips every
file and leaves it `PENDING`. Once the detector is deployed, and whenever it moves to a new URL, pass its URL together
with the web origin (a parameter left out falls back to its default; from AWS CloudShell, in `infra/aws`):

```bash
sam deploy --parameter-overrides AllowedOrigin=https://<your site> DetectorUrl=https://<detector service URL>
```

`upload_model.sh` only downloads and copies files (no PyTorch needed on your machine) and writes a
`.upload-complete` marker after each model, so `setup.sh` re-uploads only what is missing. SpeciesNet
looks for the MegaDetector weights under the download URL turned into a file name
(`https___github.com_..._md_v5a.0.1.pt`) and tries to download them if they are absent, which the
read-only volume cannot allow; the script stores them under exactly that name. `GET /health` on the
detector checks that every model file is there and answers **503 with the missing paths** if not,
so an incomplete model bucket shows up right after deployment rather than at the first image.

`/detect` accepts only the Cognito machine token and only downloads from the media bucket;
`/detect-upload` accepts a user's ID token (forwarded by the search service) and keeps the files
in memory only. Cats and dogs also get a colour, a breed and an embedding (see Lost-pet search). Each image takes
about 7 s on the 2 CPU cores Cloud Run gives it (measured), so the tagger sends 4 images per
request (`DETECTOR_BATCH_SIZE`) and the request timeout is 900 s; a 60-frame video takes about
7 minutes.

**Cold starts.** Read straight from the Cloud Storage mount, the models took about 7 minutes to
load (many small reads, each a round trip). So each container, as it starts, copies the model
folders to local in-memory disk in one sequential pass, loads them (about 30 s locally on 2 cores)
and deletes the copy. `GET /ready` answers 200 only after that, and the Cloud Run startup probe
waits for it (up to 600 s, Cloud Run's maximum) with startup CPU boost, so a request never reaches
an instance that is still loading: after a redeployment the old revision keeps serving until the
new one is ready, and a second instance only takes traffic once warm. An instance takes up to 4
requests and works through them in turn. What remains is the very first request when no instance
is running at all; `MIN_INSTANCES=1 services/gcp/setup.sh --detector` (or
`gcloud run services update ecoguard-detector --region australia-southeast1 --min-instances 1`)
keeps one instance warm for testing and the demo; set it back to `0` afterwards, as an idle
instance is billed. `STAGE_MODELS=false` loads from the mount directly.

## Try every feature from the command line

After signing in with the CLI (see the authentication demo below; `configure` needs `--search-url`):

```bash
python3 tools/auth_cli.py upload fox.jpg            # presigned upload; run it twice -> 409 duplicate
python3 tools/auth_cli.py upload clip.mp4           # thumbnail, one frame every 10 s, then tagging
python3 tools/auth_cli.py tags '{"fox": 2}'         # at least two foxes (AND across species)
python3 tools/auth_cli.py tags '["cat"]'            # species only
python3 tools/auth_cli.py thumbnail <thumbnailUrl>  # the full-size file for a thumbnail
python3 tools/auth_cli.py search-file query.jpg     # search by a file that is not stored
python3 tools/auth_cli.py lost-pet --species cat --colour ginger
python3 tools/auth_cli.py lost-pet-photo my-cat.jpg # lost-pet search by photo
python3 tools/auth_cli.py chat "show me all photos of foxes spotted yesterday"
python3 tools/auth_cli.py edit-tags --urls <url1> <url2> --tags "fox,2" rabbit --operation 1   # 1 adds, 0 removes
python3 tools/auth_cli.py delete <url1> <url2>      # files, thumbnails, frames and records
python3 tools/auth_cli.py subscribe fox "cane toad" # e-mail alerts for these species
```

## Deploy the web UI (Vercel)

The web UI (`web/`, React + Vite) is a static site, so it is hosted on Vercel, outside both clouds:
it uses no cloud service of its own. All data and processing stay in
AWS and Google Cloud.

1. In Vercel: **Add New → Project**, import this repository (the owner's GitHub account must grant
   Vercel access to it), set **Root Directory** to `web`. Vercel detects Vite (`npm run build`, output `dist`).
2. Add the environment variables (public browser settings, not secrets; the same as `web/.env`):
   `VITE_AWS_REGION`, `VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_WEB_CLIENT_ID`, `VITE_AWS_API_URL`,
   `VITE_GCP_API_URL` (the search service).
3. Deploy, then set the **production** URL (`https://<project>.vercel.app`) as the allowed origin in both
   clouds (next section). Preview deployments get a different URL each time, which CORS refuses: test
   on the production URL.

`web/vercel.json` sends every path to `index.html`, so reloading a page such as `/search` works.

## Allowed web origin (CORS)

Browsers may call the APIs only from **one exact origin**, set in both clouds. There is no `*` default:
without a matching origin the browser gets no CORS header and blocks the response.

| Cloud | Setting | Value |
|---|---|---|
| AWS | `AllowedOrigin` stack parameter (API Gateway, Lambda responses, S3 uploads) | `http://localhost:5173` (local development) by default; your hosted web UI's URL once it is deployed |
| Google Cloud | `ALLOWED_ORIGIN` environment variable on the search service | the same value |

An origin is scheme + host (+ port), with no path or trailing slash, e.g. `https://ecoguard.vercel.app`.
Only one origin is allowed at a time: while it is the Vercel URL, a local dev server cannot call
the APIs. `sam deploy` does not keep a parameter's previous value: a parameter left out of
`--parameter-overrides` takes the value saved in `infra/aws/samconfig.toml`, or else the template
default. The template defaults are the safe ones, not the deployed ones: `AllowedOrigin` is
`http://localhost:5173` and `DetectorUrl` is empty. A deploy that leaves `AllowedOrigin` out locks the APIs to the
local dev server, so the hosted web UI is blocked by CORS, and one that leaves `DetectorUrl` out makes the tagger
skip every file (they stay `PENDING`). Pass both on every deploy, or keep them in `samconfig.toml`.
To change the origin, update both clouds:

```bash
sam deploy --parameter-overrides AllowedOrigin=https://<origin> DetectorUrl=<detector URL>
gcloud run services update ecoguard-search --region australia-southeast1 \
  --update-env-vars ALLOWED_ORIGIN=https://<origin>
```

### Two traps when the origin changes

**`samconfig.toml` overrides the template defaults.** `sam deploy --guided` saves the answers it was
given in `infra/aws/samconfig.toml`, which is not in Git, so every CloudShell that has deployed keeps its
own copy. Values written there win over the template defaults: an old copy that still holds a previous
origin, or an empty `DetectorUrl`, points CORS at the wrong site or turns tagging off (files stay `PENDING`)
on every later `sam deploy`. Check each copy before deploying:

```bash
find ~ -name samconfig.toml -path "*infra/aws*" -exec grep -H parameter_overrides {} \;
```

**API Gateway keeps serving the old origin until it is redeployed.** Changing only `AllowedOrigin`
(for example with `aws cloudformation update-stack --use-previous-template`) updates the Lambda
responses and the S3 bucket at once, but the API's preflight (`OPTIONS`) and gateway error responses
come from the deployed stage. SAM creates a new deployment only when the API definition changes, and the
origin there is a `${AllowedOrigin}` placeholder, so the `dev` stage still answers with the old origin
and browsers block every request ("Failed to fetch" / "Load failed"). Publish the stage again:

```bash
API_ID=$(aws cloudformation describe-stack-resource --stack-name ecoguard-dev --region ap-southeast-2 \
  --logical-resource-id Api --query StackResourceDetail.PhysicalResourceId --output text)
aws apigateway create-deployment --rest-api-id "$API_ID" --stage-name dev --region ap-southeast-2 \
  --description "apply allowed origin" --no-cli-pager
```

Then confirm the preflight names the new origin:

```bash
curl -s -i -X OPTIONS <ApiUrl>/signup -H "Origin: https://<origin>" \
  -H "Access-Control-Request-Method: POST" | grep -i access-control-allow-origin
```

CORS only controls which web pages a browser lets read the responses; it is not authentication.
Every request still needs a valid Cognito token, and the command-line client is not affected.

## Authentication walkthrough

Run in AWS CloudShell after both deployments:

```bash
pip install --user -r tools/requirements.txt
python3 tools/auth_cli.py configure --stack ecoguard-dev --search-url <Cloud Run URL>
python3 tools/auth_cli.py signup --email you@example.com --first Ada --last Lee
python3 tools/auth_cli.py signin --email you@example.com   # temporary password, then choose your own
python3 tools/auth_cli.py verify-email                       # code from your inbox
python3 tools/auth_cli.py me                                 # protected AWS route
python3 tools/auth_cli.py gcp-whoami                         # same token, verified by Google Cloud
python3 tools/auth_cli.py signout
```

| Area | What it shows |
|---|---|
| Sign-up and sign-in | Sign-up records email, first and last name; Cognito emails a temporary password; first sign-in sets the user's own password; email verification by code; `forgot-password`; sign-out revokes the refresh token |
| Protected API | Every API route except `/signup` needs a Cognito ID token: `curl <ApiUrl>/me` without one returns 401 |
| Cross-cloud tokens | Google Cloud allows 10 s of clock difference between clouds (a fresh token was refused as "not yet valid"), retries once if Cognito's key server is unreachable and then answers 503 rather than 401, and logs why a token was refused (the error's class only). One least-privilege role per function (`/me` has no AWS permissions); Google Cloud verifies Cognito tokens itself and rejects a token of the wrong type (user vs machine); Lambda calls Google Cloud with a client-credentials token whose secret is read at runtime, never stored; invalid tokens get a generic error with no validation details; CORS allows one configured origin in both clouds |

## Cloud accounts

Account and project identifiers are left out of this public copy: replace the placeholders below with your own. **No keys, passwords or tokens are stored in this repository.**

### AWS

| Item | Value |
|---|---|
| Project | Aussie EcoGuard |
| Account ID | `<your AWS account ID>` |
| Region | `ap-southeast-2` (Asia Pacific, Sydney) |
| Used for | Cognito, API Gateway, Lambda, S3, DynamoDB, EventBridge, SNS, Lex V2, SQS, CloudWatch |

### Google Cloud

| Item | Value |
|---|---|
| Project name | Aussie EcoGuard |
| Project ID | `<your GCP project ID>` (set as `GCP_PROJECT`) |
| Project number | `<your GCP project number>` |
| Region | `australia-southeast1` (Sydney) |
| Used for | Cloud Run (detector, search), Cloud Build, Artifact Registry, Cloud Storage (model files) |

## Cost

Nothing here needs an always-on server, so an idle deployment costs very little, but it is not free. Check the current
price pages before you deploy, and set a budget alert in both clouds first.

| Part | How it is charged | Idle |
|---|---|---|
| Lambda, API Gateway, EventBridge, SNS, Lex, Cognito | Per request or per monthly active user, with free tiers | Near zero |
| DynamoDB | On demand: per request, plus storage and point-in-time-recovery backups | Storage only |
| CloudWatch Logs and alarms | Three alarms, plus log ingestion and storage; Lambda logs expire after `LogRetentionDays` (default 30) | Near zero |
| S3 | Storage and requests | The uploaded files and thumbnails |
| Cloud Run (detector and search) | While an instance is handling requests or kept warm; scales to zero | **Zero at `--min-instances 0`** |
| Cloud Storage, Artifact Registry | Storage | The 1.1 GB model bucket and the container images (the detector's is several GB) |
| Cloud Build | Per build minute | Zero |

Things that raise the bill:

- **`--min-instances 1` on the detector** keeps one 4 GB, 2-CPU instance running all the time. Use it only for a demo, and
  set it back to `0` afterwards.
- **Inference is CPU-only**, about 7 s per image, so a large batch of uploads keeps the detector busy and billed for
  that long. A 60-frame video takes about seven minutes.
- **Lex** is charged per request, so a load test against the chatbot costs more than a load test against the REST API.

## Failures and alarms

Thumbnails, video frames, tagging and e-mail alerts run asynchronously, so no caller sees their errors. After their
retries (two for the functions, three for the stream), a failed event goes to the stack's `FailedEventsQueue` (kept 14
days) instead of being dropped. Three CloudWatch alarms publish to `OpsAlarmTopic`: a message in that queue, any tagger
error (files would stay `PENDING`), and five or more API 5xx responses in five minutes. Deploy with
`--parameter-overrides AlarmEmail=you@example.com` and confirm the subscription e-mail to receive them. To see what failed:

```bash
QUEUE=$(aws cloudformation describe-stacks --stack-name ecoguard-dev \
  --query "Stacks[0].Outputs[?OutputKey=='FailedEventsQueueUrl'].OutputValue" --output text)
aws sqs receive-message --queue-url "$QUEUE" --max-number-of-messages 10
```

The message holds the original event and the error, so the upload can be retried by sending the event again or by
uploading the file again.

## Back up and restore

The files table has DynamoDB point-in-time recovery on (35 days). Restoring creates a new table, so the live one is
never overwritten; point the functions at it (or copy items back) once you have checked it:

```bash
aws dynamodb restore-table-to-point-in-time --source-table-name <FilesTableName> \
  --target-table-name ecoguard-files-restored --use-latest-restorable-time
```

The uploaded files are not versioned: deleting a file deletes the S3 object. Lambda logs expire after
`LogRetentionDays` (default 30; 7, 14, 30, 60 or 90).

## Clean up

Deleting the stacks removes everything the project created. Order matters because S3 will not delete a bucket that still
holds files.

**AWS** (CloudShell, in the region you deployed to):

```bash
BUCKET=$(aws cloudformation describe-stacks --stack-name ecoguard-dev \
  --query "Stacks[0].Outputs[?OutputKey=='MediaBucketName'].OutputValue" --output text)
aws s3 rm "s3://$BUCKET" --recursive          # empty the media bucket first
sam delete --stack-name ecoguard-dev          # Cognito, API, functions, table, topic, Lex bot, bucket
```

**Google Cloud**:

```bash
gcloud run services delete ecoguard-detector --region australia-southeast1
gcloud run services delete ecoguard-search --region australia-southeast1
gcloud storage rm -r "gs://$GCP_PROJECT-models"                         # the model bucket
gcloud artifacts repositories list --location australia-southeast1     # then delete the one Cloud Build created
```

Source deploys store their images in a repository Cloud Build creates (normally named `cloud-run-source-deploy`):
`gcloud artifacts repositories delete cloud-run-source-deploy --location australia-southeast1`.

**Web UI**: delete the Vercel project, and any DNS record you pointed at it.

Afterwards, confirm in each cloud's billing page that nothing is still running, and remove any budget alerts you no longer need.
