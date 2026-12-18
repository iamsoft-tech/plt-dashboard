#!/usr/bin/env python3
"""Rebuild live.json from Iamsoft ID for Out of Colours.

POSTs to https://app.iamsoft.ai/api/v1/operations/<operation> with the raw
REFLUENCER_API_TOKEN. The Bearer prefix is added on the request only. The
token is never printed, logged, or written into live.json.

Every account list_accounts returns is written. Postiz names platforms
tiktok-business and instagram-standalone and often leaves followers empty,
so those names are read as TikTok and Instagram, and a missing count uses
that account's own dashboard figure. A dashboard read for every account on
the brand adds those accounts together, so this script asks
refluencer.read_dashboard for one account at a time. One account whose
history call fails stays in the file with the counts it does have; the
other accounts still refresh. refluencer.list_posts and
refluencer.read_calendar fill the campaign posts the page already reads.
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

API_BASE = "https://app.iamsoft.ai/api"
BRAND_ID = "72b03da0-6ba1-4f3d-be1b-9b31470170f0"
TOKEN_ENV = "REFLUENCER_API_TOKEN"
SHANGHAI = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]

# Matches the account string order already published in live.json.
HANDLE_ORDER = (
    "alex.mei.iamsoft",
    "myoutofcoloursceo",
    "alex.mei1212",
    "ooc.ceo",
)
PLATFORM_ORDER = ("instagram", "tiktok", "youtube", "facebook")
# Postiz identifiers, plus the names already on the board.
PLATFORM_ALIASES = {
    "instagram": "instagram",
    "instagram-standalone": "instagram",
    "ig": "instagram",
    "tiktok": "tiktok",
    "tiktok-business": "tiktok",
    "youtube": "youtube",
    "facebook": "facebook",
    "fb": "facebook",
    "x": "x",
    "twitter": "x",
    "linkedin": "linkedin",
    "linkedin-page": "linkedin",
}
PERIODS = (7, 30, 90)
DASHBOARD_PERIOD = "90"
CALENDAR_PAST_DAYS = 180
CALENDAR_FUTURE_DAYS = 60
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

GROWTH_LABEL = "New followers (net since yesterday)"
POSTED_STATES = {"posted"}
SCHEDULED_STATES = {"scheduled", "late", "approved", "review", "notes", "draft"}


class SyncError(RuntimeError):
    """A sync failure whose message is safe to print (no token)."""


def configured_token(environ=None):
    """Return the raw token. A stored Bearer prefix is removed, then added by the request."""
    env = os.environ if environ is None else environ
    value = (env.get(TOKEN_ENV) or "").strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    if not value:
        raise SyncError("No Iamsoft ID API token is configured. Set REFLUENCER_API_TOKEN.")
    return value


def call_operation(name, body, token, *, base=API_BASE, brand=BRAND_ID, urlopen=None, timeout=60):
    """POST one operation. Returns the result object. Never includes the token in an error."""
    url = base.rstrip("/") + "/v1/operations/" + name
    opener = urlopen or urllib.request.urlopen
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-iamsoft-brand": brand,
            "User-Agent": "plt-dashboard-sync",
        },
        method="POST",
    )
    try:
        with opener(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise SyncError(f"Iamsoft ID {name} failed: HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None) or "request failed"
        raise SyncError(f"Iamsoft ID {name} failed: {_public(reason, token)}") from None
    except TimeoutError:
        raise SyncError(f"Iamsoft ID {name} failed: timed out") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SyncError(f"Iamsoft ID {name} returned invalid JSON") from None
    if not isinstance(data, dict):
        raise SyncError(f"Iamsoft ID {name} returned an unexpected payload")
    if "result" not in data:
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        code = error.get("code") or "request rejected"
        raise SyncError(f"Iamsoft ID {name} failed: {_public(code, token)}")
    result = data["result"]
    if not isinstance(result, dict):
        raise SyncError(f"Iamsoft ID {name} returned an unexpected payload")
    return result


def fetch_snapshot(token=None, *, now, base=API_BASE, brand=BRAND_ID, urlopen=None, timeout=60):
    """Read accounts, each account's follower series, posts, and the calendar."""
    token = configured_token() if token is None else token
    if not token:
        raise SyncError("No Iamsoft ID API token is configured. Set REFLUENCER_API_TOKEN.")
    accounts_payload = call_operation(
        "refluencer.list_accounts", {}, token, base=base, brand=brand, urlopen=urlopen, timeout=timeout
    )
    accounts = _dedupe_accounts(_account_rows(accounts_payload))
    if not accounts:
        raise SyncError("Iamsoft ID returned no accounts.")
    today = _shanghai(now).strftime("%Y-%m-%d")
    series = {}
    for account in accounts:
        dashboard = {}
        # One account id per call. account "all" would add every handle on the brand.
        if account["id"] and account["id"] != "all":
            try:
                dashboard = call_operation(
                    "refluencer.read_dashboard",
                    {"account": account["id"], "period": DASHBOARD_PERIOD},
                    token,
                    base=base,
                    brand=brand,
                    urlopen=urlopen,
                    timeout=timeout,
                )
            except SyncError:
                dashboard = {}
        series[_series_key(account)] = series_for_account(dashboard, today=today, followers=account["followers"])
    posts = call_operation(
        "refluencer.list_posts", {}, token, base=base, brand=brand, urlopen=urlopen, timeout=timeout
    )
    calendar = call_operation(
        "refluencer.read_calendar",
        {"from": _shift(today, -CALENDAR_PAST_DAYS), "to": _shift(today, CALENDAR_FUTURE_DAYS)},
        token,
        base=base,
        brand=brand,
        urlopen=urlopen,
        timeout=timeout,
    )
    return {"accounts": accounts, "series": series, "posts": posts, "calendar": calendar}


def series_for_account(dashboard, *, today, followers):
    """Daily follower points for the one account this dashboard was requested for.

    Today's count is the list_accounts figure for that handle. The dashboard's
    followers.value is ignored: on an all-accounts read it is the brand total.
    """
    period = dashboard.get("period") if isinstance(dashboard, dict) else None
    block = dashboard.get("followers") if isinstance(dashboard, dict) else None
    start = _as_date(period.get("from")) if isinstance(period, dict) else ""
    end = _as_date(period.get("to")) if isinstance(period, dict) else ""
    raw = block.get("series") if isinstance(block, dict) else None
    points = []
    if start and end and isinstance(raw, list):
        day = start
        for value in raw:
            if day > end:
                break
            count = _as_int(value)
            if count is not None:
                points.append({"date": day, "followers": count})
            day = _shift(day, 1)
    current = _as_int(followers)
    if current is None and isinstance(block, dict):
        # list_accounts left the count empty (Postiz does this). This dashboard
        # was requested for one account, so its value is that handle's count.
        current = _as_int(block.get("value"))
    if current is not None and today:
        points = [point for point in points if point["date"] != today]
        points.append({"date": today, "followers": current})
    return _collapse(points)


def build_live(snapshot, *, now, previews_dir):
    """Map one Iamsoft ID snapshot into the live.json document."""
    local = _shanghai(now)
    today = local.strftime("%Y-%m-%d")
    accounts = snapshot.get("accounts") or []
    if not accounts:
        raise SyncError("Iamsoft ID returned no accounts.")
    series = snapshot.get("series") or {}
    previews = Path(previews_dir)
    live_accounts = []
    history_rows = []
    for account in accounts:
        points = _points_for(account, series, today)
        live_accounts.append(_account_row(account, points, today))
        history_rows.append((account["handle"], points))
    live_accounts.sort(key=lambda row: _handle_sort_key(row["name"], row["platform"]))
    posts = _posts(snapshot, accounts, previews)
    account_history, history = _histories(history_rows, today)
    latest = history.get(today)
    growths = [row["growth"] for row in live_accounts if isinstance(row["growth"], int)]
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
    parser = argparse.ArgumentParser(description="Rebuild live.json from Iamsoft ID.")
    parser.add_argument("--out", default=str(ROOT / "live.json"), help="Path to write live.json")
    parser.add_argument("--previews", default=str(ROOT / "previews"), help="Directory of preview mp4 files")
    args = parser.parse_args(argv)
    try:
        now = datetime.now(timezone.utc)
        snapshot = fetch_snapshot(now=now)
        document = build_live(snapshot, now=now, previews_dir=args.previews)
        write_live(args.out, document)
    except SyncError as exc:
        print(f"sync failed: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {args.out}")
    return 0


def _account_rows(payload):
    rows = []
    for raw in _list(payload, "accounts"):
        if not isinstance(raw, dict):
            continue
        platform = _normalize_platform(raw.get("platform"))
        handle = _normalize_handle(raw.get("handle") or raw.get("username") or raw.get("profile") or raw.get("name"))
        if not handle or not platform:
            continue
        rows.append({
            "id": str(raw.get("id") or ""),
            "platform": platform,
            "handle": handle,
            "followers": _account_followers(raw),
            "state": str(raw.get("state") or ""),
        })
    return rows


def _dedupe_accounts(rows):
    """One row per handle on a platform. TikTok and Instagram both stay.

    A second connection of the same handle on the same platform (an old key
    left beside the Postiz one) is not added on top.
    """
    chosen = {}
    for row in rows:
        key = (row["handle"], row["platform"])
        current = chosen.get(key)
        if current is None or _prefer_account(row, current):
            chosen[key] = row
    return list(chosen.values())


def _prefer_account(new, old):
    def rank(row):
        return (row["state"] == "connected", row["followers"] is not None)
    return rank(new) > rank(old)


def _posts(snapshot, accounts, previews):
    performance = _perf_index(_list(snapshot.get("posts"), "posts"))
    used = set()
    groups = []
    for item in _list(snapshot.get("calendar"), "items"):
        if not isinstance(item, dict):
            continue
        status = _calendar_status(item.get("state"))
        date = _as_date(item.get("day"))
        if not status or not date:
            continue
        group = _group_from_calendar(item, status, date, accounts, performance, used)
        if group:
            groups.append(group)
    for url, post in performance.items():
        if url in used:
            continue
        group = _group_from_performance(post, accounts)
        if group:
            groups.append(group)
            used.add(url)
    posts = [_freeze_post(group, previews) for group in groups]
    posts.sort(key=lambda post: post["title"])
    posts.sort(key=lambda post: (post["date"], post["time"]), reverse=True)
    return posts


def _group_from_calendar(item, status, date, accounts, performance, used):
    handles = {}
    for raw in item.get("platforms") or []:
        parsed = _platform_row(raw)
        if parsed:
            handles[parsed["handle"]] = parsed["platform"]
    releases = {}
    links = [url for url in item.get("links") or [] if isinstance(url, str) and url.startswith("https://")]
    for url in links:
        canon = _canonical_url(url)
        if not canon or canon in releases:
            continue
        handle, platform = _handle_from_url(url)
        if not handle and platform:
            matching = [item_handle for item_handle, item_platform in handles.items() if item_platform == platform]
            if len(matching) == 1:
                handle = matching[0]
        if not handle and len(handles) == 1:
            handle = next(iter(handles))
            platform = handles[handle]
        if handle:
            handles.setdefault(handle, platform or "tiktok")
        perf = performance.get(canon)
        release = _release(handle, url, perf, item.get("numbers"), use_numbers=len(links) == 1)
        releases[canon] = release
        used.add(canon)
    return {
        "title": _title(item.get("title")),
        "date": date,
        "time": _as_time(item.get("time")),
        "status": status,
        "video_id": str(item.get("videoId") or ""),
        "handles": handles,
        "releases": releases,
    }


def _group_from_performance(post, accounts):
    url = post.get("link") or ""
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    posted_at = _parse_moment(post.get("postedAt"))
    if posted_at is None:
        return None
    local = posted_at.astimezone(SHANGHAI)
    handle, platform = _handle_from_url(url)
    if not platform:
        platform = _normalize_platform(post.get("platform"))
    if not handle:
        same = [account for account in accounts if account["platform"] == platform] if platform else []
        if len(same) == 1:
            handle = same[0]["handle"]
            platform = same[0]["platform"]
        elif len(accounts) == 1:
            handle = accounts[0]["handle"]
            platform = accounts[0]["platform"]
    handles = {handle: platform} if handle else {}
    if handle and not platform:
        handles[handle] = "tiktok"
    return {
        "title": _title(post.get("title")),
        "date": local.strftime("%Y-%m-%d"),
        "time": local.strftime("%H:%M"),
        "status": "posted",
        "video_id": str(post.get("id") or ""),
        "handles": handles,
        "releases": {_canonical_url(url): _release(handle, url, post, None, use_numbers=False)},
    }


def _release(handle, url, perf, numbers, *, use_numbers):
    views, views_as_of = _views(perf, numbers if use_numbers else None)
    saves = _as_int(perf.get("saves")) if isinstance(perf, dict) else None
    likes = comments = watch = completion = None
    if use_numbers and isinstance(numbers, dict):
        likes = _as_int(numbers.get("likes"))
        comments = _as_int(numbers.get("comments"))
        if saves is None:
            saves = _as_int(numbers.get("saves"))
        watch = _as_seconds(numbers.get("averageWatchSeconds"))
        completion = _as_completion(numbers.get("completion"))
    return {
        "handle": handle or "",
        "url": url if str(url).startswith("https://") else "",
        "views": views,
        "viewsAsOf": views_as_of,
        "likes": likes,
        "comments": comments,
        "saves": saves,
        "newFollowers": None,
        "watch": watch,
        "completion": completion,
        "retention": None,
    }


def _views(perf, numbers):
    """Best known view total for one release. Day-7 and day-1 counts are dated."""
    candidates = []
    if isinstance(perf, dict):
        posted = _as_date(str(perf.get("postedAt") or "")[:10])
        day7 = _as_int(perf.get("day7"))
        day1 = _as_int(perf.get("day1"))
        if day7 is not None and posted:
            candidates.append((day7, _shift(posted, 7)))
        elif day1 is not None and posted:
            candidates.append((day1, _shift(posted, 1)))
    if isinstance(numbers, dict):
        stored = _as_int(numbers.get("views"))
        if stored is not None:
            candidates.append((stored, ""))
    if not candidates:
        return None, None
    views, day = max(candidates, key=lambda item: (item[0], item[1] != ""))
    return views, (f"{day} 00:00" if day else None)


def _perf_index(posts):
    found = {}
    for post in posts:
        if not isinstance(post, dict):
            continue
        url = _canonical_url(post.get("link") or "")
        if not url:
            continue
        current = found.get(url)
        if current is None or (_views_hint(current) is None and _views_hint(post) is not None):
            found[url] = post
    return found


def _views_hint(post):
    return _as_int(post.get("day7")) if _as_int(post.get("day7")) is not None else _as_int(post.get("day1"))


def _freeze_post(group, previews):
    video_id = _choose_video_id(group["video_id"], group["releases"])
    handles = sorted(group["handles"].items(), key=lambda item: _handle_sort_key(item[0], item[1]))
    platforms = []
    for _handle, platform in handles:
        if platform and platform not in platforms:
            platforms.append(platform)
    platforms.sort(key=lambda platform: (PLATFORM_ORDER.index(platform) if platform in PLATFORM_ORDER else len(PLATFORM_ORDER), platform))
    releases = list(group["releases"].values())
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


def _choose_video_id(video_id, releases):
    if UUID_RE.fullmatch(video_id or ""):
        return video_id.lower()
    if video_id:
        return video_id
    basis = "|".join(release["url"] for release in releases.values()) if isinstance(releases, dict) else ""
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _preview_ready(video_id, previews):
    if not video_id or not UUID_RE.fullmatch(video_id):
        return False
    return (previews / f"{video_id}.mp4").is_file()


def _histories(rows, today):
    dated = [point["date"] for _handle, points in rows for point in points]
    if not dated:
        return {}, {}
    start = min(dated)
    if start > today:
        return {}, {}
    account_history = {}
    history = {}
    for day in _date_range(start, today):
        row = {}
        for handle, points in rows:
            value = _carry(points, day)
            if value is None:
                continue
            # Two platforms can share a handle. Each kept account adds its own count.
            row[handle] = value if handle not in row else row[handle] + value
        if not row:
            continue
        ordered = dict(sorted(row.items(), key=lambda item: _handle_sort_key(item[0], "")))
        account_history[day] = ordered
        history[day] = sum(ordered.values())
    return account_history, history


def _account_row(account, points, today):
    current = _carry(points or [], today)
    if current is None:
        current = _as_int(account.get("followers"))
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
    return {
        "name": account["handle"],
        "platform": account["platform"],
        "followers": 0 if current is None else current,
        "netPeriods": net_periods,
        "growth": 0 if growth is None else growth,
    }


def _today_point(account, today):
    count = _as_int(account.get("followers"))
    if count is None:
        return []
    return [{"date": today, "followers": count}]


def _series_key(account):
    return account["id"] or f"{account['platform']}:{account['handle']}"


def _points_for(account, series, today):
    points = series.get(_series_key(account)) or series.get(account["handle"]) or []
    if not points and account.get("followers") is not None:
        return [{"date": today, "followers": account["followers"]}]
    return points


def _account_followers(raw):
    followers = raw.get("followers")
    if followers is None and isinstance(raw.get("stats"), dict):
        followers = raw["stats"].get("followers")
    if followers is None:
        followers = raw.get("followerCount")
    return _as_int(followers)


def _normalize_platform(value):
    text = str(value or "").strip().lower().replace("_", "-").replace(" ", "-")
    if text in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[text]
    if text.startswith("tiktok"):
        return "tiktok"
    if text.startswith("instagram"):
        return "instagram"
    if text.startswith("linkedin"):
        return "linkedin"
    return text


def _normalize_handle(value):
    text = str(value or "").strip()
    if text.lower().startswith("http"):
        handle, _platform = _handle_from_url(text)
        if handle:
            return handle
    match = re.search(r"@([A-Za-z0-9._]+)", text)
    if match and (text.startswith("@") or " " in text or "/" in text):
        return match.group(1).lower()
    return text.lstrip("@").strip().lower()


def _platform_row(raw):
    if not isinstance(raw, dict):
        return None
    platform = _normalize_platform(raw.get("platform"))
    handle = _normalize_handle(raw.get("handle") or raw.get("username") or "")
    if not handle or not platform:
        return None
    return {"platform": platform, "handle": handle}


def _calendar_status(value):
    text = str(value or "").lower()
    if text in POSTED_STATES:
        return "posted"
    if text in SCHEDULED_STATES:
        return "scheduled"
    return ""


def _title(value):
    title = re.sub(r"<[^>]+>", " ", str(value or ""))
    title = title.replace("&amp;", "&").replace("&nbsp;", " ")
    title = re.sub(r"\s+", " ", title).strip()
    return title[:200] if title else "Video"


def _carry(points, day):
    value = None
    for point in points:
        if point["date"] <= day:
            value = point["followers"]
        else:
            break
    return value


def _collapse(points):
    by_date = {}
    for point in points:
        by_date[point["date"]] = point["followers"]
    return [{"date": date, "followers": by_date[date]} for date in sorted(by_date)]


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
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


def _as_float(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)) and value == value and value not in (float("inf"), float("-inf")):
        return float(value)
    return None


def _as_seconds(value):
    number = _as_float(value)
    if number is None or number < 0:
        return None
    # Postiz sometimes reports a few seconds of watch time in milliseconds.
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


def _parse_moment(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _list(payload, key):
    if isinstance(payload, dict) and isinstance(payload.get(key), list):
        return payload[key]
    return []


def _shanghai(now):
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(SHANGHAI)


def _public(value, token):
    text = str(value)
    if token and token in text:
        text = text.replace(token, "[redacted]")
    return text[:200]


def _sum_opt(values):
    numbers = [value for value in values if isinstance(value, int)]
    return sum(numbers) if numbers else None


if __name__ == "__main__":
    sys.exit(main())
