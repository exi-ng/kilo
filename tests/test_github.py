"""Signed webhook requests against a local HTTP server and fake MIX sender."""

import asyncio
from contextlib import asynccontextmanager, closing
import sqlite3
import hmac
import json
import tempfile
import unittest
from pathlib import Path

try:
    from aiohttp.test_utils import TestClient, TestServer
except ModuleNotFoundError:
    raise unittest.SkipTest("install aiohttp for webhook tests")

from kilo.github import application, notification

SECRET = b"x" * 32
REPO = "example/project"


def payload():
    return {"action": "opened", "repository": {"full_name": REPO, "private": False},
            "sender": {"login": "octocat"}, "pull_request": {"number": 9, "title": "ignore me"}}


class Events(unittest.TestCase):
    def test_actions(self):
        data = payload()
        for action, verb in [("opened", "opened"), ("synchronize", "pushed to"),
                             ("closed", "closed"), ("reopened", "reopened")]:
            data["action"] = action
            self.assertIn(verb, notification("pull_request", data, REPO))
        data["pull_request"]["merged"] = True
        data["action"] = "closed"
        self.assertIn("merged", notification("pull_request", data, REPO))
        data.update(action="submitted", review={"id": 5, "state": "approved"})
        self.assertIn("approved", notification("pull_request_review", data, REPO))
        data.update(action="created", issue={"number": 9}, comment={"id": 12})
        self.assertIsNone(notification("issue_comment", data, REPO))
        data["issue"]["pull_request"] = {}
        self.assertTrue(notification("issue_comment", data, REPO).endswith("#issuecomment-12"))
        self.assertTrue(notification("pull_request_review_comment", data, REPO).endswith("#discussion_r12"))


class Bridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "queue.sqlite"
        self.sent = asyncio.Queue()
        self.failure = None
        self.attempted = asyncio.Event()
        self.lock = None
        await self.start()

    @asynccontextmanager
    async def session(self):
        self.attempted.set()
        if self.failure == "login":
            raise ConnectionRefusedError
        yield self
        if self.failure == "close":
            raise ConnectionResetError

    async def send(self, channel, body):
        self.assertEqual(channel, "general")
        if self.lock:
            self.lock.execute("BEGIN IMMEDIATE")
        await self.sent.put(body)
        if self.failure == "echo":
            raise TimeoutError

    async def start(self):
        app = application(SECRET, REPO, self.path, self.session, retry_delay=0.03)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, data, key="abc", event="pull_request", secret=SECRET):
        body = json.dumps(data).encode()
        headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": key,
                   "X-Hub-Signature-256": "sha256=" + hmac.digest(secret, body, "sha256").hex()}
        async with self.client.post("/hooks/kilo/github", headers=headers, data=body) as response:
            return response.status

    async def test_duplicate_after_restart(self):
        data = payload()
        self.assertEqual(await self.post(data), 202)
        self.assertEqual(await asyncio.wait_for(self.sent.get(), 2),
                         "GitHub · octocat opened example/project#9 https://github.com/example/project/pull/9")
        await self.client.close()
        await self.start()
        self.assertEqual(await self.post(data, key="def"), 204)
        data["action"] = "closed"
        self.assertEqual(await self.post(data), 204)
        self.assertTrue(self.sent.empty())

    def state(self, key="abc"):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT state FROM deliveries WHERE id=?", (key,)).fetchone()[0]

    async def test_login_retries(self):
        self.failure = "login"
        with self.assertLogs(level="WARNING"):
            self.assertEqual(await self.post(payload()), 202)
            await asyncio.wait_for(self.attempted.wait(), 2)
            self.assertEqual(self.state(), "queued")
            self.failure = None
            await asyncio.wait_for(self.sent.get(), 2)
        self.assertEqual(self.state(), "sent")

    async def test_restart_before_submission(self):
        self.failure = "login"
        with self.assertLogs(level="WARNING"):
            await self.post(payload())
            await asyncio.wait_for(self.attempted.wait(), 2)
            await self.client.close()
        self.failure = None
        await self.start()
        await asyncio.wait_for(self.sent.get(), 2)
        self.assertEqual(self.state(), "sent")

    async def test_lost_echo_is_not_retried(self):
        self.failure = "echo"
        with self.assertLogs(level="ERROR"):
            await self.post(payload())
            await asyncio.wait_for(self.sent.get(), 2)
        await self.client.close()
        self.failure = None
        await self.start()
        self.assertEqual(await self.post(payload()), 204)
        await self.post(dict(payload(), action="closed"), key="def")
        self.assertIn("closed", await asyncio.wait_for(self.sent.get(), 2))
        self.assertEqual(self.state(), "uncertain")

    async def test_locked_database_after_echo(self):
        with closing(sqlite3.connect(self.path)) as lock, self.assertLogs(level="WARNING") as logs:
            self.lock = lock
            await self.post(payload())
            await asyncio.wait_for(self.sent.get(), 2)
            self.assertEqual(self.state(), "uncertain")
            self.lock = None
            lock.rollback()
            await self.post(dict(payload(), action="closed"), key="def")
            self.assertIn("closed", await asyncio.wait_for(self.sent.get(), 2))
            self.assertEqual(self.state(), "sent")
            self.assertEqual(self.state("def"), "sent")
            self.assertTrue(any("OperationalError" in line for line in logs.output))

    async def test_disconnect_after_echo(self):
        self.failure = "close"
        with self.assertLogs(level="WARNING"):
            await self.post(payload())
            await asyncio.wait_for(self.sent.get(), 2)
            async with asyncio.timeout(2):
                while self.state() != "sent":
                    await asyncio.sleep(0.01)
        self.assertTrue(self.sent.empty())

    async def test_filters(self):
        data = payload()
        self.assertEqual(await self.post(data, secret=b"wrong"), 403)
        self.assertEqual(await self.post({}, event="ping"), 204)
        self.assertEqual(await self.post({}), 400)
        data["repository"]["private"] = True
        self.assertEqual(await self.post(data), 204)
        data["repository"].update(private=False, full_name="other/project")
        self.assertEqual(await self.post(data), 204)
        self.assertTrue(self.sent.empty())
