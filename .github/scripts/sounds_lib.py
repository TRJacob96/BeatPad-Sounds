"""Turning a submitted sound into a WAV the app can play, and keeping the catalog (index.json) up to date."""
import array
import io
import json
import os
import re
import subprocess
import tempfile
import wave

MAX_WAV = 8 * 1024 * 1024              # same cap the app puts on a download
MAX_SECONDS = 30
MAX_SOUNDS = 500                       # the app reads at most this many

CATEGORIES = ["Drums", "Bass", "FX", "Fun", "Nature", "Voice", "Music", "Alerts", "Other"]


class Rejected(Exception):
    """The sound can't be used. The message says why."""


def clean_text(text, limit):
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text or "")
    text = re.sub(r"[<>`]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].strip()


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:24].strip("-")
    return s or "sound"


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
    return None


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
    if sniff(data) is None:
        raise Rejected("That file doesn't look like audio. Use wav, mp3 or ogg.")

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


def publish_sound(root, entry_id, name, author, category, data):
    """Converts data to a wav, saves it in sounds/ and lists it in index.json.
    Returns (entry, fresh); fresh is False if the id was already listed."""
    name = clean_text(name, 40)
    if not name:
        raise Rejected("The sound has no name.")
    category = clean_text(category, 20)
    if category not in CATEGORIES:
        category = "Other"
    wav, seconds = to_wav(data)
    rel = "sounds/%s.wav" % entry_id
    os.makedirs(os.path.join(root, "sounds"), exist_ok=True)
    with open(os.path.join(root, rel), "wb") as f:
        f.write(wav)
    entry = {"id": entry_id, "name": name, "author": clean_text(author, 30), "category": category,
             "file": rel, "seconds": seconds, "bytes": len(wav)}
    return entry, add_to_index(os.path.join(root, "index.json"), entry)
