#!/usr/bin/env python3
"""Fixture tests for the Iamsoft ID live.json sync.

The assertions follow the document index.html already reads. Follower counts
for a handle come from refluencer.list_accounts. The dashboard followers
total is not copied onto @ooc.ceo.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_live

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 23, 7, 26, tzinfo=timezone.utc)  # 15:26 in Shanghai
TODAY = "2026-11-23"
PREVIEW_ID = "196fc66c-3469-5d04-8d5f-b2bcfe9addde"
TOKEN = "rf_test_token_should_never_leak"
OTHER_TOKEN = "rf_ooc_token_should_never_leak"
OOC_ID = "11111111-1111-4111-8111-111111111111"
OOC_STALE_ID = "33333333-3333-4333-8333-333333333333"
IG_ID = "22222222-2222-4222-8222-222222222222"
ALEX_TT_ID = "44444444-4444-4444-8444-444444444444"
ALEX_IG_ID = "55555555-5555-4555-8555-555555555555"
BRAND_TOTAL = 999999
STALE_FOLLOWERS = 50000

POST_KEYS = [
    "previewReady", "releases", "videoId", "title", "account", "platform",
    "status", "date", "time", "views", "comments", "urls", "url",
]
RELEASE_KEYS = [
    "handle", "url", "views", "viewsAsOf", "likes", "comments", "saves",
    "newFollowers", "watch", "completion", "retention",
]
ACCOUNT_KEYS = ["name", "platform", "followers", "netPeriods", "growth"]
TOP_KEYS = ["updated", "total", "growth", "accounts", "posts", "accountHistory", "history", "growthLabel"]
DEPRECATED_HOST = "refluencer.iamsoft.ai"


def assert_schema(test, document):
    test.assertEqual(list(document), TOP_KEYS)
    test.assertRegex(document["updated"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\+08:00$")
    test.assertEqual(document["growthLabel"], "New followers (net since yesterday)")
    test.assertIsInstance(document["accounts"], list)
    test.assertIsInstance(document["posts"], list)
    test.assertIsInstance(document["accountHistory"], dict)
    test.assertIsInstance(document["history"], dict)
    for account in document["accounts"]:
        test.assertEqual(list(account), ACCOUNT_KEYS)
        test.assertIsInstance(account["name"], str)
        test.assertIsInstance(account["platform"], str)
        test.assertTrue(account["followers"] is None or isinstance(account["followers"], int))
        test.assertIsInstance(account["netPeriods"], dict)
        for key, value in account["netPeriods"].items():
            test.assertRegex(key, r"^\d+$")
            test.assertIsInstance(value, int)
        test.assertTrue(account["growth"] is None or isinstance(account["growth"], int))
    for day, total in document["history"].items():
        test.assertRegex(day, r"^\d{4}-\d{2}-\d{2}$")
        test.assertIsInstance(total, int)
        test.assertGreaterEqual(total, sum(document["accountHistory"].get(day, {}).values()))
    for day, row in document["accountHistory"].items():
        test.assertRegex(day, r"^\d{4}-\d{2}-\d{2}$")
        for value in row.values():
            test.assertIsInstance(value, int)
    dates = [post["date"] for post in document["posts"]]
    test.assertEqual(dates, sorted(dates, reverse=True))
    for post in document["posts"]:
        test.assertEqual(list(post), POST_KEYS)
        test.assertIn(post["status"], ("posted", "scheduled"))
        test.assertRegex(post["date"], r"^\d{4}-\d{2}-\d{2}$")
        test.assertTrue(post["time"] == "" or len(post["time"]) == 5)
        test.assertIsInstance(post["previewReady"], bool)
        test.assertIsInstance(post["videoId"], str)
        test.assertTrue(post["views"] is None or isinstance(post["views"], int))
        test.assertTrue(post["comments"] is None or isinstance(post["comments"], int))
        for url in post["urls"]:
            test.assertTrue(url.startswith("https://"))
        test.assertTrue(post["url"] == "" or post["url"].startswith("https://"))
        for release in post["releases"]:
            test.assertEqual(list(release), RELEASE_KEYS)
            test.assertTrue(release["url"] == "" or release["url"].startswith("https://"))


def accounts_payload():
    return {
        "accounts": [
            {"id": OOC_STALE_ID, "platform": "tiktok", "handle": "ooc.ceo", "followers": STALE_FOLLOWERS, "state": "disconnected"},
            {"id": OOC_ID, "platform": "tiktok", "handle": "@ooc.ceo", "followers": 10436, "state": "connected"},
            {"id": IG_ID, "platform": "instagram", "handle": "myoutofcoloursceo", "followers": 3, "state": "connected"},
        ],
        "keys": {"label": "Posting", "items": [{"id": "abcd1234", "lastFour": "wxyz", "state": "valid"}]},
    }


def dashboard(start, values):
    return {
        "accounts": [
            {"id": OOC_ID, "platform": "tiktok", "handle": "ooc.ceo"},
            {"id": IG_ID, "platform": "instagram", "handle": "myoutofcoloursceo"},
        ],
        "period": {"from": start, "to": TODAY},
        "followers": {"value": BRAND_TOTAL, "series": values},
        "views": {"value": BRAND_TOTAL},
    }


def ooc_series():
    return [10000, 10010, 10020, 10030, 10040, 10050, 10100, 10200]


def posts_payload():
    return {"posts": [
        {
            "id": "post-tt",
            "title": "A caption that is not the campaign title",
            "platform": "tiktok",
            "postedAt": "2026-11-13T07:00:00Z",
            "link": "https://www.tiktok.com/@ooc.ceo/video/7710021649801792788",
            "day1": 20,
            "day7": 287,
            "saves": 1,
        },
        {
            "id": "post-ig",
            "title": "Instagram caption",
            "platform": "instagram",
            "postedAt": "2026-11-13T07:00:00Z",
            "link": "https://www.instagram.com/reel/Df8NqfuHLEQ/",
            "day1": 10,
            "day7": 186,
            "saves": 2,
        },
        {
            "id": "post-one",
            "title": "He left me.",
            "platform": "tiktok",
            "postedAt": "2026-11-13T07:00:00Z",
            "link": "https://www.tiktok.com/@ooc.ceo/video/7707547731115511047",
            "day7": 10,
            "saves": 9,
        },
    ]}


def calendar_payload():
    return {"items": [
        {
            "postId": "cal-shared",
            "videoId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            "title": "Shared reel",
            "day": "2026-11-20",
            "time": "07:00",
            "state": "posted",
            "platforms": [
                {"id": OOC_ID, "platform": "tiktok", "handle": "ooc.ceo"},
                {"id": IG_ID, "platform": "instagram", "handle": "myoutofcoloursceo"},
            ],
            "links": [
                "https://www.tiktok.com/@ooc.ceo/video/7710021649801792788",
                "https://www.instagram.com/reel/Df8NqfuHLEQ/",
            ],
            "numbers": {"views": 9999, "likes": 50, "comments": 4, "saves": 7, "averageWatchSeconds": 9, "completion": 0.5},
        },
        {
            "postId": "cal-one",
            "videoId": "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            "title": "He left me.",
            "day": "2026-11-13",
            "time": "15:00",
            "state": "posted",
            "platforms": [{"id": OOC_ID, "platform": "tiktok", "handle": "ooc.ceo"}],
            "links": ["https://www.tiktok.com/@ooc.ceo/video/7707547731115511047"],
            "numbers": {
                "views": 348, "likes": 2, "comments": 0, "saves": 0,
                "averageWatchSeconds": 3.35, "completion": 0.0261,
            },
        },
        {
            "postId": "cal-soon",
            "videoId": PREVIEW_ID,
            "title": "¥50 till payday",
            "day": "2026-11-24",
            "time": "17:00",
            "state": "approved",
            "platforms": [
                {"id": OOC_ID, "platform": "tiktok", "handle": "ooc.ceo"},
                {"id": IG_ID, "platform": "instagram", "handle": "myoutofcoloursceo"},
            ],
            "links": [],
            "numbers": None,
        },
    ]}


class Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps({"result": self.payload}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def route(request):
    body = json.loads(request.data.decode())
    name = urllib.parse.urlsplit(request.full_url).path.rsplit("/", 1)[-1]
    if name == "refluencer.list_accounts":
        return accounts_payload()
    if name == "refluencer.read_dashboard":
        if body.get("account") == OOC_ID:
            return dashboard("2026-11-16", ooc_series())
        if body.get("account") == IG_ID:
            return dashboard("2026-11-16", [3, 3, 3, 3, 3, 3, 3, 3])
        if body.get("account") == "all":
            return dashboard("2026-11-16", [BRAND_TOTAL] * 8)
        raise AssertionError(f"unexpected dashboard account {body.get('account')}")
    if name == "refluencer.list_posts":
        return posts_payload()
    if name == "refluencer.read_calendar":
        return calendar_payload()
    raise AssertionError(f"unexpected operation {name}")


class SchemaTests(unittest.TestCase):
    def test_published_live_json_matches_the_page_schema(self):
        document = json.loads((ROOT / "live.json").read_text(encoding="utf-8"))
        assert_schema(self, document)
        names = [account["name"] for account in document["accounts"]]
        self.assertTrue(document["accounts"])
        self.assertIn("ooc.ceo", [account["name"] for account in document["accounts"]])


class SeriesTests(unittest.TestCase):
    def test_today_uses_the_handle_count_and_ignores_the_dashboard_total(self):
        points = sync_live.series_for_account(
            dashboard("2026-11-16", ooc_series()), today=TODAY, followers=10436,
        )
        self.assertEqual(points[-1], {"date": TODAY, "followers": 10436})
        self.assertEqual(points[-2], {"date": "2026-11-22", "followers": 10100})
        self.assertNotIn(BRAND_TOTAL, [point["followers"] for point in points])


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.previews = Path(tempfile.mkdtemp())
        (self.previews / f"{PREVIEW_ID}.mp4").write_bytes(b"preview")
        self.calls = []

        def urlopen(request, timeout=0):
            self.calls.append(request)
            auth = request.get_header("Authorization") or ""
            if auth != f"Bearer {TOKEN}":
                raise AssertionError("bearer token was not the raw secret")
            if TOKEN in request.full_url or OTHER_TOKEN in request.full_url:
                raise AssertionError("token leaked into the url")
            if DEPRECATED_HOST in request.full_url:
                raise AssertionError("deprecated host")
            return Response(route(request))

        self.urlopen = urlopen

    def tearDown(self):
        shutil.rmtree(self.previews)

    def document(self, token=TOKEN):
        snapshot = sync_live.fetch_snapshot(token, now=NOW, urlopen=self.urlopen)
        return sync_live.build_live(snapshot, now=NOW, previews_dir=self.previews)

    def test_ooc_ceo_followers_come_from_list_accounts(self):
        document = self.document()
        assert_schema(self, document)
        self.assertEqual(document["updated"], "2026-11-23T15:26+08:00")
        self.assertEqual([account["name"] for account in document["accounts"]], ["myoutofcoloursceo", "ooc.ceo"])
        by_name = {account["name"]: account for account in document["accounts"]}
        self.assertEqual(by_name["ooc.ceo"]["platform"], "tiktok")
        self.assertEqual(by_name["ooc.ceo"]["followers"], 10436)
        self.assertEqual(by_name["ooc.ceo"]["growth"], 336)
        self.assertEqual(by_name["ooc.ceo"]["netPeriods"], {"7": 436})
        self.assertEqual(by_name["myoutofcoloursceo"]["followers"], 3)
        self.assertEqual(by_name["myoutofcoloursceo"]["growth"], 0)
        self.assertEqual(by_name["myoutofcoloursceo"]["netPeriods"], {"7": 0})
        self.assertEqual(document["total"], 10439)
        self.assertEqual(document["growth"], 336)
        self.assertEqual(document["history"][TODAY], 10439)
        self.assertEqual(document["accountHistory"]["2026-11-22"], {"myoutofcoloursceo": 3, "ooc.ceo": 10100})
        self.assertEqual(document["accountHistory"][TODAY], {"myoutofcoloursceo": 3, "ooc.ceo": 10436})

        names = [urllib.parse.urlsplit(call.full_url).path.rsplit("/", 1)[-1] for call in self.calls]
        self.assertEqual(names, [
            "refluencer.list_accounts",
            "refluencer.read_dashboard",
            "refluencer.read_dashboard",
            "refluencer.list_posts",
            "refluencer.read_calendar",
        ])
        bodies = [json.loads(call.data.decode()) for call in self.calls]
        self.assertEqual(bodies[0], {})
        self.assertEqual(bodies[1], {"account": OOC_ID, "period": "90"})
        self.assertEqual(bodies[2], {"account": IG_ID, "period": "90"})
        self.assertEqual(bodies[3], {})
        self.assertEqual(bodies[4], {
            "from": sync_live._shift(TODAY, -sync_live.CALENDAR_PAST_DAYS),
            "to": sync_live._shift(TODAY, sync_live.CALENDAR_FUTURE_DAYS),
        })
        self.assertNotIn("all", [body.get("account") for body in bodies])
        for call in self.calls:
            self.assertEqual(call.get_method(), "POST")
            self.assertEqual(call.get_header("X-iamsoft-brand"), sync_live.BRAND_ID)
            self.assertEqual(call.get_header("Content-type"), "application/json")
            self.assertNotIn(DEPRECATED_HOST, call.full_url)
            self.assertTrue(call.full_url.startswith("https://app.iamsoft.ai/api/v1/operations/"))

        shared = next(post for post in document["posts"] if post["title"] == "Shared reel")
        self.assertEqual(shared["status"], "posted")
        self.assertEqual(shared["date"], "2026-11-20")
        self.assertEqual(shared["account"], "@myoutofcoloursceo, @ooc.ceo")
        self.assertEqual(shared["platform"], "instagram, tiktok")
        self.assertEqual(shared["views"], 473)
        self.assertIsNone(shared["comments"])
        self.assertEqual([release["handle"] for release in shared["releases"]], ["myoutofcoloursceo", "ooc.ceo"])
        self.assertEqual(shared["releases"][0]["views"], 186)
        self.assertEqual(shared["releases"][0]["saves"], 2)
        self.assertIsNone(shared["releases"][0]["likes"])
        self.assertEqual(shared["releases"][1]["views"], 287)
        self.assertEqual(shared["releases"][1]["viewsAsOf"], "2026-11-20 00:00")
        self.assertEqual(shared["releases"][1]["saves"], 1)

        single = next(post for post in document["posts"] if post["title"] == "He left me.")
        release = single["releases"][0]
        self.assertEqual(release["handle"], "ooc.ceo")
        self.assertEqual(release["views"], 348)
        self.assertEqual(release["likes"], 2)
        self.assertEqual(release["comments"], 0)
        self.assertEqual(release["saves"], 9)
        self.assertEqual(release["watch"], 3.35)
        self.assertEqual(release["completion"], 0.0261)
        self.assertIsNone(release["viewsAsOf"])
        self.assertEqual(single["views"], 348)
        self.assertEqual(single["comments"], 0)

        scheduled = next(post for post in document["posts"] if post["title"] == "¥50 till payday")
        self.assertEqual(scheduled["status"], "scheduled")
        self.assertEqual(scheduled["date"], "2026-11-24")
        self.assertEqual(scheduled["videoId"], PREVIEW_ID)
        self.assertTrue(scheduled["previewReady"])
        self.assertEqual(scheduled["account"], "@myoutofcoloursceo, @ooc.ceo")
        self.assertEqual(scheduled["releases"], [])

        dumped = json.dumps(document)
        self.assertNotIn(TOKEN, dumped)
        self.assertNotIn(OTHER_TOKEN, dumped)
        self.assertNotIn("wxyz", dumped)
        self.assertNotIn(str(BRAND_TOTAL), dumped)
        self.assertNotIn(str(STALE_FOLLOWERS), dumped)
        self.assertNotIn("9999", dumped)

    def test_requests_reject_without_leaking_the_token(self):
        def urlopen(request, timeout=0):
            if TOKEN not in (request.get_header("Authorization") or ""):
                raise AssertionError("missing bearer token")
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", hdrs=None, fp=None)

        with self.assertRaises(sync_live.SyncError) as raised:
            sync_live.fetch_snapshot(TOKEN, now=NOW, urlopen=urlopen)
        self.assertIn("HTTP 401", str(raised.exception))
        self.assertNotIn(TOKEN, str(raised.exception))
        self.assertIn("refluencer.list_accounts", str(raised.exception))

    def test_bearer_prefix_in_the_env_is_not_doubled_and_the_old_second_token_is_unused(self):
        env = {"REFLUENCER_API_TOKEN": f"Bearer {TOKEN}", "REFLUENCER_OOC_API_TOKEN": OTHER_TOKEN}
        self.assertEqual(sync_live.configured_token(env), TOKEN)
        seen = []

        def urlopen(request, timeout=0):
            seen.append(request.get_header("Authorization"))
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", hdrs=None, fp=None)

        with self.assertRaises(sync_live.SyncError):
            sync_live.fetch_snapshot(sync_live.configured_token(env), now=NOW, urlopen=urlopen)
        self.assertEqual(seen, [f"Bearer {TOKEN}"])

    def test_missing_token_fails_without_reading_a_secret_value(self):
        with self.assertRaises(sync_live.SyncError) as raised:
            sync_live.configured_token({})
        self.assertNotIn("rf_", str(raised.exception))
        self.assertIn("REFLUENCER_API_TOKEN", str(raised.exception))

    def test_error_payload_hides_the_token(self):
        def urlopen(request, timeout=0):
            class Denied(Response):
                def read(self):
                    return json.dumps({"error": {"code": "forbidden", "message": TOKEN}}).encode()

            return Denied({})

        with self.assertRaises(sync_live.SyncError) as raised:
            sync_live.call_operation("refluencer.list_accounts", {}, TOKEN, urlopen=urlopen)
        self.assertIn("forbidden", str(raised.exception))
        self.assertNotIn(TOKEN, str(raised.exception))


class PostizTests(unittest.TestCase):
    def test_every_account_is_kept_when_postiz_fields_are_irregular(self):
        calls = []

        def urlopen(request, timeout=0):
            calls.append(request)
            name = urllib.parse.urlsplit(request.full_url).path.rsplit("/", 1)[-1]
            body = json.loads(request.data.decode())
            if name == "refluencer.list_accounts":
                return Response({"accounts": [
                    {"id": OOC_STALE_ID, "platform": "tiktok", "handle": "ooc.ceo", "followers": STALE_FOLLOWERS, "state": "disconnected"},
                    {"id": OOC_ID, "platform": "tiktok-business", "handle": "@ooc.ceo", "followers": None, "state": "connected"},
                    {"id": IG_ID, "platform": "instagram-standalone", "handle": "myoutofcoloursceo", "followers": None, "state": "connected"},
                    {"id": ALEX_TT_ID, "platform": "tiktok", "handle": "https://www.tiktok.com/@alex.mei1212", "followers": None, "state": "connected"},
                    {"id": ALEX_IG_ID, "platform": "Instagram", "handle": "Alex Mei @alex.mei.iamsoft", "followers": None, "state": "connected"},
                ], "keys": None})
            if name == "refluencer.read_dashboard":
                account = body.get("account")
                if account == "all":
                    raise AssertionError("all-accounts dashboard")
                if account == ALEX_TT_ID:
                    raise urllib.error.HTTPError(request.full_url, 404, "Not Found", hdrs=None, fp=None)
                values = {
                    OOC_ID: 10436,
                    IG_ID: 3,
                    ALEX_IG_ID: 8,
                }
                return Response({
                    "period": {"from": "2026-11-22", "to": TODAY},
                    "followers": {"value": values[account], "series": [values[account] - 1, values[account] - 1]},
                })
            if name == "refluencer.list_posts":
                return Response({"posts": []})
            if name == "refluencer.read_calendar":
                return Response({"items": [
                    {
                        "videoId": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                        "title": "<p>Shared reel</p>",
                        "day": "2026-11-20",
                        "time": "07:00",
                        "state": "posted",
                        "platforms": [
                            {"platform": "tiktok-business", "handle": "@ooc.ceo"},
                            {"platform": "instagram-standalone", "handle": "@myoutofcoloursceo"},
                        ],
                        "links": [
                            "https://www.tiktok.com/@ooc.ceo/video/1",
                            "https://www.instagram.com/reel/AbCdEf/",
                        ],
                        "numbers": None,
                    },
                ]})
            raise AssertionError(name)

        previews = Path(tempfile.mkdtemp())
        try:
            document = sync_live.build_live(
                sync_live.fetch_snapshot(TOKEN, now=NOW, urlopen=urlopen),
                now=NOW,
                previews_dir=previews,
            )
        finally:
            shutil.rmtree(previews)
        assert_schema(self, document)
        by_name = {account["name"]: account for account in document["accounts"]}
        self.assertEqual(list(by_name), ["alex.mei.iamsoft", "myoutofcoloursceo", "alex.mei1212", "ooc.ceo"])
        self.assertEqual(by_name["ooc.ceo"]["platform"], "tiktok")
        self.assertEqual(by_name["ooc.ceo"]["followers"], 10436)
        self.assertEqual(by_name["myoutofcoloursceo"]["platform"], "instagram")
        self.assertEqual(by_name["myoutofcoloursceo"]["followers"], 3)
        self.assertEqual(by_name["alex.mei.iamsoft"]["platform"], "instagram")
        self.assertEqual(by_name["alex.mei.iamsoft"]["followers"], 8)
        self.assertEqual(by_name["alex.mei1212"]["platform"], "tiktok")
        self.assertEqual(by_name["alex.mei1212"]["followers"], 0)
        self.assertEqual(document["total"], 10447)
        self.assertEqual(document["accountHistory"][TODAY]["ooc.ceo"], 10436)
        shared = document["posts"][0]
        self.assertEqual(shared["title"], "Shared reel")
        self.assertEqual(shared["account"], "@myoutofcoloursceo, @ooc.ceo")
        self.assertEqual(shared["platform"], "instagram, tiktok")
        self.assertEqual([release["handle"] for release in shared["releases"]], ["myoutofcoloursceo", "ooc.ceo"])
        requested = []
        for call in calls:
            body = json.loads(call.data.decode())
            if body.get("account"):
                requested.append(body["account"])
        self.assertEqual(requested, [OOC_ID, IG_ID, ALEX_TT_ID, ALEX_IG_ID])
        self.assertNotIn("all", requested)
        dumped = json.dumps(document)
        self.assertNotIn(str(STALE_FOLLOWERS), dumped)
        self.assertNotIn(TOKEN, dumped)
        self.assertEqual(sync_live._as_seconds(3.35), 3.35)
        self.assertEqual(sync_live._as_seconds(3350), 3.35)


class SourceTests(unittest.TestCase):
    def test_refresh_files_do_not_name_the_deprecated_host(self):
        paths = [
            ROOT / "scripts" / "sync_live.py",
            ROOT / "README.md",
            ROOT / ".github" / "workflows" / "refresh-live.yml",
        ]
        for path in paths:
            self.assertNotIn(DEPRECATED_HOST, path.read_text(encoding="utf-8"), path.name)


class RenderTests(unittest.TestCase):
    def test_index_renders_generated_live_json(self):
        chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable") or shutil.which("chromium") or shutil.which("chromium-browser")
        node = shutil.which("node")
        if not chrome or not node:
            self.skipTest("chrome and node are required to render the page")
        previews = Path(tempfile.mkdtemp())
        site = Path(tempfile.mkdtemp())
        handle = tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False)
        script = Path(handle.name)
        handle.close()
        try:
            (previews / f"{PREVIEW_ID}.mp4").write_bytes(b"preview")

            def urlopen(request, timeout=0):
                return Response(route(request))

            document = sync_live.build_live(
                sync_live.fetch_snapshot(TOKEN, now=NOW, urlopen=urlopen),
                now=NOW,
                previews_dir=previews,
            )
            (site / "live.json").write_text(json.dumps(document), encoding="utf-8")
            (site / "index.html").symlink_to(ROOT / "index.html")
            (site / "previews").symlink_to(previews)

            class Handler(SimpleHTTPRequestHandler):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, directory=str(site), **kwargs)

                def log_message(self, fmt, *args):
                    return

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            page = f"http://127.0.0.1:{server.server_address[1]}/index.html"
            script.write_text(_RENDER_JS, encoding="utf-8")
            try:
                result = subprocess.run(
                    [node, str(script), chrome, page],
                    check=False, capture_output=True, text=True, timeout=30,
                )
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(result.returncode, 0, result.stderr[-800:] or result.stdout[-800:])
            text = json.loads(result.stdout)["text"]
            self.assertIn("Shared reel", text)
            self.assertIn("10,439", text)
            self.assertIn("Total followers", text)
            self.assertIn("@ooc.ceo", text)
            self.assertIn("@myoutofcoloursceo", text)
            self.assertTrue("Refluencer feed" in text or "Last successful sync" in text)
            self.assertNotIn("Refresh unavailable", text)
            self.assertNotIn(TOKEN, text)
            self.assertNotIn(str(BRAND_TOTAL), text)
        finally:
            shutil.rmtree(previews, ignore_errors=True)
            shutil.rmtree(site, ignore_errors=True)
            script.unlink(missing_ok=True)


_RENDER_JS = r"""
import { spawn } from "node:child_process";
const chromeBin = process.argv[2];
const url = process.argv[3];
const port = 9300 + (process.pid % 500);
const chrome = spawn(chromeBin, [
  "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
  "--remote-debugging-port=" + port, "about:blank",
], {stdio: "ignore"});
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
try {
  let browser;
  for (let i = 0; i < 40; i++) {
    try {
      const res = await fetch("http://127.0.0.1:" + port + "/json/version");
      if (res.ok) { browser = await res.json(); break; }
    } catch { /* chrome is still starting */ }
    await sleep(100);
  }
  if (!browser) throw new Error("devtools did not start");
  const socket = new WebSocket(browser.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = () => reject(new Error("socket")); });
  let id = 0;
  const pending = new Map();
  socket.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) pending.get(msg.id)(msg);
  };
  const send = (method, params = {}, sessionId) => new Promise((resolve) => {
    const msgId = ++id;
    pending.set(msgId, resolve);
    socket.send(JSON.stringify({id: msgId, method, params, sessionId}));
  });
  const created = await send("Target.createTarget", {url});
  const attached = await send("Target.attachToTarget", {targetId: created.result.targetId, flatten: true});
  const sessionId = attached.result.sessionId;
  await send("Runtime.enable", {}, sessionId);
  let text = "";
  for (let i = 0; i < 40; i++) {
    const ev = await send("Runtime.evaluate", {
      expression: "document.body ? document.body.innerText : ''",
      returnByValue: true,
    }, sessionId);
    text = ev.result?.result?.value || "";
    if (text.includes("Shared reel") && text.includes("Total followers")) break;
    await sleep(250);
  }
  console.log(JSON.stringify({text}));
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  chrome.kill("SIGKILL");
  setTimeout(() => process.exit(process.exitCode || 0), 100);
}
"""


if __name__ == "__main__":
    unittest.main()
