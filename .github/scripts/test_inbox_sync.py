import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import inbox_sync as sync  # noqa: E402
from test_sounds_lib import sine_wav  # noqa: E402


class FakeInbox:
    """Behaves like the Worker, in memory."""

    def __init__(self):
        self.records = {}
        self.files = {}
        self.calls = []

    def add(self, id, wav, sound="Air horn", author="Sam", category="FX", status="pending"):
        self.records[id] = {"id": id, "sound": sound, "author": author, "category": category, "status": status, "report": None}
        self.files[id] = wav

    def items(self):
        return [{"id": r["id"], "status": r["status"], "verdict": (r["report"] or {}).get("verdict")} for r in self.records.values()]

    def call(self, method, path, data=None, raw=False):
        assert method == "GET" and path.startswith("/api/item/")
        return {"item": self.records[path.rsplit("/", 1)[1]]}

    def file(self, id):
        return self.files[id]

    def report(self, id, report):
        self.records[id]["report"] = report
        self.calls.append(("report", id))

    def decide(self, id, action):
        self.records[id]["status"] = {"approve": "approved", "reject": "rejected"}[action]
        self.calls.append((action, id))

    def published(self, id, entry):
        self.records[id]["status"] = "published"
        self.records[id]["entry"] = entry
        self.calls.append(("published", id))


class FakeListener:
    def __init__(self, verdict="clean"):
        self.verdict = verdict
        self.heard = []

    def check(self, path, name, author):
        self.heard.append((name, author, os.path.getsize(path)))
        return {"verdict": self.verdict, "flags": [], "heard": "", "top": ["Sound effect 40%"]}


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.remote = os.path.join(t, "remote.git")
        self.root = os.path.join(t, "work")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "clone", "-q", self.remote, self.root], check=True, capture_output=True)
        git(self.root, "config", "user.name", "test")
        git(self.root, "config", "user.email", "test@example.com")
        with open(os.path.join(self.root, "index.json"), "w") as f:
            json.dump({"name": "T", "version": 1, "sounds": []}, f)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "start")
        git(self.root, "push", "-q", "-u", "origin", "HEAD:main")
        self.inbox = FakeInbox()

    def tearDown(self):
        self.tmp.cleanup()

    def go(self, listener, push=True):
        return sync.run(self.inbox, self.root, "unused", push, make_listener=lambda d: listener)

    def index(self):
        with open(os.path.join(self.root, "index.json")) as f:
            return json.load(f)["sounds"]


class Checking(Base):
    def test_a_waiting_sound_is_converted_listened_to_and_reported(self):
        self.inbox.add("aaa111", sine_wav(1.2, 22050))
        listener = FakeListener("clean")
        self.assertEqual(self.go(listener), 0)
        report = self.inbox.records["aaa111"]["report"]
        self.assertEqual(report["verdict"], "clean")
        self.assertAlmostEqual(report["seconds"], 1.2, delta=0.1)
        self.assertEqual(listener.heard[0][:2], ("Air horn", "Sam"))

    def test_a_checked_sound_is_not_checked_again(self):
        self.inbox.add("aaa111", sine_wav(1.0))
        listener = FakeListener()
        self.go(listener)
        self.go(listener)
        self.assertEqual(len(listener.heard), 1)
        self.assertEqual(self.inbox.calls.count(("report", "aaa111")), 1)

    def test_a_sound_that_cant_be_used_gets_an_unusable_report_and_no_listening(self):
        self.inbox.add("long01", sine_wav(40, 8000))
        self.inbox.add("text01", b"this is plain text pretending to be a sound file, long enough")
        self.inbox.add("quiet1", sine_wav(1.0, 8000, 1, amp=0))
        listener = FakeListener()
        self.go(listener)
        self.assertEqual(listener.heard, [])
        reports = {k: v["report"] for k, v in self.inbox.records.items()}
        self.assertTrue(all(r["verdict"] == "unusable" for r in reports.values()))
        self.assertIn("30 seconds", reports["long01"]["reason"])
        self.assertIn("silent", reports["quiet1"]["reason"])

    def test_without_the_models_the_owner_is_told_to_listen_themselves(self):
        self.inbox.add("aaa111", sine_wav(1.0))
        self.go(None)
        report = self.inbox.records["aaa111"]["report"]
        self.assertEqual(report["verdict"], "review")
        self.assertEqual(report["flags"][0]["kind"], "unchecked")

    def test_one_bad_item_does_not_stop_the_rest(self):
        self.inbox.add("aaa111", sine_wav(1.0))
        self.inbox.add("bbb222", sine_wav(1.0))
        del self.inbox.files["aaa111"]  # reading it will fail
        self.go(FakeListener())
        self.assertIsNone(self.inbox.records["aaa111"]["report"])
        self.assertEqual(self.inbox.records["bbb222"]["report"]["verdict"], "clean")


class Publishing(Base):
    def test_an_approved_sound_is_saved_listed_pushed_and_then_marked_published(self):
        self.inbox.add("mycabs6mf16cce15", sine_wav(1.0), status="approved")
        self.assertEqual(self.go(FakeListener()), 0)
        entry = self.index()[0]
        self.assertEqual(entry["id"], "air-horn-6cce15")
        self.assertEqual(entry["file"], "sounds/%s.wav" % entry["id"])
        self.assertEqual(self.inbox.records["mycabs6mf16cce15"]["status"], "published")
        self.assertEqual(self.inbox.records["mycabs6mf16cce15"]["entry"], entry["id"])
        # it really reached the remote
        check = os.path.join(self.tmp.name, "check")
        subprocess.run(["git", "clone", "-q", self.remote, check], check=True, capture_output=True)
        self.assertTrue(os.path.exists(os.path.join(check, entry["file"])))
        with open(os.path.join(check, "index.json")) as f:
            self.assertEqual(json.load(f)["sounds"][0]["name"], "Air horn")

    def test_nothing_is_marked_published_if_the_push_fails_and_the_next_run_finishes_the_job(self):
        self.inbox.add("aaa111", sine_wav(1.0), status="approved")
        git(self.root, "remote", "set-url", "origin", os.path.join(self.tmp.name, "nowhere.git"))
        self.assertEqual(self.go(FakeListener()), 1)
        self.assertEqual(self.inbox.records["aaa111"]["status"], "approved")
        git(self.root, "remote", "set-url", "origin", self.remote)
        self.assertEqual(self.go(FakeListener()), 0)
        self.assertEqual(self.inbox.records["aaa111"]["status"], "published")
        self.assertEqual(len(self.index()), 1, "still listed once")

    def test_an_approved_sound_that_turns_out_broken_is_rejected_not_retried_forever(self):
        self.inbox.add("aaa111", b"definitely not audio, just some words that are long enough", status="approved")
        self.go(FakeListener())
        self.assertEqual(self.inbox.records["aaa111"]["status"], "rejected")
        self.assertEqual(self.index(), [])

    def test_two_sounds_with_the_same_name_get_different_ids(self):
        self.inbox.add("t1aaaaaa111111", sine_wav(0.5), status="approved")
        self.inbox.add("t2bbbbbb222222", sine_wav(0.6), status="approved")
        self.go(FakeListener())
        ids = [s["id"] for s in self.index()]
        self.assertEqual(len(set(ids)), 2)

    def test_idle_means_nothing_happens(self):
        self.inbox.add("aaa111", sine_wav(1.0), status="rejected")
        self.assertEqual(self.go(FakeListener()), 0)
        self.assertEqual(self.inbox.calls, [])
        self.assertEqual(git(self.root, "log", "--oneline").count("\n"), 0)


class Rules(unittest.TestCase):
    def test_what_counts_as_work(self):
        self.assertTrue(sync.needs_check({"status": "pending", "verdict": None}))
        self.assertFalse(sync.needs_check({"status": "pending", "verdict": "clean"}))
        self.assertFalse(sync.needs_check({"status": "rejected", "verdict": None}))
        self.assertTrue(sync.needs_publishing({"status": "approved"}))
        self.assertFalse(sync.needs_publishing({"status": "published"}))

    def test_the_inbox_address_must_be_https_unless_it_is_this_machine(self):
        sync.Inbox("https://inbox.example.workers.dev", "k")
        sync.Inbox("http://127.0.0.1:8787", "k")
        with self.assertRaises(SystemExit):
            sync.Inbox("http://inbox.example.workers.dev", "k")
        with self.assertRaises(SystemExit):
            sync.Inbox("", "k")


if __name__ == "__main__":
    unittest.main()
