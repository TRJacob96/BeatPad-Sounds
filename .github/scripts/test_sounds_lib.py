"""Run all script tests with:  python3 -m unittest discover -s .github/scripts -v   (needs ffmpeg)"""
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sounds_lib as sl  # noqa: E402


def sine_wav(seconds=1.0, rate=22050, channels=1, amp=12000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(seconds * rate)):
            frames += struct.pack("<h", int(amp * math.sin(2 * math.pi * 440 * i / rate))) * channels
        w.writeframes(bytes(frames))
    return buf.getvalue()


def ffmpeg_encode(wav, fmt):
    with tempfile.TemporaryDirectory() as t:
        src, dst = os.path.join(t, "a.wav"), os.path.join(t, "a." + fmt)
        with open(src, "wb") as f:
            f.write(wav)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, dst], check=True)
        with open(dst, "rb") as f:
            return f.read()


class Converting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        with open(os.path.join(self.root, "index.json"), "w") as f:
            json.dump({"name": "T", "version": 1, "sounds": []}, f)

    def tearDown(self):
        self.tmp.cleanup()

    def index(self):
        with open(os.path.join(self.root, "index.json")) as f:
            return json.load(f)["sounds"]

    def add(self, data, entry_id="horn-1", name="Air horn", author="Sam", category="FX"):
        return sl.publish_sound(self.root, entry_id, name, author, category, data)

    def test_wav_is_published_and_listed(self):
        entry, fresh = self.add(sine_wav(1.0, 22050, 1))
        self.assertTrue(fresh)
        self.assertEqual(entry["file"], "sounds/horn-1.wav")
        self.assertEqual((entry["name"], entry["author"], entry["category"]), ("Air horn", "Sam", "FX"))
        self.assertAlmostEqual(entry["seconds"], 1.0, delta=0.1)
        path = os.path.join(self.root, entry["file"])
        self.assertEqual(os.path.getsize(path), entry["bytes"])
        with wave.open(path) as w:
            self.assertEqual((w.getnchannels(), w.getframerate(), w.getsampwidth()), (1, 22050, 2))
        self.assertEqual([s["id"] for s in self.index()], ["horn-1"])

    def test_stereo_is_kept_and_the_rate_is_capped(self):
        entry, _ = self.add(sine_wav(0.5, 48000, 2))
        with wave.open(os.path.join(self.root, entry["file"])) as w:
            self.assertEqual((w.getnchannels(), w.getframerate()), (2, 44100))

    def test_mp3_and_ogg(self):
        wav = sine_wav(1.5, 44100, 1)
        for n, fmt in enumerate(("mp3", "ogg")):
            with self.subTest(fmt):
                entry, fresh = self.add(ffmpeg_encode(wav, fmt), entry_id="s-%d" % n)
                self.assertTrue(fresh)
                self.assertAlmostEqual(entry["seconds"], 1.5, delta=0.2)

    def test_too_long(self):
        with self.assertRaises(sl.Rejected) as cm:
            self.add(sine_wav(35, 8000))
        self.assertIn("30 seconds", str(cm.exception))
        self.assertEqual(self.index(), [])

    def test_not_audio(self):
        for data in (b"just some text, not a sound at all, but long enough", b"PK\x03\x04zipfilesarenotacceptedanymore",
                     b"RIFF\x00\x00\x00\x00WAVEgarbagegarbagegarbage"):
            with self.assertRaises(sl.Rejected):
                self.add(data)

    def test_silent(self):
        with self.assertRaises(sl.Rejected) as cm:
            self.add(sine_wav(1.0, 8000, 1, amp=0))
        self.assertIn("silent", str(cm.exception))

    def test_listing_twice_changes_nothing(self):
        wav = sine_wav(0.5, 8000)
        self.add(wav)
        _, fresh = self.add(wav)
        self.assertFalse(fresh)
        self.assertEqual(len(self.index()), 1)

    def test_odd_input_is_cleaned(self):
        entry, _ = self.add(sine_wav(0.4, 8000), name="Zap <script>", author="<b>Eve</b>", category="Hacking")
        self.assertNotIn("<", entry["name"] + entry["author"])
        self.assertEqual(entry["category"], "Other")
        with self.assertRaises(sl.Rejected):
            self.add(sine_wav(0.4, 8000), entry_id="x", name="  <> ")

    def test_text_helpers(self):
        self.assertEqual(sl.clean_text("  <img src=x onerror=alert(1)>Bob\n\t`x` ", 40), "img src=x onerror=alert(1)Bob x")
        self.assertEqual(sl.clean_text("a\x00b\x07c", 10), "a b c")
        self.assertEqual(len(sl.clean_text("x" * 100, 40)), 40)
        self.assertEqual(sl.slug("Air Horn!! (loud)"), "air-horn-loud")
        self.assertEqual(sl.slug("!!!"), "sound")
        self.assertLessEqual(len(sl.slug("a" * 80)), 24)

    def test_sniffing(self):
        self.assertEqual(sl.sniff(sine_wav(0.1)), "wav")
        self.assertEqual(sl.sniff(ffmpeg_encode(sine_wav(0.3), "ogg")), "ogg")
        self.assertEqual(sl.sniff(ffmpeg_encode(sine_wav(0.3), "mp3")), "mp3")
        self.assertIsNone(sl.sniff(b"hello world, this is text"))


if __name__ == "__main__":
    unittest.main()
