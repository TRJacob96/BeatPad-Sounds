"""Run with:  python3 -m unittest discover -s .github/scripts -v   (needs ffmpeg and PyYAML)"""
import io
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import process_submission as ps  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))


def sine_wav(seconds=1.0, rate=22050, channels=1, amp=12000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        n = int(seconds * rate)
        frames = bytearray()
        for i in range(n):
            v = int(amp * math.sin(2 * math.pi * 440 * i / rate))
            frames += struct.pack("<h", v) * channels
        w.writeframes(bytes(frames))
    return buf.getvalue()


def read(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


def ffmpeg_encode(wav, fmt):
    with tempfile.TemporaryDirectory() as t:
        src = os.path.join(t, "a.wav")
        dst = os.path.join(t, "a." + fmt)
        with open(src, "wb") as f:
            f.write(wav)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, dst], check=True)
        return read(dst, "rb")


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def body(author="Sam", sound="Airhorn", category="FX", file="https://github.com/user-attachments/files/1/horn.zip"):
    return ("### Your name\n\n%s\n\n### Sound name\n\n%s\n\n### Category\n\n%s\n\n"
            "### Your sound file\n\n[horn.zip](%s)\n\n### Before you send\n\n- [X] mine\n- [X] clean\n- [X] ok\n"
            % (author, sound, category, file))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        with open(os.path.join(self.root, "index.json"), "w") as f:
            json.dump({"name": "T", "version": 1, "sounds": []}, f)

    def tearDown(self):
        self.tmp.cleanup()

    def run_publish(self, data, issue_body=None, number=12):
        issue = {"number": number, "body": issue_body or body()}
        return ps.publish(issue, self.root, fetch=lambda url: data)

    def index(self):
        return json.loads(read(os.path.join(self.root, "index.json")))["sounds"]


class Reading(unittest.TestCase):
    def test_form_answers(self):
        a = ps.parse_form(body())
        self.assertEqual(a["Your name"], "Sam")
        self.assertEqual(a["Sound name"], "Airhorn")
        self.assertEqual(a["Category"], "FX")
        self.assertIn("user-attachments", a["Your sound file"])

    def test_no_response_is_empty(self):
        a = ps.parse_form("### Your name\n\n_No response_\n\n### Sound name\n\nX")
        self.assertEqual(a["Your name"], "")
        self.assertEqual(a["Sound name"], "X")

    def test_attachment_links(self):
        self.assertEqual(ps.find_attachment("see [a](https://github.com/user-attachments/files/9/a%20b.zip) ok"),
                         "https://github.com/user-attachments/files/9/a%20b.zip")
        self.assertEqual(ps.find_attachment("https://github.com/user-attachments/assets/aaaa-bbbb"),
                         "https://github.com/user-attachments/assets/aaaa-bbbb")
        self.assertIsNone(ps.find_attachment("https://evil.example/user-attachments/files/1/a.zip"))
        self.assertIsNone(ps.find_attachment("https://github.com/someone/repo/raw/main/a.zip"))
        self.assertIsNone(ps.find_attachment(""))

    def test_only_github_hosts_are_followed(self):
        self.assertTrue(ps.allowed_start("https://github.com/user-attachments/files/1/a.zip"))
        self.assertFalse(ps.allowed_start("http://github.com/user-attachments/files/1/a.zip"))
        self.assertFalse(ps.allowed_start("https://github.com/other/x"))
        self.assertFalse(ps.allowed_start("https://example.com/user-attachments/files/1/a.zip"))
        self.assertTrue(ps.allowed_hop("https://objects.githubusercontent.com/x"))
        self.assertTrue(ps.allowed_hop("https://release-assets.githubusercontent.com/x"))
        self.assertFalse(ps.allowed_hop("https://githubusercontent.com.evil.com/x"))
        self.assertFalse(ps.allowed_hop("https://evilgithubusercontent.com/x"))
        self.assertFalse(ps.allowed_hop("http://objects.githubusercontent.com/x"))
        with self.assertRaises(ps.Rejected):
            ps.download("https://example.com/user-attachments/files/1/a.zip")

    def test_text_cleanup(self):
        self.assertEqual(ps.clean_text("  <img src=x onerror=alert(1)>Bob\n\t`x` ", 40), "img src=x onerror=alert(1)Bob x")
        self.assertEqual(ps.clean_text("a\x00b\x07c", 10), "a b c")
        self.assertEqual(len(ps.clean_text("x" * 100, 40)), 40)
        self.assertEqual(ps.slug("Air Horn!! (loud)"), "air-horn-loud")
        self.assertEqual(ps.slug("!!!"), "sound")
        self.assertLessEqual(len(ps.slug("a" * 80)), 24)


class Publishing(Base):
    def test_wav_zip_is_published(self):
        data = make_zip({"__MACOSX/._horn.wav": b"junk", "horn.wav": sine_wav(1.0, 22050, 1)})
        entry, fresh = self.run_publish(data)
        self.assertTrue(fresh)
        self.assertEqual(entry["id"], "airhorn-12")
        self.assertEqual(entry["file"], "sounds/airhorn-12.wav")
        self.assertEqual(entry["author"], "Sam")
        self.assertEqual(entry["category"], "FX")
        self.assertAlmostEqual(entry["seconds"], 1.0, delta=0.1)
        path = os.path.join(self.root, entry["file"])
        self.assertEqual(os.path.getsize(path), entry["bytes"])
        with wave.open(path) as w:
            self.assertEqual((w.getnchannels(), w.getframerate(), w.getsampwidth()), (1, 22050, 2))
        self.assertEqual([s["id"] for s in self.index()], ["airhorn-12"])

    def test_plain_wav_stereo_is_kept_and_rate_is_capped(self):
        entry, _ = self.run_publish(sine_wav(0.5, 48000, 2))
        with wave.open(os.path.join(self.root, entry["file"])) as w:
            self.assertEqual((w.getnchannels(), w.getframerate()), (2, 44100))

    def test_mp3_and_ogg(self):
        wav = sine_wav(1.5, 44100, 1)
        for fmt in ("mp3", "ogg"):
            with self.subTest(fmt):
                entry, fresh = self.run_publish(ffmpeg_encode(wav, fmt), number=20 if fmt == "mp3" else 21)
                self.assertTrue(fresh)
                self.assertAlmostEqual(entry["seconds"], 1.5, delta=0.2)

    def test_too_long(self):
        with self.assertRaises(ps.Rejected) as cm:
            self.run_publish(sine_wav(35, 8000))
        self.assertIn("30 seconds", str(cm.exception))
        self.assertEqual(self.index(), [])

    def test_not_audio(self):
        with self.assertRaises(ps.Rejected):
            self.run_publish(b"just some text, not a sound at all, but long enough")
        with self.assertRaises(ps.Rejected):
            self.run_publish(make_zip({"notes.txt": b"hello"}))
        with self.assertRaises(ps.Rejected):
            self.run_publish(b"RIFF\x00\x00\x00\x00WAVEgarbagegarbagegarbage")

    def test_silent(self):
        with self.assertRaises(ps.Rejected) as cm:
            self.run_publish(sine_wav(1.0, 8000, 1, amp=0))
        self.assertIn("silent", str(cm.exception))

    def test_zip_bomb_is_not_unpacked(self):
        data = make_zip({"big.wav": b"\x00" * (25 * 1024 * 1024)})
        self.assertLess(len(data), 200 * 1024)
        with self.assertRaises(ps.Rejected):
            self.run_publish(data)

    def test_same_issue_twice_changes_nothing(self):
        wav = sine_wav(0.5, 8000)
        self.run_publish(wav)
        entry, fresh = self.run_publish(wav)
        self.assertFalse(fresh)
        self.assertEqual(len(self.index()), 1)

    def test_odd_input_is_cleaned(self):
        b = body(author="<b>Eve</b>\n\n### Sound name", sound="Zap <script>", category="Hacking")
        entry, _ = self.run_publish(sine_wav(0.4, 8000), issue_body=b)
        self.assertNotIn("<", entry["name"] + entry["author"])
        self.assertEqual(entry["category"], "Community")

    def test_not_a_sound_issue(self):
        with self.assertRaises(ps.Rejected):
            ps.publish({"number": 5, "body": "My headset won't turn on"}, self.root, fetch=lambda u: b"")
        with self.assertRaises(ps.Rejected):
            ps.publish({"number": 5, "body": body(file="nothing attached")}, self.root, fetch=lambda u: b"")

    def test_main_writes_reply_and_status(self):
        event = os.path.join(self.root, "event.json")
        with open(event, "w") as f:
            json.dump({"issue": {"number": 3, "body": body(file="none")}}, f)
        reply = os.path.join(self.root, "reply.md")
        env = dict(os.environ, GITHUB_EVENT_PATH=event, REPO_DIR=self.root, REPLY_FILE=reply)
        r = subprocess.run([sys.executable, os.path.join(HERE, "process_submission.py")], env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("couldn't add", read(reply))


class Wiring(unittest.TestCase):
    """The script, the form and the workflows have to agree with each other."""

    def load(self, rel):
        import yaml
        return yaml.safe_load(read(os.path.join(REPO, rel)))

    def test_form_matches_script(self):
        form = self.load(".github/ISSUE_TEMPLATE/submit-sound.yml")
        fields = {b["id"]: b for b in form["body"] if "id" in b}
        self.assertEqual(fields["author"]["attributes"]["label"], ps.L_AUTHOR)
        self.assertEqual(fields["sound_name"]["attributes"]["label"], ps.L_SOUND)
        self.assertEqual(fields["category"]["attributes"]["label"], ps.L_CATEGORY)
        self.assertEqual(fields["file"]["attributes"]["label"], ps.L_FILE)
        self.assertEqual(fields["category"]["attributes"]["options"], ps.CATEGORIES)
        self.assertTrue(all(o.get("required") for o in fields["rules"]["attributes"]["options"]))

    def test_workflow_only_trusts_the_owner(self):
        wf = self.load(".github/workflows/sounds.yml")
        for name in ("publish", "reject"):
            cond = wf["jobs"][name]["if"]
            self.assertIn("github.event.sender.login == github.repository_owner", cond)
        self.assertIn("'approved'", wf["jobs"]["publish"]["if"])
        self.assertIn("'rejected'", wf["jobs"]["reject"]["if"])

    def test_workflow_never_puts_issue_text_in_a_shell(self):
        text = read(os.path.join(REPO, ".github/workflows/sounds.yml"))
        for risky in ("issue.title", "issue.body", "comment.body", "head_ref"):
            self.assertNotIn(risky, text)

    def test_job_level_env_only_uses_contexts_github_allows_there(self):
        # GitHub refuses the whole file if a job-level env reads the runner context
        wf = self.load(".github/workflows/sounds.yml")
        for name, job in wf["jobs"].items():
            for key, value in job.get("env", {}).items():
                self.assertNotIn("runner.", str(value), "%s env %s" % (name, key))
        setup = wf["jobs"]["publish"]["steps"][0]["run"]
        self.assertIn("REPLY_FILE=", setup)
        self.assertIn("GITHUB_ENV", setup)

    def test_catalog_in_template_is_valid(self):
        index = json.loads(read(os.path.join(REPO, "index.json")))
        for s in index["sounds"]:
            self.assertTrue(os.path.exists(os.path.join(REPO, s["file"])), s["file"])


if __name__ == "__main__":
    unittest.main()
