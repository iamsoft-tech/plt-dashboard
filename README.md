# Pretty Little Things dashboard

Published page. `index.html` is a static GitHub Pages site. It reads `live.json` for followers, campaign videos, and metrics. The Refluencer API token is never put in client-side JavaScript.

## Refreshing live.json

`.github/workflows/refresh-live.yml` runs `scripts/sync_live.py` every 30 minutes, and when someone starts it manually (`workflow_dispatch`). The job commits and pushes `live.json` only when the file changed.

Add these repository secrets under Settings → Secrets and variables → Actions:

- `REFLUENCER_API_TOKEN` — Refluencer team API token for the primary workspace.
- `REFLUENCER_OOC_API_TOKEN` — optional. Set it when OOC and Alex Mei live in different Refluencer workspaces. The sync fetches that workspace too and merges accounts, follower series, totals, and campaign videos. Leave it unset (or empty) when one token already reaches every account; the job still succeeds.

Create each value in Refluencer as a team API token. The workflow sends it only as `Authorization: Bearer` to `https://refluencer.iamsoft.ai`. It is not a Zernio key.

Follower history comes from each workspace's `/api/metrics` series. That series is the sum of the workspace's TikTok accounts; Instagram is not included. When the workspace has one TikTok account, the series is stored on that account, which is why the two tokens above can cover `@ooc.ceo` and `@alex.mei1212` in separate workspaces. An account with no series of its own is listed with 0 followers so the page can still total the accounts it does know.

The default branch needs to allow GitHub Actions to push so the committed `live.json` updates the published page.
