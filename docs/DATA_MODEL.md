# Data model (DynamoDB `FilesTable`)

One table, keyed by `PK` / `SK`, with one global secondary index (`GSI1`). Streams are on
(`NEW_AND_OLD_IMAGES`) so the notifier can compare tags before and after a change, and `expiresAt` is the TTL attribute. Point-in-time recovery is on, so the table can be restored to any second in the last 35 days.

## Items

| Item | PK | SK | Written by | Purpose |
|---|---|---|---|---|
| File | `FILE#<sha256>` | `META` | upload-init, thumbnail, video-frames, tagger, tag-edit | One record per unique file content |
| Tag index | `TAG#<species>` | `<count, 4 digits>#<sha256>` | tagger, tag-edit (with the file item, in one transaction) | Find files with at least *n* of a species |
| Subscription | `USER#<cognito sub>` | `SUBSCRIPTION` | subscriptions | The species a user gets e-mail alerts for (SNS holds the delivery filter) |

The SHA-256 of the content is the file ID, so a duplicate upload maps to the same key.

### File item

| Attribute | Example | Notes |
|---|---|---|
| `status` | `PENDING` → `READY`, or `INVALID` | `PENDING` until the tagger has processed the upload; `INVALID` when the file is not readable media (see `invalidReason`; the object is deleted and the record expires after a day) |
| `fileType` | `image` / `video` | |
| `contentType`, `fileName`, `size` | `image/jpeg`, `fox.jpg`, `1234` | |
| `s3Key` | `images/<sha256>.jpg` | Final location, chosen at upload time (never moved) |
| `fileUrl` | `https://<bucket>.s3.ap-southeast-2.amazonaws.com/images/<sha256>.jpg` | Canonical, unsigned |
| `thumbnailUrl` | `.../thumbnails/<sha256>.jpg` | Images and videos (for a video, the first extracted frame); the path is derived from the SHA-256 |
| `frameKeys`, `frameCount`, `frameIntervalSeconds` | `["frames/<sha256>/0000.jpg", ...]`, `6`, `10` | Videos only: one frame every 10 s, written by the video-frames function |
| `tags` | `{"fox": 2, "rabbit": 1}` | Species → count, mirrored by the tag index items |
| `tagVersion` | `3` | Incremented by every tag change; a stale write fails (optimistic locking) |
| `ownerSub`, `visibility` | Cognito `sub`, `public` / `private` | Chosen at upload (default `public`). Private files are visible to their owner only (tag queries, chatbot), are not searched by lost-pet search and are never e-mailed; a record without a visibility counts as private |
| `createdAt` | ISO 8601 | |
| `expiresAt` | Unix time | Set while the upload has not arrived; removed by the thumbnail / video-frames function when the object lands in S3 |
| `animals` | `[{"species": "fox", "score": 0.94, "bbox": [x, y, w, h]}]` | Images only: one entry per detected animal |
| `animals[].colour`, `colours` | `ginger`, `{"ginger": 0.78, "tabby": 0.11, "cream": 0.1}` | Cats and dogs only: CLIP's top colour and top three with probabilities |
| `animals[].breed`, `breeds` | `domestic shorthair`, `{...}` | Cats and dogs only: the same for breed |
| `animals[].embedding` | base64 | Cats and dogs only: CLIP image embedding of the box, 512 float16 values (1 KB) |
| `modelVersion`, `detectionErrors` | `4.0.3a`, `0` | Model that produced the tags; images or frames the detector could not read |
| `GSI1PK`, `GSI1SK` | `FILE`, `<createdAt>` | Set when `READY`; lists recent files (chatbot "yesterday", lost pets) |

## Query patterns

| Need | How |
|---|---|
| Duplicate check | Conditional `PutItem` on `FILE#<sha256>` |
| `{"fox": 2, "cane toad": 1}` (AND, minimum counts) | For each species, `Query PK = TAG#<species> AND SK >= "<count>#"`, then intersect the file IDs |
| Species only (`{"cat"}`) | Same query with a count of 1 |
| Thumbnail URL → full URL | Parse the SHA-256 from the thumbnail path, `GetItem` the file |
| Recent public sightings (lost pets) | `Query GSI1 PK = FILE AND GSI1SK >= <now - days>`, newest first, filter `visibility = public` (private files are not candidates), then compare `animals` |
| Sightings of a species on a day (chatbot) | Tag index query as above, then keep `createdAt` within the local day |
