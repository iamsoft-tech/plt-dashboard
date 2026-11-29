#!/usr/bin/env python3
"""Rebuild live.json from the Refluencer API.

Reads one or two team API tokens from the environment and writes the static
feed index.html already understands. Tokens are sent only as Authorization
headers. They are never printed, logged, or written into live.json.

  REFLUENCER_API_TOKEN       primary workspace (required unless the other is set)
  REFLUENCER_OOC_API_TOKEN   optional second workspace

Refluencer does not filter /api/metrics by date query parameters, so this
script fetches each endpoint with no query string and aggregates locally.
A workspace whose follower series is not labeled per account is the sum of
that workspace's TikTok accounts (Instagram is left out of that sum). When
the workspace has exactly one TikTok account, the sum is stored on that
account. Otherwise it stays in the combined total and is not copied onto
every account.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_BASE = "https://refluencer.iamsoft.ai"
API_PATHS = ("/api/bootstrap", "/api/metrics", "/api/videos")
TOKEN_ENVS = ("REFLUENCER_API_TOKEN", "REFLUENCER_OOC_API_TOKEN")
SHANGHAI = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]

# Matches the account string order already published in live.json:
# Instagram Alex, Instagram OOC, TikTok Alex, TikTok OOC.
HANDLE_ORDER = (
    "alex.mei.iamsoft",
    "myoutofcoloursceo",
    "alex.mei1212",
    "ooc.ceo",
)
PLATFORM_ORDER = ("instagram", "tiktok", "youtube", "facebook")
PERIODS = (7, 30, 90)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
MEDIA_RE = re.compile(r"/media/([0-9a-f-]{36})/", re.I)
HANDLE_RE = re.compile(r"@([A-Za-z0-9._]+)")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

GROWTH_LABEL = "New followers (net since yesterday)"


class SyncError(RuntimeError):
    """A sync failure whose message is safe to print (no token)."""


def configured_tokens(environ=None):
    """Return the non-empty tokens, primary first. Duplicates are skipped."""
    env = os.environ if environ is None else environ
    found = []
    for name in TOKEN_ENVS:
        value = (env.get(name) or "").strip()
        if value and value not in found:
            found.append(value)
    if not found:
        raise SyncError(
            "No Refluencer API token is configured. "
            "Set REFLUENCER_API_TOKEN or REFLUENCER_OOC_API_TOKEN."
        )
    return found


def fetch_json(url, token, *, urlopen=None, timeout=60):
    path = urllib.parse.urlparse(url).path or url
    opener = urlopen or urllib.request.urlopen
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "plt-dashboard-sync",
        },
        method="GET",
    )
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise SyncError(f"Refluencer GET {path} failed: HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None) or "request failed"
        raise SyncError(f"Refluencer GET {path} failed: {reason}") from None
    except TimeoutError:
        raise SyncError(f"Refluencer GET {path} failed: timed out") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SyncError(f"Refluencer GET {path} returned invalid JSON") from None
    if not isinstance(data, dict):
        raise SyncError(f"Refluencer GET {path} returned an unexpected payload")
    if set(data) == {"error"}:
        raise SyncError(f"Refluencer GET {path} failed: {data.get('error') or 'request rejected'}")
    return data


def fetch_workspace(token, *, base=API_BASE, urlopen=None, timeout=60):
    """GET bootstrap, metrics, and videos. No date query parameters."""
    root = base.rstrip("/")
    snapshot = {}
    for path in API_PATHS:
        snapshot[path.rsplit("/", 1)[-1]] = fetch_json(
            root + path, token, urlopen=urlopen, timeout=timeout
        )
    return snapshot


def fetch_workspaces(tokens=None, *, base=API_BASE, urlopen=None, timeout=60):
    tokens = configured_tokens() if tokens is None else tokens
    if not tokens:
        raise SyncError(
            "No Refluencer API token is configured. "
            "Set REFLUENCER_API_TOKEN or REFLUENCER_OOC_API_TOKEN."
        )
    return [fetch_workspace(token, base=base, urlopen=urlopen, timeout=timeout) for token in tokens]


def build_live(snapshots, *, now, previews_dir):
    """Merge workspace snapshots into the live.json document."""
    local = _shanghai(now)
    today = local.strftime("%Y-%m-%d")
    previews = Path(previews_dir)

    accounts = []
    seen_handles = set()
    series = {}
    anonymous = []
    video_drafts = []
    metric_drafts = []

    for snapshot in snapshots:
        parsed_accounts = _accounts_from_snapshot(snapshot)
        for account in parsed_accounts:
            if account["handle"] in seen_handles:
                existing = next(item for item in accounts if item["handle"] == account["handle"])
                if existing.get("followers") is None and account.get("followers") is not None:
                    existing["followers"] = account["followers"]
                continue
            seen_handles.add(account["handle"])
            accounts.append(account)
        attributed, anon = _series_from_metrics(snapshot.get("metrics") or {}, parsed_accounts)
        for handle, points in attributed.items():
            # The same account in two workspaces must not be added twice.
            if handle not in series or len(points) > len(series[handle]):
                series[handle] = points
        if anon:
            anonymous.append(anon)
        fetched_at = (snapshot.get("metrics") or {}).get("fetchedAt")
        for video in _video_rows(snapshot):
            draft = _draft_from_video(video, parsed_accounts, fetched_at)
            if draft:
                video_drafts.append(draft)
        for post in _metric_rows(snapshot):
            draft = _draft_from_metric(post, parsed_accounts, fetched_at)
            if draft:
                metric_drafts.append(draft)

    for draft in video_drafts + metric_drafts:
        for handle, platform in draft["handles"].items():
            if not handle or handle in seen_handles:
                continue
            seen_handles.add(handle)
            accounts.append({"id": "", "platform": platform or "tiktok", "handle": handle, "followers": None})

    for account in accounts:
        handle = account["handle"]
        if handle not in series and account.get("followers") is not None:
            series[handle] = [{"date": today, "followers": account["followers"]}]

    posts = _merge_posts(video_drafts, metric_drafts, previews)
    account_history, history = _histories(series, anonymous, today)
    live_accounts = [_account_row(account, series.get(account["handle"]), today) for account in accounts]
    live_accounts.sort(key=lambda row: _handle_sort_key(row["name"], row["platform"]))

    latest = history.get(today)
    growths = [row["growth"] for row in live_accounts if isinstance(row["growth"], int)]
    for points in anonymous:
        current = _carry(points, today)
        yesterday = _carry(points, _shift(today, -1))
        if current is not None and yesterday is not None:
            growths.append(current - yesterday)
    return {
        "updated": local.strftime("%Y-%m-%dT%H:%M+08:00"),
        "total": latest if latest is not None else sum(row["followers"] for row in live_accounts),
        "growth": sum(growths) if growths else 0,
        "accounts": live_accounts,
        "posts": posts,
        "accountHistory": account_history,
        "history": history,
        "growthLabel": GROWTH_LABEL,
    }


def write_live(path, document):
    path = Path(path)
    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Rebuild live.json from the Refluencer API.")
    parser.add_argument("--out", default=str(ROOT / "live.json"), help="Path to write live.json")
    parser.add_argument("--previews", default=str(ROOT / "previews"), help="Directory of preview mp4 files")
    args = parser.parse_args(argv)
    try:
        snapshots = fetch_workspaces()
        document = build_live(snapshots, now=datetime.now(timezone.utc), previews_dir=args.previews)
        write_live(args.out, document)
    except SyncError as exc:
        print(f"sync failed: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {args.out}")
    return 0


def _shanghai(now):
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(SHANGHAI)


def _accounts_from_snapshot(snapshot):
    settings = (snapshot.get("bootstrap") or {}).get("settings") or {}
    rows = []
    seen = set()
    for raw in settings.get("accounts") or []:
        account = _parse_account(raw)
        if not account or account["handle"] in seen:
            continue
        seen.add(account["handle"])
        rows.append(account)
    return rows


def _parse_account(raw):
    if not isinstance(raw, dict):
        return None
    platform = str(raw.get("platform") or "").strip().lower()
    handle = str(raw.get("username") or raw.get("handle") or "").strip().lstrip("@")
    label = str(raw.get("name") or "")
    if not handle:
        match = HANDLE_RE.search(label)
        handle = match.group(1) if match else ""
    handle = handle.lower()
    if platform not in PLATFORM_ORDER:
        lowered = label.lower()
        if "instagram" in lowered:
            platform = "instagram"
        elif "tiktok" in lowered:
            platform = "tiktok"
        elif "youtube" in lowered:
            platform = "youtube"
    if not handle or not platform:
        return None
    return {
        "id": str(raw.get("id") or raw.get("_id") or ""),
        "platform": platform,
        "handle": handle,
        "followers": _as_int(raw.get("followers")),
    }


def _series_from_metrics(metrics, accounts):
    by_handle = {}
    bare = []
    id_to_handle = {account["id"]: account["handle"] for account in accounts if account["id"]}

    def add(handle, date, followers):
        if handle and date and followers is not None:
            by_handle.setdefault(handle, []).append({"date": date, "followers": followers})

    for point in metrics.get("followerSeries") or []:
        if not isinstance(point, dict):
            continue
        date = _as_date(point.get("date"))
        followers = _as_int(point.get("followers"))
        handle = str(point.get("handle") or point.get("username") or "").strip().lstrip("@").lower()
        if not handle and point.get("accountId") is not None:
            handle = id_to_handle.get(str(point.get("accountId")), "")
        if handle:
            add(handle, date, followers)
        elif date and followers is not None:
            bare.append({"date": date, "followers": followers})

    stats = metrics.get("followerStats") if isinstance(metrics.get("followerStats"), dict) else {}
    raw_stats = stats.get("stats") if isinstance(stats.get("stats"), dict) else stats
    meta = {}
    for item in stats.get("accounts") or []:
        if isinstance(item, dict):
            meta[str(item.get("_id") or item.get("id") or "")] = item
    if isinstance(raw_stats, dict):
        for account_id, points in raw_stats.items():
            if not isinstance(points, list):
                continue
            info = meta.get(str(account_id), {})
            handle = id_to_handle.get(str(account_id), "")
            if not handle:
                parsed = _parse_account({
                    "platform": info.get("platform"),
                    "username": info.get("username") or info.get("name"),
                    "name": info.get("name") or "",
                })
                handle = parsed["handle"] if parsed else ""
            for point in points:
                if not isinstance(point, dict):
                    continue
                add(handle, _as_date(point.get("date")), _as_int(point.get("followers")))

    anonymous = []
    if bare:
        tiktoks = [account for account in accounts if account["platform"] == "tiktok"]
        if len(tiktoks) == 1 and tiktoks[0]["handle"] not in by_handle:
            by_handle.setdefault(tiktoks[0]["handle"], []).extend(bare)
        else:
            anonymous = bare
    return {handle: _collapse(points) for handle, points in by_handle.items()}, _collapse(anonymous)


def _collapse(points):
    by_date = {}
    for point in points:
        by_date[point["date"]] = point["followers"]
    return [{"date": date, "followers": by_date[date]} for date in sorted(by_date)]


def _video_rows(snapshot):
    videos = snapshot.get("videos") or {}
    rows = videos.get("videos") if isinstance(videos, dict) else None
    return [row for row in rows or [] if isinstance(row, dict)]


def _metric_rows(snapshot):
    metrics = snapshot.get("metrics") or {}
    return [row for row in metrics.get("posts") or [] if isinstance(row, dict)]


def _draft_from_video(video, workspace_accounts, fetched_at):
    status = _status(video.get("post") or video.get("status"))
    date = _as_date(video.get("date"))
    if not status or not date:
        return None
    targets = _video_targets(video, workspace_accounts)
    url = video.get("postUrl") or video.get("url") or ""
    url_handle, url_platform = _handle_from_url(url)
    if not url_handle and url_platform:
        matching = [account for account in targets if account["platform"] == url_platform]
        if len(matching) == 1:
            url_handle = matching[0]["handle"]
    handles = {account["handle"]: account["platform"] for account in targets}
    if url_handle and url_handle not in handles:
        handles[url_handle] = url_platform or handles.get(url_handle) or "tiktok"
    release_handle = url_handle if url_handle in handles else (url_handle or (targets[0]["handle"] if len(targets) == 1 else ""))
    releases = {}
    if release_handle and str(url).startswith("https://"):
        platform = handles.get(release_handle) or url_platform or "tiktok"
        handles.setdefault(release_handle, platform)
        releases[(release_handle, _canonical_url(url))] = _release(release_handle, url, video, fetched_at)
    return {
        "title": _video_title(video),
        "date": date,
        "time": _as_time(video.get("time")),
        "status": status,
        "from_video": True,
        "video_ids": _video_ids(video),
        "handles": handles,
        "releases": releases,
    }


def _draft_from_metric(post, workspace_accounts, fetched_at):
    date = _as_date(post.get("date") or post.get("publishedAt"))
    if not date:
        return None
    url = post.get("url") or post.get("platformPostUrl") or ""
    handle, platform = _handle_from_url(url)
    if not handle:
        same_platform = [account for account in workspace_accounts if account["platform"] == platform] if platform else []
        if len(same_platform) == 1:
            handle = same_platform[0]["handle"]
            platform = same_platform[0]["platform"]
        elif len(workspace_accounts) == 1:
            handle = workspace_accounts[0]["handle"]
            platform = workspace_accounts[0]["platform"]
    handles = {handle: platform} if handle else {}
    releases = {}
    if handle and str(url).startswith("https://"):
        releases[(handle, _canonical_url(url))] = _release(handle, url, post, fetched_at)
    elif str(url).startswith("https://"):
        releases[("", _canonical_url(url))] = _release(handle, url, post, fetched_at)
    title = str(post.get("title") or post.get("caption") or "Video").split("\n", 1)[0].strip()[:80] or "Video"
    return {
        "title": title,
        "date": date,
        "time": _as_time(post.get("time")),
        "status": "posted",
        "from_video": False,
        "video_ids": [_metric_video_id(post)],
        "handles": handles,
        "releases": releases,
    }


def _video_targets(video, workspace_accounts):
    raw = video.get("accounts")
    if isinstance(raw, list) and raw:
        parsed = [account for account in (_parse_account(item) for item in raw) if account]
        return parsed or workspace_accounts
    external = bool(video.get("external"))
    url_handle, _platform = _handle_from_url(video.get("postUrl") or "")
    if external or url_handle:
        matched = [account for account in workspace_accounts if account["handle"] == url_handle]
        if matched:
            return matched
        if url_handle:
            return [{"id": "", "platform": _platform or "tiktok", "handle": url_handle, "followers": None}]
        return []
    return list(workspace_accounts)


def _video_title(video):
    title = str(video.get("title") or "").strip()
    if title:
        return title
    for version in video.get("vs") or []:
        caption = str(version.get("caption") or "").strip()
        if caption:
            return caption.split("\n", 1)[0][:80]
    return "Video"


def _video_ids(video):
    found = []
    for version in video.get("vs") or []:
        if not isinstance(version, dict):
            continue
        for field in ("src", "poster"):
            match = MEDIA_RE.search(str(version.get(field) or ""))
            if match:
                found.append(match.group(1).lower())
    match = MEDIA_RE.search(str(video.get("poster") or ""))
    if match:
        found.append(match.group(1).lower())
    video_id = str(video.get("id") or video.get("videoId") or "")
    if video_id:
        found.append(video_id)
    # Preserve order, drop duplicates.
    unique = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def _metric_video_id(post):
    key = str(post.get("key") or post.get("id") or "")
    if re.fullmatch(r"[A-Za-z0-9_-]{6,80}", key):
        return key
    basis = str(post.get("url") or post.get("title") or key)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _release(handle, url, raw, fetched_at):
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else raw
    views = _as_int(stats.get("views"))
    return {
        "handle": handle,
        "url": url if str(url).startswith("https://") else "",
        "views": views,
        "viewsAsOf": _format_as_of(fetched_at) if views is not None else None,
        "likes": _as_int(stats.get("likes")),
        "comments": _as_int(stats.get("comments")),
        "saves": _as_int(stats.get("saves")),
        "newFollowers": _as_int(stats.get("newFollowers") if "newFollowers" in stats else stats.get("follows")),
        "watch": _as_watch(stats.get("watch") if "watch" in stats else stats.get("igReelsAvgWatchTime")),
        "completion": _as_completion(stats.get("completion") if "completion" in stats else stats.get("completionRate")),
        "retention": _as_retention(stats.get("retention") if "retention" in stats else stats.get("retentionCurve")),
    }


def _merge_posts(video_drafts, metric_drafts, previews):
    groups = []
    by_title = {}
    by_url = {}

    def remember(group):
        key = (group["date"], _norm_title(group["title"]))
        if key[1]:
            by_title[key] = group
        for url in _draft_urls(group):
            by_url[url] = group

    for draft in video_drafts:
        key = (draft["date"], _norm_title(draft["title"]))
        group = by_title.get(key) if key[1] else None
        if group is None:
            groups.append(draft)
            remember(draft)
        else:
            _combine(group, draft)
            remember(group)

    for draft in metric_drafts:
        group = next((by_url[url] for url in _draft_urls(draft) if url in by_url), None)
        if group is None:
            key = (draft["date"], _norm_title(draft["title"]))
            group = by_title.get(key) if key[1] else None
        if group is None:
            groups.append(draft)
            remember(draft)
        else:
            _combine(group, draft)
            remember(group)

    posts = [_freeze_post(group, previews) for group in groups]
    posts.sort(key=lambda post: post["title"])
    posts.sort(key=lambda post: (post["date"], post["time"]), reverse=True)
    return posts


def _combine(group, draft):
    if draft["status"] == "posted":
        group["status"] = "posted"
    if draft.get("from_video") and not group.get("from_video"):
        group["title"] = draft["title"]
        group["from_video"] = True
    elif draft.get("from_video") and group.get("from_video") and len(draft["title"]) > len(group["title"]):
        group["title"] = draft["title"]
    if draft["time"] and (not group["time"] or (draft["status"] == "posted" and group["status"] == "posted" and draft["time"] < group["time"])):
        group["time"] = draft["time"]
    group["handles"].update(draft["handles"])
    for video_id in draft["video_ids"]:
        if video_id not in group["video_ids"]:
            group["video_ids"].append(video_id)
    for key, release in draft["releases"].items():
        current = group["releases"].get(key)
        group["releases"][key] = release if current is None else _merge_release(current, release)


def _merge_release(old, new):
    merged = dict(old)
    for field in ("views", "likes", "comments", "saves", "newFollowers", "watch", "completion"):
        if new.get(field) is not None:
            merged[field] = new[field]
    if new.get("retention"):
        merged["retention"] = new["retention"]
    if new.get("url"):
        merged["url"] = new["url"]
    if new.get("views") is not None and new.get("viewsAsOf"):
        merged["viewsAsOf"] = new["viewsAsOf"]
    if merged.get("views") is None:
        merged["viewsAsOf"] = None
    return merged


def _dedupe_releases(group):
    by_url = {}
    order = []
    for release in group["releases"].values():
        canon = _canonical_url(release["url"])
        if not canon:
            order.append(release)
            continue
        current = by_url.get(canon)
        if current is None:
            by_url[canon] = dict(release)
            order.append(by_url[canon])
            continue
        merged = _merge_release(current, release)
        if release.get("handle") and not current.get("handle"):
            merged["handle"] = release["handle"]
        current.clear()
        current.update(merged)
    return order


def _freeze_post(group, previews):
    video_id = _choose_video_id(group["video_ids"], previews)
    handles = sorted(group["handles"].items(), key=lambda item: _handle_sort_key(item[0], item[1]))
    platforms = []
    for _handle, platform in handles:
        if platform and platform not in platforms:
            platforms.append(platform)
    platforms.sort(key=lambda platform: (PLATFORM_ORDER.index(platform) if platform in PLATFORM_ORDER else len(PLATFORM_ORDER), platform))
    releases = _dedupe_releases(group)
    releases.sort(key=lambda release: (_handle_sort_key(release["handle"], group["handles"].get(release["handle"], "")), release["url"]))
    urls = [release["url"] for release in releases if str(release["url"]).startswith("https://")]
    return {
        "previewReady": _preview_ready(video_id, previews),
        "releases": releases,
        "videoId": video_id,
        "title": group["title"],
        "account": ", ".join(f"@{handle}" for handle, _platform in handles if handle),
        "platform": ", ".join(platforms),
        "status": group["status"],
        "date": group["date"],
        "time": group["time"],
        "views": _sum_opt(release["views"] for release in releases),
        "comments": _sum_opt(release["comments"] for release in releases),
        "urls": urls,
        "url": urls[0] if urls else "",
    }


def _choose_video_id(video_ids, previews):
    uuids = [video_id for video_id in video_ids if UUID_RE.fullmatch(video_id or "")]
    for video_id in uuids:
        if _preview_ready(video_id, previews):
            return video_id.lower()
    if uuids:
        return uuids[0].lower()
    for video_id in video_ids:
        if video_id:
            return video_id
    return hashlib.sha256("|".join(video_ids).encode("utf-8")).hexdigest()[:16]


def _preview_ready(video_id, previews):
    if not video_id or not UUID_RE.fullmatch(video_id):
        return False
    return (previews / f"{video_id}.mp4").is_file()


def _draft_urls(draft):
    return [url for (_handle, url) in draft["releases"] if url]


def _histories(series, anonymous, today):
    dated = []
    for points in list(series.values()) + list(anonymous):
        dated.extend(point["date"] for point in points)
    if not dated:
        return {}, {}
    start = min(dated)
    if start > today:
        return {}, {}
    account_history = {}
    history = {}
    for day in _date_range(start, today):
        row = {}
        for handle, points in series.items():
            value = _carry(points, day)
            if value is not None:
                row[handle] = value
        anon_values = [_carry(points, day) for points in anonymous]
        anon_values = [value for value in anon_values if value is not None]
        ordered = dict(sorted(row.items(), key=lambda item: _handle_sort_key(item[0], "")))
        if not ordered and not anon_values:
            continue
        account_history[day] = ordered
        history[day] = sum(ordered.values()) + sum(anon_values)
    return account_history, history


def _account_row(account, points, today):
    current = _carry(points or [], today)
    growth = None
    net_periods = {}
    if current is not None:
        yesterday = _carry(points or [], _shift(today, -1))
        if yesterday is not None:
            growth = current - yesterday
        for days in PERIODS:
            baseline = _carry(points or [], _shift(today, -days))
            if baseline is not None:
                net_periods[str(days)] = current - baseline
    # A missing count is stored as 0 so the page can still add up the accounts it
    # does know. Net stays empty, and the comparison shows a dash instead of a
    # made-up change. Refluencer's unlabeled follower series is TikTok-only.
    return {
        "name": account["handle"],
        "platform": account["platform"],
        "followers": 0 if current is None else current,
        "netPeriods": net_periods,
        "growth": 0 if growth is None else growth,
    }


def _carry(points, day):
    value = None
    for point in points:
        if point["date"] <= day:
            value = point["followers"]
        else:
            break
    return value


def _date_range(start, end):
    day = start
    while day <= end:
        yield day
        day = _shift(day, 1)


def _shift(day, days):
    parsed = datetime.strptime(day, "%Y-%m-%d") + timedelta(days=days)
    return parsed.strftime("%Y-%m-%d")


def _handle_sort_key(handle, platform):
    if handle in HANDLE_ORDER:
        return (HANDLE_ORDER.index(handle), handle)
    platform_rank = PLATFORM_ORDER.index(platform) if platform in PLATFORM_ORDER else len(PLATFORM_ORDER)
    return (len(HANDLE_ORDER) + platform_rank, handle or "~")


def _norm_title(title):
    return re.sub(r"\s+", " ", str(title or "").casefold()).strip()


def _status(value):
    text = str(value or "").lower()
    if text in ("posted", "published", "live"):
        return "posted"
    if text == "scheduled":
        return "scheduled"
    return ""


def _handle_from_url(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return "", ""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc.lower()
    if "tiktok.com" in host:
        match = re.match(r"/@([^/]+)/", parts.path)
        return (match.group(1).lower(), "tiktok") if match else ("", "tiktok")
    if "instagram.com" in host:
        match = re.match(r"/([^/]+)/", parts.path)
        if match and match.group(1) not in ("reel", "p", "stories", "explore", "accounts"):
            return match.group(1).lower(), "instagram"
        return "", "instagram"
    return "", ""


def _canonical_url(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return ""
    parts = urllib.parse.urlsplit(url.strip())
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return urllib.parse.urlunsplit(("https", host, parts.path.rstrip("/"), "", ""))


def _as_date(value):
    if value is None:
        return ""
    match = DATE_RE.match(str(value)[:10])
    return match.group(0) if match else ""


def _as_time(value):
    match = re.match(r"^(\d{1,2}):(\d{2})", str(value or ""))
    if not match:
        return ""
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return ""
    return f"{hour:02d}:{minute:02d}"


def _as_int(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value == value and value not in (float("inf"), float("-inf")):
        return int(round(value))
    return None


def _as_float(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)) and value == value and value not in (float("inf"), float("-inf")):
        return float(value)
    return None


def _as_watch(value):
    number = _as_float(value)
    if number is None or number < 0:
        return None
    # Refluencer passes Zernio's igReelsAvgWatchTime through in milliseconds.
    # The dashboard prints this field as seconds.
    if number >= 1000:
        number /= 1000
    return round(number, 2)


def _as_completion(value):
    number = _as_float(value)
    if number is None:
        return None
    if 1 < number <= 100:
        number /= 100
    if number < 0 or number > 1:
        return None
    return round(number, 4)


def _as_retention(value):
    if isinstance(value, list):
        dense = []
        for item in value[:60]:
            point = _as_completion(item)
            if point is None:
                break
            dense.append(point)
        return dense or None
    if isinstance(value, dict):
        by_second = {}
        for key, item in value.items():
            try:
                second = int(key)
            except (TypeError, ValueError):
                continue
            point = _as_completion(item)
            if point is None or second < 0 or second > 59:
                continue
            by_second[second] = point
        dense = []
        for second in range(60):
            if second not in by_second:
                break
            dense.append(by_second[second])
        return dense or None
    return None


def _format_as_of(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        moment = datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    elif isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
    else:
        return None
    return moment.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")


def _sum_opt(values):
    numbers = [value for value in values if isinstance(value, int)]
    return sum(numbers) if numbers else None


if __name__ == "__main__":
    sys.exit(main())
