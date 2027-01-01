"""Listens to a submitted sound and says whether the owner should look at it twice.

Two small open models do the listening, both run on the GitHub runner, nothing is sent anywhere:
  * Whisper (speech to text) writes down anything that is said.
  * A sound tagger (trained on AudioSet) says what the sound is: crying, screaming, gunfire...

judge() turns what they heard, plus the sound's name, into a report. It never publishes or
rejects anything. The owner always decides, the report is only there to help.
"""
import csv
import os
import re
import wave

# ---------------------------------------------------------------- what counts as a problem

# Human distress sounds: flagged as disturbing when the tagger is at least this sure.
DISTURBING = {
    "Screaming": 0.30,
    "Crying, sobbing": 0.45,
    "Baby cry, infant cry": 0.45,
    "Whimper": 0.50,
    "Wail, moan": 0.50,
    "Groan": 0.55,
    "Battle cry": 0.50,
}
# Gunfire is often fine in a soundboard, so it is a heads-up, not a flag.
VIOLENT = {
    "Gunshot, gunfire": 0.50,
    "Machine gun": 0.50,
    "Fusillade": 0.50,
    "Artillery fire": 0.50,
}
SPEECH = ("Speech", "Male speech, man speaking", "Female speech, woman speaking",
          "Child speech, kid speaking", "Conversation", "Narration, monologue", "Shout", "Yell",
          "Children shouting", "Singing", "Rapping")
SPEECH_AT = 0.40

# Strong words and slurs: a flag. Spelled out in full so 'f***' from a censoring speech model can be matched.
STRONG = set("""
fuck fucks fucked fucker fuckers fucking fuckin fuckup fuckface fuckhead fuckwit motherfucker motherfuckers
motherfucking mofo mothafucka mutherfucker clusterfuck
shit shits shitty shite shitting shithead shitface shitshow bullshit horseshit dipshit dumbshit batshit
bitch bitches bitchy bitching asshole assholes arsehole arseholes dickhead jackass dumbass
cunt cunts bastard bastards whore whores slut sluts slutty twat twats wank wanker wankers prick pricks
nigger niggers nigga niggas faggot faggots fag fags retard retarded retards spic spics chink chinks
kike kikes paki gook gooks wetback tranny dyke coon coons rapist
""".split())

# Roots strong enough to count even when tucked inside a longer word, like a gamertag (xXfuckerXx).
# Short words like 'ass' or 'cock' are not here, because of class, assassin and peacock.
ROOTS = ("fuck", "shit", "bitch", "nigger", "nigga", "faggot", "whore", "asshole")

# Mild words: a note, because plenty of people say these.
MILD = set("""
damn damned goddamn goddamned goddam crap piss pissed pissing ass arse dick cock tit tits boob boobs
sex sexy porn horny wtf stfu screw screwed bloody
""".split())

_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})


def _spellings(token):
    """The ways one word might be spelled: as written, and with stretched letters squeezed back."""
    yield token
    yield re.sub(r"(.)\1{2,}", r"\1", token)
    yield re.sub(r"(.)\1+", r"\1", token)


def _tokens(text):
    text = (text or "").lower()
    # 'f u c k' / 'f.u.c.k' / 'f-u-c-k': join single letters that were spread out
    text = re.sub(r"\b(?:[a-z][ .\-_]){2,}[a-z]\b", lambda m: re.sub(r"[ .\-_]", "", m.group(0)), text)
    return re.findall(r"[a-z0-9@$!*]+", text)


def _match(token, words, roots=()):
    """True if the token is one of the words, allowing leetspeak, stretched letters and f*** style stars."""
    plain = token.translate(_LEET)
    if roots and any(root in v for v in _spellings(plain) for root in roots):
        return True
    if "*" in plain:
        if len(plain) < 3 or plain.strip("*") == "":
            return False
        pattern = re.compile("^" + re.escape(plain).replace(r"\*", ".") + "$")
        return any(len(w) == len(plain) and w[0] == plain[0] and pattern.match(w) for w in words)
    return any(v in words for v in _spellings(plain))


def _masked(token):
    return token[0] + "*" * (len(token) - 1)


def find_words(text):
    """Returns (strong, mild): the bad words found, each starred out like 'f***' so it is safe to show."""
    strong, mild = [], []
    for token in _tokens(text):
        if _match(token, STRONG, ROOTS):
            if _masked(token) not in strong:
                strong.append(_masked(token))
        elif _match(token, MILD):
            if token not in mild:
                mild.append(token)
    return strong, mild


def find_swearing(text):
    return find_words(text)[0]


def clean_transcript(text):
    """Whisper writes [BLANK_AUDIO], (music) and *ding* for things that are not speech. Drop those."""
    text = re.sub(r"[\[\(][^\]\)]{0,40}[\]\)]", " ", text or "")
    # *laughing* and *Ding*, but not the stars inside f***
    text = re.sub(r"(?<![A-Za-z0-9*])\*[A-Za-z][A-Za-z ]{0,29}\*(?![A-Za-z0-9*])", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if re.search(r"[A-Za-z]{2}", text) else ""


def mask(text):
    """The transcript with strong swear words starred out, for showing to the owner."""
    def star(m):
        w = m.group(0)
        return _masked(w) if _match(w.lower(), STRONG, ROOTS) else w
    return re.sub(r"[A-Za-z0-9@$!]+", star, text or "")


# ---------------------------------------------------------------- the verdict

def judge(name, author, transcript, tags):
    """tags is a list of (label, probability). Returns the report dict."""
    transcript = clean_transcript(transcript)
    prob = {label: p for label, p in tags}
    flags = []

    mild_all = []
    for where, text in (("in what is said", transcript), ("in the sound's name", name), ("in the name given", author)):
        strong, mild = find_words(text)
        if strong:
            flags.append({"kind": "swearing", "level": "bad", "detail": "Swearing %s: %s" % (where, ", ".join(strong))})
        mild_all += [w for w in mild if w not in mild_all]
    if mild_all:
        flags.append({"kind": "language", "level": "note", "detail": "Mild language: %s" % ", ".join(mild_all)})

    def heard(table):
        hits = [(label, prob[label]) for label, floor in table.items() if prob.get(label, 0) >= floor]
        hits.sort(key=lambda h: -h[1])
        return ", ".join("%s (%d%%)" % (label.split(",")[0].lower(), round(p * 100)) for label, p in hits)

    distress = heard(DISTURBING)
    if distress:
        flags.append({"kind": "disturbing", "level": "bad", "detail": "Sounds like " + distress})
    gunfire = heard(VIOLENT)
    if gunfire:
        flags.append({"kind": "violent", "level": "note", "detail": "Sounds like " + gunfire})

    talking = max((prob.get(s, 0) for s in SPEECH), default=0)
    if talking >= SPEECH_AT or len(transcript.split()) >= 2:
        said = mask(transcript)
        flags.append({"kind": "speech", "level": "note",
                      "detail": "Has talking or singing" + (": \u201c%s\u201d" % said[:160] if said else " (couldn't make out words)")})

    verdict = "flagged" if any(f["level"] == "bad" for f in flags) else ("review" if flags else "clean")
    top = ["%s %d%%" % (label, round(p * 100)) for label, p in sorted(tags, key=lambda t: -t[1]) if p >= 0.10][:5]
    return {"verdict": verdict, "flags": flags, "heard": mask(transcript)[:300], "top": top}


# ---------------------------------------------------------------- the listening

def read_wav(path):
    """Returns (float samples in -1..1 as a list-like numpy array, sample rate), mixed down to mono."""
    import numpy as np
    with wave.open(path) as w:
        channels, rate = w.getnchannels(), w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data[: len(data) // channels * channels].reshape(-1, channels).mean(axis=1)
    return data, rate


class Listener:
    """Loads the two models once and listens to any number of sounds."""

    def __init__(self, model_dir, whisper="sherpa-onnx-whisper-base.en", tagger="sherpa-onnx-zipformer-small-audio-tagging-2024-04-15",
                 threads=2):
        import sherpa_onnx
        w = os.path.join(model_dir, whisper)
        stem = whisper.replace("sherpa-onnx-whisper-", "")
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_whisper(
            encoder=os.path.join(w, stem + "-encoder.int8.onnx"),
            decoder=os.path.join(w, stem + "-decoder.int8.onnx"),
            tokens=os.path.join(w, stem + "-tokens.txt"),
            language="en", task="transcribe", num_threads=threads)
        t = os.path.join(model_dir, tagger)
        self.tagger = sherpa_onnx.AudioTagging(sherpa_onnx.AudioTaggingConfig(
            model=sherpa_onnx.AudioTaggingModelConfig(
                zipformer=sherpa_onnx.OfflineZipformerAudioTaggingModelConfig(model=os.path.join(t, "model.int8.onnx")),
                num_threads=threads, provider="cpu"),
            labels=os.path.join(t, "class_labels_indices.csv"), top_k=30))
        with open(os.path.join(t, "class_labels_indices.csv"), encoding="utf-8") as f:
            self.labels = [row["display_name"] for row in csv.DictReader(f)]

    def listen(self, wav_path):
        """Returns (transcript, [(label, probability), ...])."""
        samples, rate = read_wav(wav_path)
        stream = self.tagger.create_stream()
        stream.accept_waveform(sample_rate=rate, waveform=samples)
        tags = [(e.name, float(e.prob)) for e in self.tagger.compute(stream)]
        stream = self.recognizer.create_stream()
        stream.accept_waveform(rate, samples)
        self.recognizer.decode_stream(stream)
        return stream.result.text.strip(), tags

    def check(self, wav_path, name="", author=""):
        transcript, tags = self.listen(wav_path)
        return judge(name, author, transcript, tags)
