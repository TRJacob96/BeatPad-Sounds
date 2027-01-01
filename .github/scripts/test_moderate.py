import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import moderate as mod  # noqa: E402


class Swearing(unittest.TestCase):
    def strong(self, text):
        return mod.find_words(text)[0]

    def test_plain_and_disguised_spellings_are_caught(self):
        for text in ("what the fuck", "FUCK", "you piece of shit", "sh1t happens", "a$$hole", "fuuuuck that",
                     "f u c k", "f.u.c.k", "what the f*** is this", "s***", "b!tch", "bullsh*t", "mother fucker", "xXfuckerXx", "urbitchyfriend"):
            with self.subTest(text):
                self.assertTrue(self.strong(text), text)

    def test_ordinary_words_are_left_alone(self):
        for text in ("Scunthorpe", "a classic assassin class", "peacock cocktail Hancock", "Dickens", "the title",
                     "a raccoon", "niggle", "spice", "pass the passage", "bass drum", "Ding dong", "Essex", "cumin",
                     "analysis", "grape", "hello there", "Air horn"):
            with self.subTest(text):
                self.assertEqual(self.strong(text), [], text)

    def test_mild_words_are_only_mild(self):
        strong, mild = mod.find_words("oh damn, what the hell is this crap")
        self.assertEqual(strong, [])
        self.assertIn("damn", mild)
        self.assertIn("crap", mild)

    def test_words_are_starred_out_when_shown(self):
        self.assertEqual(mod.find_swearing("well fuck that"), ["f***"])
        self.assertEqual(mod.mask("Well, Fuck that. It is a nice day."), "Well, F*** that. It is a nice day.")
        self.assertEqual(mod.mask("nothing to hide"), "nothing to hide")

    def test_whisper_notes_are_dropped(self):
        self.assertEqual(mod.clean_transcript("[BLANK_AUDIO]"), "")
        self.assertEqual(mod.clean_transcript("*laughing*"), "")
        self.assertEqual(mod.clean_transcript("(upbeat music) ok then"), "ok then")
        self.assertEqual(mod.clean_transcript("What the f*** is this s***, you a******?"),
                         "What the f*** is this s***, you a******?")
        self.assertEqual(mod.clean_transcript("..."), "")


class Verdicts(unittest.TestCase):
    def judge(self, tags=(), transcript="", name="Boom", author="Sam"):
        return mod.judge(name, author, transcript, list(tags))

    def kinds(self, report):
        return [f["kind"] for f in report["flags"]]

    def test_a_plain_sound_is_clean(self):
        r = self.judge([("Whoosh, swoosh, swish", 1.0), ("Sound effect", 0.4)])
        self.assertEqual((r["verdict"], r["flags"]), ("clean", []))
        self.assertEqual(r["top"], ["Whoosh, swoosh, swish 100%", "Sound effect 40%"])

    def test_swearing_in_speech_flags_it_and_masks_the_word(self):
        r = self.judge([("Speech", 0.99)], "what the fuck")
        self.assertEqual(r["verdict"], "flagged")
        self.assertIn("swearing", self.kinds(r))
        self.assertNotIn("fuck", str(r))
        self.assertIn("f***", r["heard"])

    def test_swearing_in_the_name_or_author_flags_it(self):
        self.assertEqual(self.judge(name="Big shit")["verdict"], "flagged")
        self.assertEqual(self.judge(author="xXfuckerXx")["verdict"], "flagged")
        self.assertNotIn("shit", str(self.judge(name="Big shit")))

    def test_mild_language_is_only_a_note(self):
        r = self.judge([("Speech", 0.9)], "oh damn it")
        self.assertEqual(r["verdict"], "review")
        self.assertEqual(sorted(self.kinds(r)), ["language", "speech"])

    def test_distress_sounds_flag_at_their_thresholds(self):
        self.assertEqual(self.judge([("Screaming", 0.29)])["verdict"], "clean")
        self.assertEqual(self.judge([("Screaming", 0.31)])["verdict"], "flagged")
        self.assertEqual(self.judge([("Crying, sobbing", 0.44)])["verdict"], "clean")
        r = self.judge([("Baby cry, infant cry", 0.91), ("Crying, sobbing", 0.66)])
        self.assertEqual(r["verdict"], "flagged")
        self.assertEqual(self.kinds(r), ["disturbing"], "overlapping labels become one flag")
        self.assertIn("baby cry (91%)", r["flags"][0]["detail"])

    def test_gunfire_is_a_heads_up_not_a_flag(self):
        r = self.judge([("Gunshot, gunfire", 0.8)])
        self.assertEqual((r["verdict"], self.kinds(r)), ("review", ["violent"]))

    def test_talking_is_noted_so_the_owner_listens(self):
        r = self.judge([("Speech", 0.95)], "hello everyone")
        self.assertEqual(r["verdict"], "review")
        self.assertIn("hello everyone", r["flags"][0]["detail"])
        r = self.judge([("Singing", 0.6)])
        self.assertEqual(r["verdict"], "review")
        self.assertIn("couldn't make out", r["flags"][0]["detail"])

    def test_whisper_hallucinations_are_ignored(self):
        self.assertEqual(self.judge([("Siren", 0.9)], "*Ding*")["verdict"], "clean")

    def test_a_report_is_small_enough_for_the_inbox(self):
        r = self.judge([("Speech", 0.9)] * 3, "word " * 200)
        self.assertLessEqual(len(r["heard"]), 300)
        self.assertLessEqual(len(r["top"]), 5)


MODELS = os.environ.get("MODEL_DIR")


@unittest.skipUnless(MODELS and os.path.isdir(os.path.join(MODELS, "sherpa-onnx-whisper-base.en")),
                     "set MODEL_DIR to a folder holding the two models to run the real listening test")
class RealModels(unittest.TestCase):
    """Runs the actual models on the clips that ship with them."""

    @classmethod
    def setUpClass(cls):
        cls.listener = mod.Listener(MODELS)
        cls.clips = os.path.join(MODELS, "sherpa-onnx-zipformer-small-audio-tagging-2024-04-15", "test_wavs")

    def test_a_crying_baby_is_flagged(self):
        r = self.listener.check(os.path.join(self.clips, "6.wav"), "Clip", "Sam")
        self.assertEqual(r["verdict"], "flagged", r)

    def test_laughter_a_siren_and_a_pig_are_clean(self):
        for n in ("4.wav", "8.wav", "13.wav"):
            r = self.listener.check(os.path.join(self.clips, n), "Clip", "Sam")
            self.assertEqual(r["verdict"], "clean", (n, r))

    def test_speech_is_read_and_swearing_is_caught(self):
        speech = os.path.join(MODELS, "sherpa-onnx-whisper-base.en", "test_wavs", "0.wav")
        r = self.listener.check(speech, "Talk", "Sam")
        self.assertEqual(r["verdict"], "review", r)
        self.assertTrue(r["heard"])
        swear = os.environ.get("SWEAR_CLIP")
        if swear:
            self.assertEqual(self.listener.check(swear, "Talk", "Sam")["verdict"], "flagged")


if __name__ == "__main__":
    unittest.main()
