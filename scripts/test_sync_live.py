#!/usr/bin/env python3
"""Fixture tests for the Refluencer live.json sync.

The assertions follow the document index.html already reads: timestamp shape,
account rows, per-account follower history, campaign posts, and release metrics.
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
PREVIEW_ID = "196fc66c-3469-5d04-8d5f-b2bcfe9addde"
TOKEN = "rf_test_token_should_never_leak"
OTHER_TOKEN = "rf_ooc_token_should_never_leak"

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


def named(handle, platform, account_id=""):
    prefix = {"tiktok": "TikTok", "instagram": "Instagram"}.get(platform, platform)
    return {"id": account_id, "platform": platform, "name": f"{prefix} @{handle}"}


def alex_snapshot():
    return {
        "bootstrap": {"today": "2026-11-23", "settings": {"tz": "Asia/Shanghai", "accounts": [
            named("alex.mei1212", "tiktok", "tt-alex"),
            named("alex.mei.iamsoft", "instagram", "ig-alex"),
        ]}},
        "metrics": {
            "fetchedAt": 1795418760000,
            "followerSeries": [
                {"date": "2026-11-16", "followers": 8},
                {"date": "2026-11-22", "followers": 10},
                {"date": "2026-11-23", "followers": 12},
            ],
            "posts": [
                {
                    "key": "caption-only",
                    "title": "Shared reel",
                    "date": "2026-11-20",
                    "time": "12:00",
                    "url": "https://www.tiktok.com/@alex.mei1212/video/111",
                    "views": 133,
                    "likes": 4,
                    "comments": 1,
                    "saves": 0,
                    "follows": 2,
                    "watch": 3350,
                    "completionRate": 2.61,
                    "retentionCurve": {"0": 1, "1": 0.5},
                },
                {
                    "key": "same-video",
                    "title": "A caption that is not the campaign title",
                    "date": "2026-11-23",
                    "time": "17:00",
                    "url": "https://www.tiktok.com/@alex.mei1212/video/222?utm_source=x",
                    "views": 10,
                    "likes": 1,
                    "comments": 0,
                    "watch": 3.5,
                    "follows": 1,
                },
            ],
        },
        "videos": {"videos": [
            {
                "id": 7,
                "title": "Shared reel",
                "date": "2026-11-23",
                "time": "17:00",
                "post": "scheduled",
                "accounts": [named("alex.mei1212", "tiktok"), named("alex.mei.iamsoft", "instagram")],
                "postUrl": "https://www.tiktok.com/@alex.mei1212/video/222",
                "stats": {"views": 1, "likes": None},
                "vs": [{"src": f"/media/{PREVIEW_ID}/preview.mp4"}],
            },
            {
                "id": 8,
                "title": "Still a draft",
                "date": "2026-11-24",
                "time": "09:00",
                "post": "planned",
                "accounts": [named("alex.mei1212", "tiktok")],
            },
        ]},
    }


def ooc_snapshot():
    return {
        "bootstrap": {"settings": {"accounts": [
            named("ooc.ceo", "tiktok", "tt-ooc"),
            named("myoutofcoloursceo", "instagram", "ig-ooc"),
        ]}},
        "metrics": {
            "fetchedAt": "2026-11-23T07:26:00Z",
            "followers": 105,
            "followerSeries": [
                {"date": "2026-11-22", "followers": 100},
                {"date": "2026-11-23", "followers": 105},
            ],
            "posts": [{
                "key": "ooc-only",
                "title": "He left me.",
                "date": "2026-11-13",
                "time": "15:00",
                "url": "https://www.tiktok.com/@ooc.ceo/video/7707547731115511047",
                "views": 348,
                "likes": 2,
                "comments": 0,
                "saves": 0,
                "watch": 3.35,
                "completion": 0.0261,
            }],
        },
        "videos": {"videos": [{
            "id": 9,
            "title": "Shared reel",
            "date": "2026-11-23",
            "time": "17:00",
            "post": "posted",
            "accounts": [named("ooc.ceo", "tiktok"), named("myoutofcoloursceo", "instagram")],
            "postUrl": "https://www.instagram.com/reel/Df1BjutjDB_/",
            "stats": {"views": 186, "likes": 5, "comments": 1, "saves": 2, "watch": 4200, "completion": 0.12},
            "vs": [{"src": "/media/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/preview.mp4"}],
        }]},
    }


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


class SchemaTests(unittest.TestCase):
    def test_published_live_json_matches_the_page_schema(self):
        document = json.loads((ROOT / "live.json").read_text(encoding="utf-8"))
        assert_schema(self, document)
        names = [account["name"] for account in document["accounts"]]
        self.assertEqual(names, ["alex.mei1212", "ooc.ceo", "alex.mei.iamsoft", "myoutofcoloursceo"])
        self.assertEqual(document["history"]["2026-11-23"], document["total"])


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.previews = Path(tempfile.mkdtemp())
        (self.previews / f"{PREVIEW_ID}.mp4").write_bytes(b"preview")

    def tearDown(self):
        shutil.rmtree(self.previews)

    def build(self, snapshots):
        return sync_live.build_live(snapshots, now=NOW, previews_dir=self.previews)

    def test_two_workspaces_merge_without_double_counting(self):
        document = self.build([alex_snapshot(), ooc_snapshot()])
        assert_schema(self, document)
        self.assertEqual(document["updated"], "2026-11-23T15:26+08:00")
        self.assertEqual([account["name"] for account in document["accounts"]], [
            "alex.mei.iamsoft", "myoutofcoloursceo", "alex.mei1212", "ooc.ceo",
        ])
        by_name = {account["name"]: account for account in document["accounts"]}
        self.assertEqual(by_name["alex.mei1212"]["followers"], 12)
        self.assertEqual(by_name["alex.mei1212"]["growth"], 2)
        self.assertEqual(by_name["alex.mei1212"]["netPeriods"], {"7": 4})
        self.assertEqual(by_name["alex.mei1212"]["platform"], "tiktok")
        self.assertEqual(by_name["ooc.ceo"]["followers"], 105)
        self.assertEqual(by_name["ooc.ceo"]["growth"], 5)
        self.assertEqual(by_name["alex.mei.iamsoft"]["followers"], 0)
        self.assertEqual(by_name["myoutofcoloursceo"]["followers"], 0)
        self.assertEqual(by_name["alex.mei.iamsoft"]["netPeriods"], {})
        self.assertEqual(by_name["myoutofcoloursceo"]["growth"], 0)
        self.assertEqual(document["total"], 117)
        self.assertEqual(document["growth"], 7)
        self.assertEqual(document["history"]["2026-11-16"], 8)
        self.assertEqual(document["history"]["2026-11-22"], 110)
        self.assertEqual(document["history"]["2026-11-23"], 117)
        self.assertEqual(document["accountHistory"]["2026-11-22"], {"alex.mei1212": 10, "ooc.ceo": 100})
        self.assertNotIn("Still a draft", [post["title"] for post in document["posts"]])

        shared = next(post for post in document["posts"] if post["title"] == "Shared reel" and post["date"] == "2026-11-23")
        self.assertEqual(shared["status"], "posted")
        self.assertEqual(shared["videoId"], PREVIEW_ID)
        self.assertTrue(shared["previewReady"])
        self.assertEqual(shared["account"], "@alex.mei.iamsoft, @myoutofcoloursceo, @alex.mei1212, @ooc.ceo")
        self.assertEqual(shared["platform"], "instagram, tiktok")
        self.assertEqual(shared["views"], 196)
        self.assertEqual(shared["comments"], 1)
        handles = [release["handle"] for release in shared["releases"]]
        self.assertEqual(handles, ["myoutofcoloursceo", "alex.mei1212"])
        alex = shared["releases"][1]
        self.assertEqual(alex["url"], "https://www.tiktok.com/@alex.mei1212/video/222?utm_source=x")
        self.assertEqual(alex["views"], 10)
        self.assertEqual(alex["newFollowers"], 1)
        self.assertEqual(alex["watch"], 3.5)
        instagram = shared["releases"][0]
        self.assertEqual(instagram["views"], 186)
        self.assertEqual(instagram["watch"], 4.2)
        self.assertEqual(instagram["completion"], 0.12)
        self.assertEqual(instagram["likes"], 5)
        self.assertTrue(instagram["url"].startswith("https://www.instagram.com/reel/"))

        caption = next(post for post in document["posts"] if post["date"] == "2026-11-20")
        release = caption["releases"][0]
        self.assertEqual(release["watch"], 3.35)
        self.assertEqual(release["completion"], 0.0261)
        self.assertEqual(release["newFollowers"], 2)
        self.assertEqual(release["retention"], [1, 0.5])
        self.assertFalse(caption["previewReady"])
        dumped = json.dumps(document)
        self.assertNotIn(TOKEN, dumped)
        self.assertNotIn(OTHER_TOKEN, dumped)

    def test_same_account_in_both_workspaces_is_not_summed(self):
        first = ooc_snapshot()
        second = ooc_snapshot()
        second["metrics"]["followerSeries"] = [
            {"date": "2026-11-22", "followers": 1000},
            {"date": "2026-11-23", "followers": 1000},
        ]
        document = self.build([first, second])
        ooc = next(account for account in document["accounts"] if account["name"] == "ooc.ceo")
        self.assertEqual(ooc["followers"], 105)
        self.assertEqual(document["total"], 105)

    def test_summed_series_is_not_copied_onto_every_tiktok_account(self):
        snapshot = {
            "bootstrap": {"settings": {"accounts": [
                named("ooc.ceo", "tiktok", "a"),
                named("alex.mei1212", "tiktok", "b"),
                named("myoutofcoloursceo", "instagram", "c"),
            ]}},
            "metrics": {"followerSeries": [
                {"date": "2026-11-22", "followers": 100},
                {"date": "2026-11-23", "followers": 110},
            ], "posts": []},
            "videos": {"videos": []},
        }
        document = self.build([snapshot])
        followers = {account["name"]: account["followers"] for account in document["accounts"]}
        self.assertEqual(followers, {"ooc.ceo": 0, "alex.mei1212": 0, "myoutofcoloursceo": 0})
        self.assertEqual(document["total"], 110)
        self.assertEqual(document["growth"], 10)
        self.assertEqual(document["accountHistory"]["2026-11-23"], {})

    def test_labeled_series_keeps_instagram_separate_from_tiktok(self):
        snapshot = alex_snapshot()
        snapshot["metrics"]["followerSeries"] = [
            {"date": "2026-11-23", "followers": 4, "handle": "alex.mei.iamsoft", "platform": "instagram"},
            {"date": "2026-11-22", "followers": 9, "username": "alex.mei1212"},
            {"date": "2026-11-23", "followers": 11, "accountId": "tt-alex"},
        ]
        document = self.build([snapshot])
        by_name = {account["name"]: account for account in document["accounts"]}
        self.assertEqual(by_name["alex.mei.iamsoft"]["followers"], 4)
        self.assertEqual(by_name["alex.mei1212"]["followers"], 11)
        self.assertEqual(document["total"], 15)

    def test_external_post_does_not_fan_out_to_every_account(self):
        snapshot = ooc_snapshot()
        snapshot["videos"]["videos"] = [{
            "id": "ext-1",
            "title": "Imported from TikTok",
            "date": "2026-11-21",
            "time": "07:03",
            "post": "posted",
            "external": True,
            "accounts": None,
            "postUrl": "https://www.tiktok.com/@ooc.ceo/video/999",
            "stats": {"views": 40, "likes": 1, "comments": 0},
        }]
        document = self.build([snapshot])
        post = next(item for item in document["posts"] if item["title"] == "Imported from TikTok")
        self.assertEqual(post["account"], "@ooc.ceo")
        self.assertEqual([release["handle"] for release in post["releases"]], ["ooc.ceo"])
        self.assertEqual(post["views"], 40)


class FetchTests(unittest.TestCase):
    def test_requests_have_no_date_query_and_errors_hide_the_token(self):
        seen = []

        def urlopen(request, timeout=0):
            seen.append(request)
            auth = request.get_header("Authorization")
            if TOKEN not in (auth or ""):
                raise AssertionError("missing bearer token")
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", hdrs=None, fp=None)

        with self.assertRaises(sync_live.SyncError) as raised:
            sync_live.fetch_workspace(TOKEN, urlopen=urlopen)
        self.assertIn("HTTP 401", str(raised.exception))
        self.assertNotIn(TOKEN, str(raised.exception))
        self.assertEqual(len(seen), 1)
        parts = urllib.parse.urlsplit(seen[0].full_url)
        self.assertEqual(parts.path, "/api/bootstrap")
        self.assertEqual(parts.query, "")
        self.assertNotIn(TOKEN, seen[0].full_url)

    def test_empty_secondary_token_is_ignored_and_both_workspaces_are_read(self):
        calls = []

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def read(self):
                return json.dumps(self.payload).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        payloads = {
            "/api/bootstrap": {"settings": {"accounts": []}},
            "/api/metrics": {"posts": [], "followerSeries": []},
            "/api/videos": {"videos": []},
        }

        def urlopen(request, timeout=0):
            calls.append((request.full_url, request.get_header("Authorization")))
            path = urllib.parse.urlsplit(request.full_url).path
            return Response(payloads[path])

        env = {"REFLUENCER_API_TOKEN": TOKEN, "REFLUENCER_OOC_API_TOKEN": "  "}
        self.assertEqual(sync_live.configured_tokens(env), [TOKEN])
        self.assertEqual(sync_live.configured_tokens({"REFLUENCER_OOC_API_TOKEN": OTHER_TOKEN}), [OTHER_TOKEN])
        env["REFLUENCER_OOC_API_TOKEN"] = OTHER_TOKEN
        snapshots = sync_live.fetch_workspaces(sync_live.configured_tokens(env), urlopen=urlopen)
        self.assertEqual(len(snapshots), 2)
        self.assertEqual([auth for _url, auth in calls], [f"Bearer {TOKEN}"] * 3 + [f"Bearer {OTHER_TOKEN}"] * 3)
        self.assertTrue(all(urllib.parse.urlsplit(url).query == "" for url, _auth in calls))
        self.assertEqual([urllib.parse.urlsplit(url).path for url, _auth in calls], ["/api/bootstrap", "/api/metrics", "/api/videos"] * 2)

    def test_missing_tokens_fail_without_reading_a_secret_value(self):
        with self.assertRaises(sync_live.SyncError) as raised:
            sync_live.configured_tokens({})
        self.assertNotIn("rf_", str(raised.exception))


class RenderTests(unittest.TestCase):
    def test_index_renders_generated_live_json(self):
        chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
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
            document = sync_live.build_live(
                [alex_snapshot(), ooc_snapshot()],
                now=datetime.now(timezone.utc),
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
            self.assertIn("117\nTotal followers", text)
            self.assertIn("Refluencer feed", text)
            self.assertIn("@alex.mei1212", text)
            self.assertIn("@ooc.ceo", text)
            self.assertIn("@myoutofcoloursceo", text)
            self.assertIn("@alex.mei.iamsoft", text)
            self.assertNotIn("Refresh unavailable", text)
            self.assertNotIn(TOKEN, text)
            self.assertNotIn(OTHER_TOKEN, text)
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
