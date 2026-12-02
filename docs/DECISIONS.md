# Engineering decisions

Each entry says what was chosen, why, and what it costs. Numbers are measurements from the deployed services; where
something was a judgement call rather than a measurement, it says so.

## Make cold starts short and invisible

**Copy the models to memory before loading them.** Loading SpeciesNet and CLIP straight from the Cloud Storage mount
took about 7 minutes: loading does many small reads and each one is a network round trip. Copying both folders to the
in-memory disk in one sequential pass (about 20 s) and loading from there (about 30 s) brings a cold start to about a
minute. The copy is deleted after loading. Cost: roughly 1.1 GB of extra memory while it runs.

**Load in the background and let a startup probe hold traffic.** A gunicorn hook starts the load as soon as the worker
exists. `/ready` answers 503 until the models are in memory and 200 after, and the Cloud Run startup probe polls it, so
a request is never sent to an instance that is still loading. After a redeploy the old revision keeps serving until the
new one is ready. Cost: the very first request after scale-to-zero still waits about a minute; `--min-instances 1`
removes that at a price.

**Keep the models out of the image.** The image stays small and a new model version is a configuration change
(`MODEL_DIR`, `model_config.json`), not a rebuild.

## Keep inference honest about its limits

**One worker, one inference at a time, batches of four.** Inference takes about 7 s per image on the two CPU cores a
Cloud Run instance has. A second worker would load a second copy of the models into memory, and threads running
inference at once only fight over the cores, so a lock runs one at a time and the other requests queue. The tagger sends
four images per request so one request stays well inside the 900 s limit; a 60-frame video takes about seven minutes.

**Use a second model only where the first is known to fail.** SpeciesNet is trained on camera-trap images. It rarely
recognises cane toads, and in ordinary photos it mixed up a pet dog and a cat (a home video had a dog labelled cat in 2
of 6 frames). CLIP is asked only about those cases, may only answer from a short allowed list for that box, and its
answer counts only above a threshold: 0.6 in general and 0.8 to overturn a cat or dog SpeciesNet named. Letting CLIP
choose freely was tried and rejected: it called emu chicks "cat".

**Report what the geofence does.** An Australian geofence stops the classifier naming species that do not live here. When
it rejects the first guess it falls back to a broader group; for two of those groups only one member lives in Australia,
so `rabbit and hare family` is mapped to `rabbit` and `canis species` to `dog`. Animals from elsewhere get no tag.

## Correctness under concurrency

**Name stored files by their content.** The S3 key is the SHA-256, and the hash is signed into the upload URL, so S3
refuses content that does not match it. Deduplication then falls out of the key, and a client cannot claim one hash and
upload other bytes.

**Make the duplicate check atomic.** `PutItem` with a condition ("no record, or my own stale `PENDING` record") checks
and writes in one step. Check-then-write would let two simultaneous uploads both believe the file is new. A duplicate of
someone else's private file returns 409 without their links.

**Store tags twice and change both in a transaction.** The file record holds `{fox: 2}` for "what is in this file". One
index item per tag (`TAG#fox`, `0002#<sha256>`) answers "which files have at least two foxes" as a key-range query,
because the zero-padded count sorts as a number. Several tags are intersected. A transaction with a version check
(optimistic locking) keeps both in step: if another edit got there first the write fails, is re-read and retried up to
three times.

**Delete the database records first, then the objects.** Queries stop returning the file the moment the transaction
commits. The reverse order could leave a file that can be found but not opened.

**Stop events from looping.** Every output goes to a prefix (`thumbnails/`, `frames/`) that no rule matches, and the
functions also check the key against `^(images|videos)/<sha256>\.<ext>$`, so a misconfigured rule would still not loop.

## Security

**Default deny, least privilege.** Every route except sign-up needs a token, each Lambda has its own role, and every
permission written for it names its resources (no `*`; only the standard logging policy is broader), and a presigned URL can do no more than the role that signed it. The upload function can only
`PutObject`; the tag editor has no S3 access at all.

**Do not store the service secret.** The tagger reads the machine client's secret from Cognito at run time and keeps it
in memory, with a role limited to that one user pool.

**Keep access checks before signing.** A signed link is a bearer link: whoever holds it can open the object until it
expires. So gallery links last ten minutes, "open original" asks for a fresh 60-second link at click time after the
access check, and a missing file and a forbidden file return the same 404. This narrows the window without closing it;
binding media to the session (for example CloudFront signed cookies) would.

**Do not trust an input because the client checked it.** The upload API only sees the hash and metadata, and S3's
checksum proves the bytes match the hash, not that they form an image. The browser decodes an image before sending it,
and the server marks an unreadable file `INVALID` and removes it.

**Allow the detector to fetch from one place.** `/detect` accepts only HTTPS URLs on the project's own bucket host, so it
cannot be used to reach anything else (SSRF), and it caps each download at 25 MB.

## Operations

**Keep failed events, and say so.** Thumbnails, video frames, tagging and e-mail alerts run asynchronously, so no caller
sees their errors. After their retries a failed event goes to an SQS queue (kept 14 days) instead of being dropped, and
CloudWatch alarms fire on that queue, on any tagger error and on API 5xx responses. The files table has point-in-time
recovery (35 days) and Lambda logs expire after 30 days by default. These were added after the last deployment, so they
are checked offline (cfn-lint and a test that runs the SAM translation) but not yet deployed. Cost: a few cents a month.

## Problems found by running it

| Symptom | Cause | Fix |
|---|---|---|
| Detector returned 400 for every image | boto3 signed links for `<bucket>.s3.amazonaws.com`, which the detector's host check rejects | Sign for the regional endpoint with virtual-host addressing |
| A fresh token refused as "not yet valid" | Cognito's and Google Cloud's clocks differ by a second or two | 10 s of leeway, and the reason is logged (the error's class only, never the token) |
| Alerts page broke after unsubscribing | SNS lists an unsubscribed address with the literal ARN `Deleted` | Treat it as not subscribed and stop showing the old species |
| "Photos from 31 Oct to 3 Nov" failed in the chatbot | `AMAZON.Date` holds one day, week, month or year | Parse ranges and relative times from the user's text in the fulfilment Lambda |
| Large files looked like network errors | Cloud Run's own 413 carries no CORS headers, so the browser hides it | Limit uploads to 30 MB in the service so the 413 comes from our code |
| A corrupted image stayed `PENDING` forever | Nothing could tell a permanent failure from a slow one | Detect it in the thumbnail, frame and tagger functions, mark it `INVALID`, delete it, do not retry |

## What is not measured

Accuracy was measured on 420 ordinary photos ([EVALUATION.md](EVALUATION.md)), not on camera-trap footage, and counts are
not checked at box level. Lost-pet matching ranks by similarity of appearance and does not identify an animal, and it is
not evaluated. See the README for next steps.
