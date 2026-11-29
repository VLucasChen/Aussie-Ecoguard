# Web UI

React + TypeScript (Vite) single-page app, signed in with AWS Amplify (Cognito). It calls the AWS REST API
with the raw Cognito ID token and the Google Cloud search service with `Bearer <token>`.

## Run locally

```bash
cp .env.example .env      # fill in the values from the AWS stack outputs and the search service URL
npm ci
npm run dev               # http://localhost:5173 (use localhost, not 127.0.0.1)
```

`VITE_*` values are public browser configuration; never put secrets in `.env`.
The APIs accept one web origin at a time (CORS), so for local development deploy AWS with
`AllowedOrigin=http://localhost:5173` and set the search service's `ALLOWED_ORIGIN` to the same value
(see "Allowed web origin" in [docs/deployment.md](../docs/deployment.md)).

## Pages and the APIs they use

| Page | API calls | Notes |
| --- | --- | --- |
| Profile & security | AWS `GET /me`, GCP `GET /whoami` | Shows the same token accepted by both clouds |
| Upload | AWS `POST /uploads`, S3 signed `PUT`, `GET /uploads/{sha256}` | The browser hashes the file (SHA-256), checks an image decodes, uploads straight to S3, then waits for the server's verdict |
| Search | AWS `POST /query/tags`, `GET /query/thumbnail`, GCP `POST /search/by-file` | Tag and count queries (AND), thumbnail to original, search by an uploaded file (not stored) |
| Manage my uploads | AWS `POST /tags`, `POST /files/delete` | Owner-only bulk tag edits and deletes; the server enforces ownership |
| Lost pet | AWS `POST /query/lost-pet`, GCP `POST /search/lost-pet` | By description or by photo |
| Chatbot | AWS `POST /chat` | Amazon Lex replies with matching files |
| Alerts | AWS `GET`/`POST /subscriptions` | SNS sends a confirmation e-mail first |

"Open original" asks `GET /query/link` for a fresh 60-second link when clicked, so links copied out of the
page expire almost at once. Route guards in the UI are for convenience only; every API checks the token itself.
