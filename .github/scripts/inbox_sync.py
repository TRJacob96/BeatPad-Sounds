#!/usr/bin/env python3
"""Looks after the inbox. Run on a schedule by .github/workflows/inbox.yml.

  1. Every waiting sound that hasn't been looked at gets checked (it is turned into a wav, then
     listened to by the computer check) and the report is sent to the inbox for the owner to read.
  2. Every sound the owner approved is saved into sounds/, listed in index.json and pushed.
     Only then is the inbox told it is published, so nothing is lost if the push fails.

  --look   only print "work" or "idle" (needs no models, no pip installs) so idle runs stay cheap.

Environment: INBOX_URL, ADMIN_KEY   (REPO_DIR, MODEL_DIR, PUSH=0 are optional)
The logs of a public repo are public, so this prints ids and verdicts only, never names or words.
"""
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sounds_lib  # noqa: E402

MAX_PER_RUN = 25


class Inbox:
    def __init__(self, base, key):
        parts = urllib.parse.urlparse(base)
        local = parts.hostname in ("127.0.0.1", "localhost")
        if parts.scheme != "https" and not (local and parts.scheme == "http"):
            raise SystemExit("INBOX_URL must be an https address.")
        self.base = base.rstrip("/")
        self.key = key

    def call(self, method, path, data=None, raw=False):
        body = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(self.base + path, data=body, method=method, headers={
            "Authorization": "Bearer " + self.key, "Content-Type": "application/json", "User-Agent": "beatpad-sync"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                payload = r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError("inbox %s %s answered %d" % (method, path.split("/")[1:3], e.code))
        return payload if raw else json.loads(payload)

    def items(self):
        return self.call("GET", "/api/items")["items"]

    def file(self, id):
        return self.call("GET", "/api/file/" + id, raw=True)

    def report(self, id, report):
        self.call("POST", "/api/report", {"id": id, "report": report})

    def decide(self, id, action):
        self.call("POST", "/api/decide", {"id": id, "action": action})

    def published(self, id, entry):
        self.call("POST", "/api/published", {"id": id, "entry": entry})


def needs_check(item):
    return item["status"] == "pending" and not item.get("verdict")


def needs_publishing(item):
    return item["status"] == "approved"


def check_one(inbox, item, listener):
    """Converts and listens to one waiting sound, and sends the report."""
    full = inbox.call("GET", "/api/item/" + item["id"])["item"]
    try:
        wav, seconds = sounds_lib.to_wav(inbox.file(item["id"]))
    except sounds_lib.Rejected as e:
        report = {"verdict": "unusable", "reason": str(e), "flags": [], "heard": "", "top": []}
    else:
        if listener is None:
            report = {"verdict": "review", "seconds": seconds, "heard": "", "top": [], "flags": [
                {"kind": "unchecked", "level": "note", "detail": "The computer check didn't run. Listen to this one yourself."}]}
        else:
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "sound.wav")
                with open(path, "wb") as f:
                    f.write(wav)
                report = listener.check(path, full["sound"], full["author"])
            report["seconds"] = seconds
    inbox.report(item["id"], report)
    return report["verdict"]


def publish_one(inbox, item, root):
    """Saves one approved sound into the repo folder. Returns the catalog id, or None if it can't be used."""
    full = inbox.call("GET", "/api/item/" + item["id"])["item"]
    entry_id = "%s-%s" % (sounds_lib.slug(full["sound"]), item["id"][-6:])
    try:
        sounds_lib.publish_sound(root, entry_id, full["sound"], full["author"], full["category"], inbox.file(item["id"]))
    except sounds_lib.Rejected as e:
        print("  %s can't be published (%s). Rejecting it." % (item["id"], e))
        inbox.decide(item["id"], "reject")
        return None
    return entry_id


def git(root, *args, check=True):
    return subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True, check=check)


def push(root):
    """Commits whatever changed in sounds/ and index.json and pushes it. Returns True if something was pushed."""
    git(root, "add", "index.json", "sounds")
    if git(root, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return True  # nothing new (it was published on an earlier run that didn't finish)
    git(root, "commit", "-q", "-m", "Add approved community sounds")
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    for attempt in range(3):
        pulled = git(root, "pull", "--rebase", "-q", "origin", branch, check=False)
        pushed = git(root, "push", "-q", "origin", "HEAD:" + branch, check=False) if pulled.returncode == 0 else pulled
        if pushed.returncode == 0:
            return True
        print("  push attempt %d failed: %s" % (attempt + 1, pushed.stderr.strip()[-200:]))
    return False


def load_listener(model_dir):
    try:
        import moderate
        return moderate.Listener(model_dir)
    except Exception as e:  # models missing, package missing...
        print("The computer check couldn't start: %s" % type(e).__name__)
        return None


def run(inbox, root, model_dir, do_push=True, make_listener=load_listener):
    items = inbox.items()
    to_check = [i for i in items if needs_check(i)][:MAX_PER_RUN]
    to_publish = [i for i in items if needs_publishing(i)][:MAX_PER_RUN]
    print("%d waiting to be checked, %d approved to publish" % (len(to_check), len(to_publish)))

    if to_check:
        listener = make_listener(model_dir)
        for item in to_check:
            try:
                print("  checked %s: %s" % (item["id"], check_one(inbox, item, listener)))
            except Exception as e:
                print("  couldn't check %s: %s" % (item["id"], e))

    done = []
    for item in to_publish:
        try:
            entry = publish_one(inbox, item, root)
        except Exception as e:
            print("  couldn't publish %s: %s" % (item["id"], e))
            continue
        if entry:
            done.append((item["id"], entry))
    if done:
        if do_push and not push(root):
            print("Pushing failed, so nothing is marked as published. It will be tried again next run.")
            return 1
        for id, entry in done:
            inbox.published(id, entry)
            print("  published %s" % id)
    return 0


def main():
    inbox = Inbox(os.environ.get("INBOX_URL", ""), os.environ.get("ADMIN_KEY", ""))
    if "--look" in sys.argv:
        items = inbox.items()
        print("work" if any(needs_check(i) or needs_publishing(i) for i in items) else "idle")
        return 0
    root = os.environ.get("REPO_DIR", ".")
    return run(inbox, root, os.environ.get("MODEL_DIR", "models"), os.environ.get("PUSH", "1") != "0")


if __name__ == "__main__":
    sys.exit(main())
