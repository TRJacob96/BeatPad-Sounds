#!/usr/bin/env python3
"""Publishes one approved sound-submission issue.

Reads the issue from the GitHub event file, downloads the attached sound, turns it into a
plain WAV the app can read, saves it in sounds/ and adds it to index.json.

Exit code 0: published. 2: the submission can't be used (the reason is in the reply file).
Any other code is a real error.
"""
import array
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import wave
import zipfile

MAX_DOWNLOAD = 10 * 1024 * 1024        # what we will fetch from GitHub
MAX_UNZIPPED = 20 * 1024 * 1024        # biggest file we will take out of a zip
MAX_WAV = 8 * 1024 * 1024              # same cap the app puts on a download
MAX_SECONDS = 30
MAX_SOUNDS = 500                       # the app reads at most this many

CATEGORIES = ["Drums", "Bass", "FX", "Fun", "Nature", "Voice", "Music", "Alerts", "Other"]

# These must match the labels in .github/ISSUE_TEMPLATE/submit-sound.yml (a test checks it).
L_AUTHOR = "Your name"
L_SOUND = "Sound name"
L_CATEGORY = "Category"
L_FILE = "Your sound file"

AUDIO_EXT = (".wav", ".mp3", ".ogg", ".oga", ".m4a", ".aac", ".flac", ".opus")


class Rejected(Exception):
    """The submission can't be published. The message is shown to the person who sent it."""


# ---------------------------------------------------------------- reading the issue

def parse_form(body):
    """Issue forms write each answer under a '### Label' heading."""
    parts = re.split(r"^### +(.+?)[ \t]*$", body or "", flags=re.M)
    answers = {}
    for i in range(1, len(parts) - 1, 2):
        value = parts[i + 1].strip()
        answers[parts[i].strip()] = "" if value == "_No response_" else value
    return answers


def clean_text(text, limit):
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text or "")
    text = re.sub(r"[<>`]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].strip()


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:24].strip("-")
    return s or "sound"


ATTACHMENT = re.compile(r"https://github\.com/user-attachments/(?:files|assets)/[A-Za-z0-9._~%/-]+")


def find_attachment(text):
    m = ATTACHMENT.search(text or "")
    return m.group(0) if m else None


# ---------------------------------------------------------------- downloading

def allowed_start(url):
    p = urllib.parse.urlparse(url)
    return p.scheme == "https" and p.hostname == "github.com" and p.path.startswith("/user-attachments/")


def allowed_hop(url):
    p = urllib.parse.urlparse(url)
    host = p.hostname or ""
    return p.scheme == "https" and (host == "github.com" or host.endswith(".githubusercontent.com"))


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_hop(newurl):
            raise Rejected("The attachment link points somewhere other than GitHub.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, limit=MAX_DOWNLOAD):
    if not allowed_start(url):
        raise Rejected("The sound has to be attached to the issue itself.")
    opener = urllib.request.build_opener(_Redirects)
    req = urllib.request.Request(url, headers={"User-Agent": "beatpad-community"})
    try:
        with opener.open(req, timeout=60) as r:
            data = r.read(limit + 1)
    except Rejected:
        raise
    except Exception as e:
        raise Rejected("Couldn't download the attached file (%s)." % e)
    if len(data) > limit:
        raise Rejected("The attached file is bigger than %d MB." % (limit // (1024 * 1024)))
    return data


# ---------------------------------------------------------------- turning it into a WAV

def sniff(data):
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:3] == b"ID3" or (len(data) > 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "mp3"
    if data[4:8] == b"ftyp":
        return "m4a"
    if data[:4] == b"PK\x03\x04":
        return "zip"
    return None


def audio_from_zip(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise Rejected("That zip file couldn't be opened.")
    infos = [i for i in zf.infolist()[:50] if not i.is_dir()]
    for info in infos:
        name = info.filename
        base = os.path.basename(name)
        if name.startswith("__MACOSX/") or base.startswith("."):
            continue
        if not base.lower().endswith(AUDIO_EXT):
            continue
        if info.file_size > MAX_UNZIPPED:
            raise Rejected("The sound inside the zip is too big.")
        with zf.open(info) as f:
            inner = f.read(MAX_UNZIPPED + 1)
        if len(inner) > MAX_UNZIPPED:
            raise Rejected("The sound inside the zip is too big.")
        return inner
    raise Rejected("There was no sound file (wav, mp3 or ogg) inside the zip.")


def probe(path):
    cmd = ["ffprobe", "-v", "error", "-select_streams", "a:0",
           "-show_entries", "stream=channels,sample_rate:format=duration", "-of", "json", path]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=60, check=True).stdout
        info = json.loads(out)
        stream = info["streams"][0]
        return int(stream["channels"]), int(stream["sample_rate"]), float(info["format"]["duration"])
    except Exception:
        raise Rejected("That file doesn't seem to be audio.")


def to_wav(data):
    """Returns (wav bytes, seconds)."""
    kind = sniff(data)
    if kind == "zip":
        data = audio_from_zip(data)
        kind = sniff(data)
    if kind is None or kind == "zip":
        raise Rejected("That file doesn't look like audio. Use wav, mp3 or ogg (or a zip holding one).")

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "in.bin")
        dst = os.path.join(tmp, "out.wav")
        with open(src, "wb") as f:
            f.write(data)
        channels, rate, seconds = probe(src)
        if seconds > MAX_SECONDS + 0.5:
            raise Rejected("The sound is %.0f seconds long. The limit is %d seconds." % (seconds, MAX_SECONDS))
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-t", str(MAX_SECONDS), "-i", src, "-vn",
               "-map_metadata", "-1", "-ac", str(min(channels, 2)), "-ar", str(min(rate, 44100)),
               "-c:a", "pcm_s16le", "-f", "wav", dst]
        try:
            subprocess.run(cmd, capture_output=True, timeout=120, check=True)
        except Exception:
            raise Rejected("That file couldn't be read as audio.")
        with open(dst, "rb") as f:
            wav = f.read()

    if len(wav) > MAX_WAV:
        raise Rejected("The sound is too big once it is converted.")
    with wave.open(io.BytesIO(wav)) as w:
        frames = w.getnframes()
        raw = w.readframes(frames)
        seconds = frames / float(w.getframerate())
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    if not samples or max(max(samples), -min(samples)) < 100:
        raise Rejected("The sound is silent.")
    return wav, round(seconds, 1)


# ---------------------------------------------------------------- the catalog

def add_to_index(index_path, entry):
    """Adds the entry. Returns False if the id is already there."""
    try:
        with open(index_path, encoding="utf-8") as f:
            index = json.load(f)
    except FileNotFoundError:
        index = {"name": "BeatPad Community", "version": 1, "sounds": []}
    sounds = index.setdefault("sounds", [])
    if any(s.get("id") == entry["id"] for s in sounds):
        return False
    if len(sounds) >= MAX_SOUNDS:
        raise RuntimeError("index.json is full")
    sounds.append(entry)
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1, ensure_ascii=False)
        f.write("\n")
    return True


def publish(issue, root, fetch=download):
    answers = parse_form(issue.get("body"))
    sound_name = clean_text(answers.get(L_SOUND), 40)
    if not sound_name or L_FILE not in answers:
        raise Rejected("This issue isn't a sound submission (it needs the sound form).")
    author = clean_text(answers.get(L_AUTHOR), 30)
    category = clean_text(answers.get(L_CATEGORY), 20)
    if category not in CATEGORIES:
        category = "Community"

    url = find_attachment(answers.get(L_FILE))
    if not url:
        raise Rejected("I couldn't find an attached sound in your submission.")

    entry_id = "%s-%d" % (slug(sound_name), issue["number"])
    wav, seconds = to_wav(fetch(url))

    rel = "sounds/%s.wav" % entry_id
    os.makedirs(os.path.join(root, "sounds"), exist_ok=True)
    with open(os.path.join(root, rel), "wb") as f:
        f.write(wav)
    entry = {"id": entry_id, "name": sound_name, "author": author, "category": category,
             "file": rel, "seconds": seconds, "bytes": len(wav)}
    fresh = add_to_index(os.path.join(root, "index.json"), entry)
    return entry, fresh


def main():
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        issue = json.load(f)["issue"]
    root = os.environ.get("REPO_DIR", ".")
    reply = os.environ.get("REPLY_FILE", "reply.md")
    try:
        entry, fresh = publish(issue, root)
    except Rejected as e:
        text = "I couldn't add this sound: %s\n\nFix that and ask for it again, or send a new one." % e
        code = 2
    else:
        if fresh:
            text = ("Added **%s** to the BeatPad community sounds. Open the Community tab and press REFRESH "
                    "to see it. Thank you!" % entry["name"])
        else:
            text = "**%s** was already added earlier. Nothing changed." % entry["name"]
        code = 0
    with open(reply, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
