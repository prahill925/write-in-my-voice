# Server

Python standard library plus the `anthropic` SDK. One process, SQLite on a mounted volume.

## Test locally (Claude stubbed, no cost)

```bash
pip install -r requirements.txt
python test_app.py
```

## Deploy to Fly.io

1. Set `app` and `OWNER_NAME` in `fly.toml`.
2. Create the volume and secrets (type secrets in your own terminal):
   ```bash
   fly volumes create voice_data --size 1 --region <region>
   fly secrets set ANTHROPIC_API_KEY=... ADMIN_TOKEN=... GOOGLE_CLIENT_ID=...
   fly deploy --ha=false
   ```
   Keep one machine, always on: jobs live in memory while the panel polls them.
3. Google sign-in: create an OAuth client (Web application) in Google Cloud with the redirect
   `https://<extension-id>.chromiumapp.org/`, enable the Gmail API, and add each tester as a test user.
   Put the client ID in `extension/oauth.json` (copy `oauth.example.json`).
4. Point the extension at the server: `SERVER` in `extension/mailparse.js`.
5. Invite people: `python admin.py --server https://<app>.fly.dev invite friend@example.com --cap 5`.
6. Build the zip to share: `sh build_extension.sh`.

Gmail's read permission is a Google "restricted" scope: testing mode allows up to 100 named test users.
Beyond that, Google requires app verification and a third-party security assessment.

## Files

| File | Role |
|---|---|
| `app.py` | HTTP API: write / rewrite / refine / edit jobs, sign-up, setup pipeline, résumé update, admin |
| `prompts.py` | Writer, checker, labeler and setup prompts (general: `{name}`, "they") |
| `stats.py` | Measures writing habits from sent emails; picks examples per audience |
| `store.py` | SQLite: users (hashed tokens), invites, emails, edits, usage, jobs |
| `lookup.py` | BM25 search over a person's sent emails for background and voice examples |
| `private_words.py` | Private-topic filter |
| `admin.py` | CLI for invites, caps, tokens and deletion |
