# BeatPad community sounds

Sounds made by BeatPad users. The BeatPad app (Meta Quest) reads `index.json` from this repo and shows everything in its **Community** tab.

**Send in a sound:** open the community page, `https://trjacob96.github.io/BeatPad-Sounds/`, fill in your name and the sound, then attach the file on the GitHub form it opens. New sounds are looked at within 1 to 2 days.

## Rules

- Your own sound, or public domain / CC0. Nothing ripped from songs, games or films.
- wav, mp3 or ogg (or a zip holding one), 30 seconds or shorter.
- Keep it clean.

## For the owner

- Approving: add the label `approved` to a submission (or use BeatPad's REVIEW tab). `rejected` closes it with a polite note.
- `.github/workflows/sounds.yml` does the publishing and only trusts labels set by the repo owner.
- `.github/workflows/labels.yml` creates the labels the first time it runs.
- `.github/scripts/process_submission.py` downloads the attachment, converts it to wav and updates `index.json`. Tests: `python3 -m unittest discover -s .github/scripts` (needs ffmpeg and PyYAML).
- The page is `index.html`. Turn on GitHub Pages (Settings, Pages, deploy from `main`, `/ (root)`) to publish it.
