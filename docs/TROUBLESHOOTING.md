# Troubleshooting

Problems that came up while building and running the system, with the cause and the fix. Each one is also a design
note: the fix is in the code or the template, and [DECISIONS.md](DECISIONS.md) has the reasoning.

## In the browser

| What you see | Cause | What to do |
|---|---|---|
| "Failed to fetch" or "Load failed" on every request | The API only answers the web origin it was deployed with (CORS), and the page is served from another one | Set `AllowedOrigin` on the stack and `ALLOWED_ORIGIN` on the search service to the page's exact origin. Two traps (a stale `samconfig.toml`, and a stage that must be redeployed) are in the [runbook](RUNBOOK.md#two-traps-when-the-origin-changes) |
| "Can't reach the server" when searching with a big file | Cloud Run answers a request over 32 MiB itself, with no CORS headers, so the browser reports a network failure | The service and the UI limit queries to 30 MB; use a smaller file or a shorter clip |
| Signed out, or a 401, after a while | The ID token lasts 15 minutes and the refresh token 7 days; the UI refreshes tokens, but a session past 7 days or signed out elsewhere cannot | Sign in again. The command-line client does not refresh: sign in again after 15 minutes |
| "Open original" does nothing | The tab opens, asks for a fresh 60-second link and needs a signed-in session; a blocked pop-up or an expired session stops it | Allow pop-ups for the site, and sign in again |
| Alerts page shows an error after unsubscribing | SNS lists an unsubscribed address with the literal ARN `Deleted` | Fixed in `services/aws/subscriptions`: such an address is treated as not subscribed |

## Uploads and tagging

| What you see | Cause | What to do |
|---|---|---|
| `415 Unsupported file type` | The type is not JPEG, PNG, WebP, BMP, MP4, MOV or AVI | Convert the file |
| `422 This file was rejected` | The file is not a readable image or video (corrupted, or another format under an image name). It was marked `INVALID` and removed | Export it again from the original |
| `409 This file has already been uploaded` | The SHA-256 matches an existing file, whatever its name | Use the existing file (the response links to it if it is public or yours), or delete it first (only its uploader can). If it is another user's private file you get no link and cannot delete it |
| A file stays `PENDING` | The detector was down or not configured (`DetectorUrl` empty makes the tagger skip every file), or tagging failed | Check the `FailedEventsQueue` and the alarms ([runbook](RUNBOOK.md#failures-and-alarms)) for the error. Fix the cause, then upload the same file again after 10 minutes: its uploader may retry an untagged file and that re-runs the thumbnail and tagger |
| The first request after a quiet period is slow | The detector scaled to zero; a new instance copies and loads 1.1 GB of models (about a minute) | Wait, or keep one instance warm with `--min-instances 1` while testing. `GET <detector>/ready` returns 200 once it is loaded |
| The tagger logs a `400` from the detector | The presigned link's host did not match the detector's allow-list (`<bucket>.s3.<region>.amazonaws.com`) | The tagger signs for the regional endpoint; check `MEDIA_BUCKET_HOST` on the detector and the region |
| Species missing from a photo | The detector found no animal (small, partly hidden or dark), or the animal is not Australian (the geofence) | See the limits in [EVALUATION.md](EVALUATION.md) |

## Authentication between the clouds

| What you see | Cause | What to do |
|---|---|---|
| A fresh token is refused as "not yet valid" | The two clouds' clocks differ by a second or two | Already allowed: the verifier gives 10 s of leeway. If it still happens, check the machine's own clock |
| `503` from a Cloud Run service on the first call | Cognito's public keys could not be fetched; the verifier retried once | Retry. It is a temporary problem on our side, not a bad token, which is why it is not a 401 |
| `403 Missing scope` from the detector | The token is not from the machine client, or lacks `ecoguard-ml/detect` | Check the tagger's `M2M_CLIENT_ID` and `M2M_SCOPE` |

## The chatbot

| What you see | Cause | What to do |
|---|---|---|
| "Photos from 31 Oct to 3 Nov" is not understood | `AMAZON.Date` holds one day, week, month or year, not a range | Ranges and relative times ("last 7 days", "past 24 hours") are parsed from the text in `services/aws/chatbot/fulfil.py` |
| The bot answers with its help text | The utterance did not match an intent | Use the forms in the help text, for example "show me all photos of foxes spotted yesterday" |
| Changes to the bot do not show up | The bot is built when the stack is deployed | Run `sam deploy`; the test alias `TSTALIASID` always serves the latest build |

## Deploying

- **`sam deploy` switched the origin back to `localhost`, or turned tagging off.** `samconfig.toml` overrides the
  template defaults, and each copy of it is separate. Check every copy before deploying (the command is in the runbook).
- **A bucket will not delete.** S3 will not remove a bucket that still holds files; empty it first (see [Clean up](RUNBOOK.md#clean-up)).
- **The detector deploy fails at start-up.** `GET /health` lists the model files it cannot find, so a half-uploaded
  model bucket shows up straight after the deploy instead of at the first image.
