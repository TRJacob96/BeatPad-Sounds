# Setting up sending and approving sounds

People send sounds from the community page with no account. Anonymous uploads need somewhere to land, so this uses a small free inbox on Cloudflare. You set it up once, from a phone, in about 15 minutes. Nothing here needs a computer.

What you end up with:

- The community page takes sounds from anyone and puts them in the inbox (private).
- Every 10 minutes a GitHub Action listens to new sounds and writes a short report: swearing, upsetting noises, too long, not audio.
- You open the **Owner** link on the page, or the **REVIEW** tab in BeatPad, see every sound with its report, play it, and approve or reject.
- Approved sounds are published into this repo a few minutes later and show up in the app's Community tab.

Cloudflare renames menus now and then. If a name below doesn't match what you see, pick the closest one.

## 1. The Cloudflare inbox

1. Make a free account at [cloudflare.com](https://www.cloudflare.com) and verify your email.
2. Open the dashboard, then **Workers & Pages**, then **Create application**, and start with **Hello World**. Name it `beatpad-inbox` and press **Deploy**.
3. Open the new Worker and press **Edit code**. Select everything in the editor and delete it. Then open [`worker/worker.js`](worker/worker.js) in this repo, tap **Raw**, select all, copy, and paste it into the Cloudflare editor. Press **Deploy**.
4. Make the storage. In the dashboard go to **Storage & Databases**, then **KV**, and create a namespace called `beatpad-inbox`.
5. Back in the Worker open **Settings**, then **Bindings**, then **Add**, and choose **KV namespace**. The variable name must be exactly `INBOX`. Pick the namespace from step 4. Save and deploy.
6. Still in **Settings**, open **Variables and secrets** and add:
   - `ADMIN_KEY`, type **Secret**. This is your owner key. Make it a long phrase, at least 16 characters, with no spaces. Keep a copy somewhere safe, because Cloudflare won't show it again.
   - `ALLOWED_ORIGIN`, type **Text**, value `https://trjacob96.github.io`. This makes the inbox take sounds only from your page. (Optional, but recommended.)
   Deploy again if it asks you to.
7. Copy the Worker's address from its page. It looks like `https://beatpad-inbox.yourname.workers.dev`. Open it in a browser. You should see `{"ok":true,"service":"beatpad-inbox"}`. If you do, the inbox is running.

## 2. Tell GitHub about it

In this repo open **Settings**, then **Secrets and variables**, then **Actions**, and add two **repository secrets**:

- `INBOX_URL`: the Worker address from step 7.
- `ADMIN_KEY`: the same owner key.

Then open the **Actions** tab, pick **Inbox**, and press **Run workflow**. With nothing waiting it finishes quickly and says there is nothing to do. That proves the two secrets are right.

## 3. Point the page at the inbox

Open `index.html` in this repo, tap the pencil, and find this line near the top:

```html
<meta name="beatpad-inbox" content="">
```

Put the Worker address between the quotes, then commit. Reload the community page. The red note about sending not being switched on goes away, and SEND works.

## 4. Approving sounds

- **On the page:** scroll to the bottom and tap **Owner**. Enter the owner key. Tick "Remember it on this device" if it is your own phone.
- **In BeatPad:** Settings, tap the version number 7 times, open **REVIEW**, type the inbox address and the owner key, press CONNECT.

Each waiting sound shows what the check found. Flagged ones come first and need a second tap (APPROVE ANYWAY). Sounds that aren't valid audio, or are over 30 seconds, can't be approved.

The check only advises. It never approves or rejects on its own, it only understands English, and it can miss things or flag harmless ones. Play the sound yourself before approving.

## Limits to know about

- **Free plan numbers.** Cloudflare's free KV allows 1,000 writes a day, and each sound uses several across its life, so the inbox takes at most 120 new sounds a day and 5 per person per hour. Past that it says "the inbox is full for today" until the next day (UTC).
- **Someone could fill the inbox with junk.** The per-person limit, the file checks and the hidden trap field on the form stop casual spam, but a determined person with many addresses could use up a day's quota. Nothing bad gets published, because nothing goes live without your tap.
- **Wrong keys are limited.** 20 wrong owner keys per hour per address, then the inbox stops answering that address.
- **Rejected and published records** are forgotten after 30 days. Rejected sounds are deleted straight away.
- **GitHub pauses scheduled runs** in a repo with no activity for 60 days. Publishing a sound counts as activity, but if it goes quiet, open the Actions tab and re-enable the Inbox workflow.
- **The check runs on GitHub's computers**, not on your phone or headset. The first run downloads about 300 MB of models, later runs reuse them.

## Running the tests

```bash
cd worker && npm install
node --test test/worker.test.js     # the inbox code, against a stand-in for KV
node test/e2e.mjs                   # the inbox, the check and publishing together (needs the models, see the file)
node test/page.mjs                  # the community page in a real browser
python3 -m unittest discover -s .github/scripts
```
