// End to end: the real Worker (in Cloudflare's workerd, via miniflare) + the real sync script
// with the real check models + a real git remote. Needs:  npm install  (for miniflare)
//   MODEL_DIR   folder with sherpa-onnx-whisper-base.en and the audio tagging model
//   SWEAR_CLIP  a wav of someone swearing        CRY_CLIP  a wav of crying
// Run:  MODEL_DIR=... SWEAR_CLIP=... CRY_CLIP=... node test/e2e.mjs
import { Miniflare } from "miniflare";
import { execFileSync, spawnSync } from "node:child_process";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");
const script = path.join(repo, ".github", "scripts", "inbox_sync.py");
const KEY = "owner-key-owner-key-1234";
const models = process.env.MODEL_DIR;
assert.ok(models, "set MODEL_DIR");

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "beatpad-e2e-"));
const sh = (cwd, ...args) => execFileSync("git", ["-C", cwd, ...args], { encoding: "utf8" }).trim();
const remote = path.join(tmp, "remote.git");
const work = path.join(tmp, "work");
execFileSync("git", ["init", "-q", "--bare", "-b", "main", remote]);
execFileSync("git", ["clone", "-q", remote, work], { stdio: "ignore" });
sh(work, "config", "user.name", "e2e");
sh(work, "config", "user.email", "e2e@example.com");
fs.writeFileSync(path.join(work, "index.json"), JSON.stringify({ name: "T", version: 1, sounds: [] }));
sh(work, "add", "-A"); sh(work, "commit", "-q", "-m", "start"); sh(work, "push", "-q", "-u", "origin", "HEAD:main");

const long = path.join(tmp, "long.wav");
execFileSync("ffmpeg", ["-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=40", long]);

const mf = new Miniflare({
  modules: true, script: fs.readFileSync(path.join(here, "..", "worker.js"), "utf8"),
  compatibilityDate: "2025-01-01", kvNamespaces: ["INBOX"], bindings: { ADMIN_KEY: KEY }, port: 0,
});
const base = (await mf.ready).origin;
console.log("inbox running at", base);

async function send(file, sound, ip) {
  const form = new FormData();
  form.set("author", "Sam"); form.set("sound", sound); form.set("category", "Fun");
  form.set("file", new Blob([fs.readFileSync(file)], { type: "audio/wav" }), path.basename(file));
  const packed = new Response(form);
  const r = await fetch(base + "/api/submit", {
    method: "POST", body: new Uint8Array(await packed.arrayBuffer()),
    headers: { "content-type": packed.headers.get("content-type"), "cf-connecting-ip": ip },
  });
  const j = await r.json();
  assert.equal(r.status, 200, JSON.stringify(j));
  return j.id;
}
const owner = async (p, body) => {
  const r = await fetch(base + p, { method: body ? "POST" : "GET", headers: { authorization: "Bearer " + KEY, "content-type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  return { status: r.status, body: await r.json() };
};
const sync = (...args) => spawnSync("python3", [script, ...args], {
  encoding: "utf8",
  env: { ...process.env, INBOX_URL: base, ADMIN_KEY: KEY, REPO_DIR: work, MODEL_DIR: models },
});

const ids = {
  whoosh: await send(path.join(repo, "sounds", "whoosh.wav"), "Whoosh", "10.0.0.1"),
  long: await send(long, "Too long", "10.0.0.2"),
};
if (process.env.SWEAR_CLIP) ids.swear = await send(process.env.SWEAR_CLIP, "Angry talk", "10.0.0.3");
if (process.env.CRY_CLIP) ids.cry = await send(process.env.CRY_CLIP, "Sad noise", "10.0.0.4");
console.log("sent", Object.keys(ids).join(", "));

let r = sync("--look");
assert.equal(r.stdout.trim(), "work", r.stderr);

r = sync();
assert.equal(r.status, 0, r.stdout + r.stderr);
const log = r.stdout;
console.log(log.split("\n").filter((l) => /waiting|checked|published/.test(l)).join("\n"));
assert.ok(!/fuck|shit|Whoosh|Angry|Sad noise|Sam/i.test(log), "the public log must not show names or bad words");

const verdicts = {};
for (const [name, id] of Object.entries(ids)) verdicts[name] = (await owner("/api/item/" + id)).body.item.report;
console.log(Object.fromEntries(Object.entries(verdicts).map(([k, v]) => [k, v.verdict + (v.flags.length ? " " + JSON.stringify(v.flags.map((f) => f.detail)) : "")])));
assert.equal(verdicts.whoosh.verdict, "clean");
assert.equal(verdicts.long.verdict, "unusable");
if (ids.swear) { assert.equal(verdicts.swear.verdict, "flagged"); assert.ok(!/fuck|shit/i.test(JSON.stringify(verdicts.swear)), "words are masked"); }
if (ids.cry) assert.equal(verdicts.cry.verdict, "flagged");

// nothing is published until the owner approves, and unusable sounds can't be approved
assert.equal(JSON.parse(fs.readFileSync(path.join(work, "index.json"))).sounds.length, 0);
assert.equal((await owner("/api/decide", { id: ids.long, action: "approve" })).status, 409);
assert.equal((await owner("/api/decide", { id: ids.whoosh, action: "approve" })).status, 200);
if (ids.cry) assert.equal((await owner("/api/decide", { id: ids.cry, action: "approve" })).status, 200);
if (ids.swear) assert.equal((await owner("/api/decide", { id: ids.swear, action: "reject" })).status, 200);

r = sync();
assert.equal(r.status, 0, r.stdout + r.stderr);
console.log(r.stdout.split("\n").filter((l) => /published|approved/.test(l)).join("\n"));

const list = (await owner("/api/items")).body.items.map((i) => `${i.sound}:${i.status}`).sort();
console.log("inbox now:", list.join(" | "));

const check = path.join(tmp, "check");
execFileSync("git", ["clone", "-q", remote, check], { stdio: "ignore" });
const catalog = JSON.parse(fs.readFileSync(path.join(check, "index.json"))).sounds;
console.log("published in the remote repo:", catalog.map((s) => `${s.name} (${s.file})`).join(", "));
assert.equal(catalog.length, ids.cry ? 2 : 1);
for (const s of catalog) assert.ok(fs.statSync(path.join(check, s.file)).size === s.bytes);
assert.equal((await owner("/api/file/" + ids.whoosh)).status, 404, "the private copy is removed once published");

assert.equal(sync("--look").stdout.trim(), "idle");
await mf.dispose();
fs.rmSync(tmp, { recursive: true, force: true });
console.log("E2E OK");
