# Pretty Little Things dashboard

Published page. `index.html` is a static GitHub Pages site. It reads `live.json` for followers, campaign videos, and metrics. The API token is never put in client-side JavaScript.

## Refreshing live.json

`.github/workflows/refresh-live.yml` runs `scripts/sync_live.py` every 30 minutes, and when someone starts it manually (`workflow_dispatch`). The job commits and pushes `live.json` only when the file changed.

Set this repository secret under Settings → Secrets and variables → Actions:

- `REFLUENCER_API_TOKEN` — the raw Iamsoft ID token for Out of Colours. Store the token only. The sync adds the `Bearer` prefix when it calls the API.

The sync POSTs to `https://app.iamsoft.ai/api/v1/operations/<operation>` with `Authorization: Bearer <token>`, `Content-Type: application/json`, and `x-iamsoft-brand: 72b03da0-6ba1-4f3d-be1b-9b31470170f0` (Out of Colours).

Every account `refluencer.list_accounts` returns is written, including `@ooc.ceo`, `@myoutofcoloursceo`, `@alex.mei1212`, and `@alex.mei.iamsoft` when they are on the brand. Postiz platform ids such as `tiktok-business` and `instagram-standalone` are stored as TikTok and Instagram. A second connection of the same handle on the same platform is kept once. Follower counts come from `list_accounts` when that field is set. Postiz often leaves it empty, and then the count comes from that account's own `refluencer.read_dashboard` over 90 days. One account whose history call fails stays in the file; the other accounts still refresh. Campaign posts come from `refluencer.list_posts` and `refluencer.read_calendar`. The written `live.json` keeps the fields the page already reads.

The default branch needs to allow GitHub Actions to push so the committed `live.json` updates the published page.
