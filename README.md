# BeatPad community sounds

Sounds made by BeatPad users. The BeatPad app (Meta Quest) reads `index.json` from this repo and shows everything in its **Community** tab.

**Send in a sound:** open the community page, <https://trjacob96.github.io/BeatPad-Sounds/>, type your name and the sound's name, pick the file and press SEND. No account needed. Every sound is checked by a computer and then by hand, usually within 1 to 2 days.

## Rules

- Your own sound, or public domain / CC0. Nothing ripped from songs, games or films.
- wav, mp3 or ogg, 4 MB and 30 seconds or shorter.
- Keep it clean: no swearing, nothing scary or upsetting.

## How it fits together

| Piece | What it does |
| --- | --- |
| `index.html` | The community page: the send form, the list of published sounds, and the owner's review desk (the **Owner** link). |
| `worker/worker.js` | The inbox, a free Cloudflare Worker. Takes sounds from anyone, shows them only to the owner. |
| `.github/workflows/inbox.yml` | Every 10 minutes: checks new sounds, publishes approved ones. |
| `.github/scripts/` | The check (speech to text, sound tagging, word lists), the publishing, and their tests. |
| `index.json`, `sounds/` | The published sounds the app downloads. |

To set it up yourself, follow [SETUP.md](SETUP.md).
