"""Signed GitHub PR notifications to Swarm MIX. See GITHUB.md."""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import suppress

from aiohttp import web

from .mix import connect


def notification(event, data, repo):
    """Link to the public PR without quoting user-supplied prose."""
    if data["repository"]["full_name"] != repo or data["repository"]["private"] is not False:
        return None
    action = data["action"]
    anchor = ""
    if event == "issue_comment":
        pr = data["issue"]
        if action != "created" or "pull_request" not in pr:
            return None
        verb = "commented on"
        anchor = "#issuecomment-" + number(data["comment"]["id"])
    else:
        pr = data["pull_request"]
        if event == "pull_request":
            verb = {"opened": "opened", "reopened": "reopened", "synchronize": "pushed to",
                    "closed": "merged" if pr.get("merged") else "closed"}.get(action)
            if not verb:
                return None
        elif event == "pull_request_review_comment" and action == "created":
            verb = "commented inline on"
            anchor = "#discussion_r" + number(data["comment"]["id"])
        elif event == "pull_request_review" and action == "submitted":
            review = data["review"]
            verb = {"approved": "approved", "changes_requested": "requested changes on"}.get(
                review["state"].lower(), "reviewed")
            anchor = "#pullrequestreview-" + number(review["id"])
        else:
            return None
    actor = data["sender"]["login"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}(?:\[bot\])?", actor):
        raise ValueError("invalid login")
    n = number(pr["number"])
    return f"GitHub · {actor} {verb} {repo}#{n} https://github.com/{repo}/pull/{n}{anchor}"


def number(value):
    if type(value) is not int or value <= 0:
        raise ValueError("invalid number")
    return str(value)


async def deliver(db, send, wake):
    while True:
        wake.clear()
        row = db.execute("SELECT id,body FROM deliveries WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
        if row is None:
            await wake.wait()
            continue
        key, body = row
        # Once sending begins a disconnect can mean the echo alone was lost.
        with db:
            db.execute("UPDATE deliveries SET state='uncertain' WHERE id=?", (key,))
        try:
            await send(body)
        except Exception as exc:
            logging.error("Check delivery %s before retrying (%s)", key, type(exc).__name__)
        else:
            with db:
                db.execute("UPDATE deliveries SET state='sent',body=NULL WHERE id=?", (key,))


def application(secret, repo, path, send):
    if len(secret) < 32 or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError("supply a strong secret and one owner/repo")
    app = web.Application(client_max_size=8 * 1024 * 1024)
    wake = asyncio.Event()

    async def worker(app):
        nonlocal db
        db = sqlite3.connect(path)
        db.execute("""CREATE TABLE IF NOT EXISTS deliveries(
            id TEXT PRIMARY KEY, digest TEXT UNIQUE, body TEXT, state TEXT, created INTEGER)""")
        task = asyncio.create_task(deliver(db, send, wake))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            db.close()

    db = None

    async def hook(request):
        raw = await request.read()
        expected = b"sha256=" + hmac.digest(secret, raw, "sha256").hex().encode()
        if not hmac.compare_digest(expected, request.headers.get("X-Hub-Signature-256", "").encode()):
            raise web.HTTPForbidden()
        key = request.headers.get("X-GitHub-Delivery", "")
        if not re.fullmatch(r"[a-fA-F0-9-]{1,64}", key):
            raise web.HTTPBadRequest()
        event = request.headers.get("X-GitHub-Event")
        if event not in {"pull_request", "pull_request_review", "pull_request_review_comment",
                         "issue_comment"}:
            return web.Response(status=204)
        try:
            body = notification(event, json.loads(raw), repo)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise web.HTTPBadRequest() from None
        if not body:
            return web.Response(status=204)
        with db:
            now = int(time.time())
            db.execute("DELETE FROM deliveries WHERE state='sent' AND created<?", (now - 30*86400,))
            added = db.execute("INSERT OR IGNORE INTO deliveries VALUES (?,?,?,'queued',?)",
                               (key, hashlib.sha256(raw).hexdigest(), body, now)).rowcount
        wake.set()
        return web.Response(status=202 if added else 204)

    app.cleanup_ctx.append(worker)
    app.router.add_post("/hooks/kilo/github", hook)
    return app


def main():
    async def send(body):
        async with connect(os.environ["KILO_JID"], os.environ["KILO_PASSWORD"],
                           resource="kilo-github") as client:
            await client.send("general", body)

    app = application(os.environ["KILO_WEBHOOK_SECRET"].encode(), os.environ["KILO_REPO"],
                      "deliveries.sqlite3", send)
    web.run_app(app, host="127.0.0.1", port=18764, access_log=None)


if __name__ == "__main__":
    main()
