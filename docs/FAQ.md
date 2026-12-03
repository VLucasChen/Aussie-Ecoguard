# FAQ

Questions people usually ask about the design, with honest answers. The reasoning behind the main choices is in [DECISIONS.md](DECISIONS.md).

## The architecture in six points

1. **What it is.** Pests and pets spotted on camera: users upload photos and videos, the system tags the
   species, and people search, manage tags, ask a chatbot and get e-mail alerts.
2. **Why two clouds, and who does what.**
   - AWS: identity (Cognito), REST API, storage (S3), database (DynamoDB), events (EventBridge,
     Streams), e-mail alerts (SNS) and the chatbot (Lex). All of it is event-driven Lambda.
   - Google Cloud: the machine learning on Cloud Run. It needs more memory and disk than a Lambda
     comfortably gives (PyTorch and about 1.1 GB of models; Lambda zips are limited to 250 MB), and it can
     scale to zero.
3. **How the clouds trust each other, with no long-lived shared secret.** Cognito signs its tokens; Google Cloud
   checks them with Cognito's public keys (JWKS). Users send their own token. The tagger Lambda
   uses a machine-to-machine token (client credentials, its own scope) whose secret it reads at runtime.
4. **One upload, end to end.** Browser hashes the file (SHA-256) → presigned URL, S3 checks the hash →
   EventBridge → thumbnail (OpenCV) and, for video, one frame per 10 s → tagger → detector → tags,
   counts, URLs in DynamoDB → Streams → SNS → e-mail only to subscribers of that species.
5. **The web UI** is a static React site on Vercel, outside both clouds: it uses no cloud service, so it is not part of the multi-cloud design.
6. **Trade-offs.** Scale-to-zero saves money and costs a cold start (see below); public/private files;
   models live in a bucket, not in the image, so changing a model is a configuration change.

## Questions and answers

**How do you change the model without changing code?** The models are in a Cloud Storage bucket,
mounted into the container; the detector reads `MODEL_DIR` and `CLIP_DIR` and the species mapping from
`model_config.json`. A new model version is uploaded to the bucket and the variable changed. The
tagger Lambda only knows the detector's URL. (A different model family with a different output format
would need the parser changed.)

**Which models?** MegaDetector v5a finds the animals; Google's SpeciesNet, with an Australian geofence, names the species of each box; CLIP
re-checks the cases SpeciesNet is weak at: cane toads (it rarely recognises them), and cats and dogs in
ordinary photos (it is trained on camera traps), then describes pets for the lost-pet search.

**How accurate is it?** On 420 openly licensed photos taken in Australia, the pipeline names the right species for 60%
to 78% of photos of each target species, and its tags are right 95% to 100% of the time. Most misses are photos where the
detector found no animal. The CLIP second opinion lifts cane toad recall from 0% to 74% and added 3 wrong tags in 300 target photos. None of
120 native-animal photos got a target tag. These are ordinary photos, not camera-trap frames, and 50 per species is a small
sample, so the intervals are wide. Details and method: [EVALUATION.md](EVALUATION.md).

**What is the cold start?** Cloud Run can scale the detector to zero. A new instance copies the models
to local disk and loads them, which took about 52 s on Cloud Run (20 s to copy, 32 s to load);
reading straight from the bucket took about 7 minutes. The startup probe holds traffic back until the
models are loaded, and one instance can be kept warm before a demo. For production we would keep
a minimum instance, or accept the first-request delay to save money.

**Why is the web UI on Vercel?** It is a static site: hosting it needs no cloud service, Vercel deploys on every push and gives HTTPS. All data and processing are in AWS and Google Cloud.

**Why a copy at start instead of the model in the image?** It keeps the image small and the model
swappable without rebuilding; the cost is the 20 s copy at start.

**How do you prevent duplicate uploads?** The browser sends the SHA-256; the presigned URL is signed with
the checksum so S3 rejects content that does not match; the file's key is its hash, so a second upload
finds the existing record (HTTP 409). A file that never got tagged can be uploaded again by its owner.

**Why only cats and dogs for lost pets?** Lost pets are domestic pets, and a search by breed and
colour needs a description of the animal. The detector computes colour, breed and an appearance vector only
for cats and dogs (`pets.species` in `model_config.json`). Every other species is still found in Search (by
tag, by uploaded file), by species and in the chatbot, only without colour or breed ranking. Another pet,
say a rabbit, is a configuration change (the species plus colour and breed prompts), a detector redeploy
and re-uploading older files, because the description is computed when a file is uploaded.

**Who can see my files?** Public files: every signed-in user. Private: the uploader only, never in lost-pet
search, never in e-mail. Signed links are created only after that check; gallery links last ten minutes and "open original" asks for a fresh 60-second link.

**How is it secured?** Every route except sign-up needs a Cognito token; one least-privilege role per function
(no wildcard resources in the policies written for them); failed background work is kept in a queue and raises an alarm; the S3 bucket is private; CORS allows one configured origin; the detector only
downloads from our own bucket; the machine client secret is never stored; short-lived tokens.

**What is the video rule?** One frame per 10 s; a species' count is the largest count seen in
any single frame, so one fox walking through three frames is one fox. An animal visible only between
sampled frames is missed; that is a property of the sampling.

**What would you do next?** Stricter evaluation on camera-trap images, a model for pet breeds,
parallel batches in the tagger for long videos, and running the live smoke test
([INTEGRATION_TESTS.md](INTEGRATION_TESTS.md)) against every deployment.

## Known limits

- Accuracy is measured on ordinary photos, not camera-trap footage, and counts are not checked at box level.
- Cold starts are shortened, not eliminated; a warm instance (`--min-instances 1`) avoids them at a cost.
- No training or fine-tuning: the models are used as published.
