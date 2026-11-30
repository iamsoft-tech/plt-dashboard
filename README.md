# Pretty Little Things dashboard

Published page. `index.html` is a static GitHub Pages site. It reads `live.json` for followers, campaign videos, and metrics. The API token is never put in client-side JavaScript.

## Refreshing live.json

`.github/workflows/refresh-live.yml` runs `scripts/sync_live.py` every 30 minutes, and when someone starts it manually (`workflow_dispatch`). The job commits and pushes `live.json` only when the file changed.

Set this repository secret under Settings → Secrets and variables → Actions:

- `REFLUENCER_API_TOKEN` — the raw Iamsoft ID token for Out of Colours. Store the token only. The sync adds the `Bearer` prefix when it calls the API.

The sync POSTs to `https://app.iamsoft.ai/api/v1/operations/<operation>` with `Authorization: Bearer <token>`, `Content-Type: application/json`, and `x-iamsoft-brand: 72b03da0-6ba1-4f3d-be1b-9b31470170f0` (Out of Colours).

Follower counts for each handle, including `@ooc.ceo`, come from `refluencer.list_accounts`. Daily follower history for a handle comes from `refluencer.read_dashboard` for that account over 90 days. Campaign posts come from `refluencer.list_posts` and `refluencer.read_calendar`. The written `live.json` keeps the fields the page already reads.

The default branch needs to allow GitHub Actions to push so the committed `live.json` updates the published page.
