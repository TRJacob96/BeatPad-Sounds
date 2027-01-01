import test from "node:test";
import assert from "node:assert/strict";
import worker from "../worker.js";
import { FakeKV } from "./fake_kv.js";

const KEY = "owner-key-owner-key-1234";

function wavBytes(n = 4000) {
  const b = new Uint8Array(n);
  b.set(new TextEncoder().encode("RIFF"), 0);
  b.set(new TextEncoder().encode("WAVEfmt "), 8);
  for (let i = 44; i < n; i++) b[i] = (i * 7) & 255;
  return b;
}

function freshEnv(extra = {}) {
  return { INBOX: new FakeKV(), ADMIN_KEY: KEY, ...extra };
}

// build a real multipart request (with the size header a browser would send)
async function sendRequest(fields, file, { ip = "1.2.3.4", origin, headers = {} } = {}) {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) form.set(k, v);
  if (file) form.set("file", new Blob([file.bytes], { type: "audio/wav" }), file.name || "sound.wav");
  const packed = new Response(form);
  const body = new Uint8Array(await packed.arrayBuffer());
  const h = { "content-type": packed.headers.get("content-type"), "content-length": String(body.length), "cf-connecting-ip": ip, ...headers };
  if (origin) h.origin = origin;
  return new Request("https://inbox.test/api/submit", { method: "POST", body, headers: h });
}

const good = (over = {}) => ({ author: "Sam", sound: "Air horn", category: "FX", ...over });
const goodFile = () => ({ bytes: wavBytes() });

async function submit(env, fields = good(), file = goodFile(), opts) {
  const res = await worker.fetch(await sendRequest(fields, file, opts), env);
  return { res, body: await res.json() };
}

function owner(env, method, path, body, key = KEY, ip = "9.9.9.9") {
  const headers = { authorization: "Bearer " + key, "cf-connecting-ip": ip };
  const init = { method, headers };
  if (body !== undefined) { init.body = JSON.stringify(body); headers["content-type"] = "application/json"; }
  return worker.fetch(new Request("https://inbox.test" + path, init), env);
}

// ------------------------------------------------------------------ sending in

test("a good sound is stored and waits as pending", async () => {
  const env = freshEnv();
  const { res, body } = await submit(env);
  assert.equal(res.status, 200);
  assert.equal(body.ok, true);
  assert.match(body.id, /^[a-z0-9]+$/);
  assert.ok(env.INBOX.has("f:" + body.id));
  const meta = await env.INBOX.get("m:" + body.id, "json");
  assert.equal(meta.status, "pending");
  assert.equal(meta.sound, "Air horn");
  assert.equal(meta.kind, "wav");
  assert.equal(meta.report, null);
});

test("the public can send but can't read anything back", async () => {
  const env = freshEnv();
  const { body } = await submit(env);
  for (const path of ["/api/items", "/api/item/" + body.id, "/api/file/" + body.id]) {
    const res = await worker.fetch(new Request("https://inbox.test" + path), env);
    assert.equal(res.status, 401, path);
  }
  const res = await owner(env, "POST", "/api/decide", { id: body.id, action: "approve" }, "not-the-key-not-the-key");
  assert.equal(res.status, 401);
  assert.equal((await env.INBOX.get("m:" + body.id, "json")).status, "pending");
});

test("bad uploads are turned away with a reason", async () => {
  const env = freshEnv();
  let r = await submit(env, good(), { bytes: new TextEncoder().encode("this is just text, not a sound at all, padding padding padding") });
  assert.equal(r.res.status, 415);
  r = await submit(env, good({ sound: "" }));
  assert.equal(r.res.status, 400);
  assert.match(r.body.error, /name/);
  r = await submit(env, good({ author: "  " }));
  assert.equal(r.res.status, 400);
  r = await submit(env, good(), null);
  assert.equal(r.res.status, 400);
  r = await submit(env, good(), { bytes: wavBytes(60) });
  assert.equal(r.res.status, 400);
  assert.equal([...env.INBOX.data.keys()].filter((k) => k.startsWith("f:")).length, 0);
});

test("an oversize file is refused before it is read", async () => {
  const env = freshEnv();
  const req = new Request("https://inbox.test/api/submit", {
    method: "POST", body: "x",
    headers: { "content-type": "multipart/form-data; boundary=x", "content-length": String(9 * 1024 * 1024) },
  });
  const res = await worker.fetch(req, env);
  assert.equal(res.status, 413);
  const big = await submit(env, good(), { bytes: wavBytes(4 * 1024 * 1024 + 10) });
  assert.equal(big.res.status, 413);
});

test("an upload that arrives without a size header still works, and is still capped", async () => {
  const env = freshEnv();
  // the same multipart body a browser would send, but as a stream with no content-length
  const form = new FormData();
  for (const [k, v] of Object.entries(good())) form.set(k, v);
  form.set("file", new Blob([wavBytes()], { type: "audio/wav" }), "a.wav");
  const packed = new Response(form);
  const bytes = new Uint8Array(await packed.arrayBuffer());
  const stream = () => new ReadableStream({ start(c) { c.enqueue(bytes.slice(0, 500)); c.enqueue(bytes.slice(500)); c.close(); } });
  const headers = { "content-type": packed.headers.get("content-type") };
  let res = await worker.fetch(new Request("https://inbox.test/api/submit", { method: "POST", body: stream(), headers, duplex: "half" }), env);
  assert.equal(res.status, 200, JSON.stringify(await res.clone().json()));

  // a stream that keeps going past the cap is cut off
  const endless = new ReadableStream({
    pull(c) { c.enqueue(new Uint8Array(512 * 1024)); },
  });
  res = await worker.fetch(new Request("https://inbox.test/api/submit", { method: "POST", body: endless, headers, duplex: "half" }), env);
  assert.equal(res.status, 413);
});

test("the wrong kind of body is refused", async () => {
  const env = freshEnv();
  let res = await worker.fetch(new Request("https://inbox.test/api/submit", { method: "POST", body: "a=b", headers: { "content-type": "application/x-www-form-urlencoded", "content-length": "3" } }), env);
  assert.equal(res.status, 400);
  res = await worker.fetch(new Request("https://inbox.test/api/submit", { method: "POST", headers: { "content-type": "multipart/form-data; boundary=x" } }), env);
  assert.equal(res.status, 400);
  res = await worker.fetch(new Request("https://inbox.test/api/submit", { method: "POST", body: "garbage, not multipart", headers: { "content-type": "multipart/form-data; boundary=x" } }), env);
  assert.equal(res.status, 400);
});

test("names are cleaned and an unknown category becomes Other", async () => {
  const env = freshEnv();
  const { body } = await submit(env, good({ sound: "  <b>Boom</b>\u0000 `now`  ", author: "Sam\n<script>x</script>", category: "Hacks" }));
  const meta = await env.INBOX.get("m:" + body.id, "json");
  assert.equal(meta.sound, "bBoom/b now");
  assert.ok(!/[<>`\u0000]/.test(meta.author));
  assert.equal(meta.category, "Other");
});

test("long and emoji names still fit in KV metadata", async () => {
  const env = freshEnv();
  const { res, body } = await submit(env, good({ sound: "\u{1F600}".repeat(60), author: "\u{1F525}".repeat(50) }));
  assert.equal(res.status, 200);
  const meta = await env.INBOX.get("m:" + body.id, "json");
  assert.equal(Array.from(meta.sound).length, 40);
  assert.equal(Array.from(meta.author).length, 30);
});

test("the hidden field catches bots without storing anything", async () => {
  const env = freshEnv();
  const { res, body } = await submit(env, good({ website: "http://spam.example" }));
  assert.equal(res.status, 200);
  assert.equal(body.id, "ignored");
  assert.equal([...env.INBOX.data.keys()].filter((k) => k.startsWith("m:")).length, 0);
});

test("one address can send 5 an hour, then has to wait", async () => {
  const env = freshEnv();
  for (let i = 0; i < 5; i++) assert.equal((await submit(env, good({ sound: "Sound " + i }))).res.status, 200);
  const sixth = await submit(env, good({ sound: "Sound 6" }));
  assert.equal(sixth.res.status, 429);
  assert.equal((await submit(env, good(), goodFile(), { ip: "5.6.7.8" })).res.status, 200);
  env.INBOX.tick(3 * 3600);
  assert.equal((await submit(env)).res.status, 200);
});

test("the whole inbox stops taking sounds after the daily cap", async () => {
  const env = freshEnv();
  const day = new Date().toISOString().slice(0, 10);
  await env.INBOX.put("day:" + day, "120");
  const { res, body } = await submit(env);
  assert.equal(res.status, 503);
  assert.match(body.error, /tomorrow/);
});

// ------------------------------------------------------------------ the owner

test("no owner key set means the owner side is switched off", async () => {
  const env = freshEnv({ ADMIN_KEY: "short" });
  assert.equal((await owner(env, "GET", "/api/items", undefined, "short")).status, 503);
  const none = { INBOX: new FakeKV() };
  assert.equal((await owner(none, "GET", "/api/items")).status, 503);
  // sending a sound still works
  assert.equal((await submit(env)).res.status, 200);
});

test("guessing the owner key is slowed down", async () => {
  const env = freshEnv();
  for (let i = 0; i < 20; i++) assert.equal((await owner(env, "GET", "/api/items", undefined, "wrong-wrong-wrong-" + i)).status, 401);
  assert.equal((await owner(env, "GET", "/api/items", undefined, "wrong-again-wrong-again")).status, 429);
  assert.equal((await owner(env, "GET", "/api/items", undefined, KEY)).status, 429, "even the right key waits, from that address");
  assert.equal((await owner(env, "GET", "/api/items", undefined, KEY, "8.8.8.8")).status, 200);
});

test("the owner sees everything, newest first, with each status", async () => {
  const env = freshEnv();
  const a = (await submit(env, good({ sound: "First" }))).body.id;
  env.INBOX.tick(2);
  await new Promise((r) => setTimeout(r, 3));
  const b = (await submit(env, good({ sound: "Second" }), goodFile(), { ip: "2.2.2.2" })).body.id;
  await owner(env, "POST", "/api/decide", { id: a, action: "reject" });
  const list = await (await owner(env, "GET", "/api/items")).json();
  assert.deepEqual(list.items.map((i) => [i.sound, i.status]), [["Second", "pending"], ["First", "rejected"]]);
  assert.equal(list.items[0].author, "Sam");
  assert.equal(list.items[1].verdict, null);
  assert.ok(b > a);
});

test("the owner can listen to a waiting sound", async () => {
  const env = freshEnv();
  const { body } = await submit(env);
  const res = await owner(env, "GET", "/api/file/" + body.id);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("content-type"), "audio/wav");
  assert.equal(res.headers.get("cache-control"), "no-store");
  const bytes = new Uint8Array(await res.arrayBuffer());
  assert.deepEqual(bytes, wavBytes());
  assert.equal((await owner(env, "GET", "/api/file/doesnotexist")).status, 404);
});

test("a check report is saved, shows in the list, and can be read back", async () => {
  const env = freshEnv();
  const { body } = await submit(env);
  const report = {
    verdict: "flagged", heard: "what the f***", top: ["Speech 99%"], seconds: 2.4,
    flags: [{ kind: "swearing", level: "bad", detail: "Swearing in what is said: f***" }, { kind: "x<>", level: "weird", detail: "y".repeat(500) }],
  };
  assert.equal((await owner(env, "POST", "/api/report", { id: body.id, report })).status, 200);
  const list = await (await owner(env, "GET", "/api/items")).json();
  assert.equal(list.items[0].verdict, "flagged");
  assert.equal(list.items[0].flags, 2);
  const item = (await (await owner(env, "GET", "/api/item/" + body.id)).json()).item;
  assert.equal(item.report.flags[1].level, "note", "unknown levels are treated as notes");
  assert.equal(item.report.flags[1].detail.length, 200);
  assert.ok(!item.report.flags[1].kind.includes("<"));
  assert.equal((await owner(env, "POST", "/api/report", { id: body.id, report: { verdict: "great" } })).status, 400);
});

test("approve, then publish; approved sounds can't be approved twice", async () => {
  const env = freshEnv();
  const { body } = await submit(env);
  let res = await owner(env, "POST", "/api/decide", { id: body.id, action: "approve" });
  assert.equal((await res.json()).status, "approved");
  assert.ok(env.INBOX.has("f:" + body.id), "the file stays until it is published");
  assert.equal((await owner(env, "POST", "/api/decide", { id: body.id, action: "approve" })).status, 409);
  assert.equal((await owner(env, "POST", "/api/published", { id: body.id, entry: "air-horn-7" })).status, 200);
  assert.ok(!env.INBOX.has("f:" + body.id), "the file is removed once it is in the repo");
  const meta = await env.INBOX.get("m:" + body.id, "json");
  assert.equal(meta.status, "published");
  assert.equal(meta.entry, "air-horn-7");
  assert.equal(env.INBOX.ttlOf("m:" + body.id), 30 * 24 * 3600, "old records clear themselves");
  assert.equal((await owner(env, "POST", "/api/published", { id: body.id })).status, 409);
});

test("rejecting deletes the file and the record expires later", async () => {
  const env = freshEnv();
  const { body } = await submit(env);
  assert.equal((await owner(env, "POST", "/api/decide", { id: body.id, action: "reject" })).status, 200);
  assert.ok(!env.INBOX.has("f:" + body.id));
  assert.equal(env.INBOX.ttlOf("m:" + body.id), 30 * 24 * 3600);
  assert.equal((await owner(env, "GET", "/api/file/" + body.id)).status, 404);
  assert.equal((await owner(env, "POST", "/api/decide", { id: body.id, action: "approve" })).status, 409);
});

test("a sound that can't be used can't be approved", async () => {
  const env = freshEnv();
  const { body } = await submit(env);
  await owner(env, "POST", "/api/report", { id: body.id, report: { verdict: "unusable", reason: "The sound is 90 seconds long", flags: [] } });
  const res = await owner(env, "POST", "/api/decide", { id: body.id, action: "approve" });
  assert.equal(res.status, 409);
  assert.match((await res.json()).error, /90 seconds/);
  assert.equal((await owner(env, "POST", "/api/decide", { id: body.id, action: "reject" })).status, 200);
});

test("bad owner requests get clear errors", async () => {
  const env = freshEnv();
  assert.equal((await owner(env, "POST", "/api/decide", { id: "nope", action: "approve" })).status, 404);
  const { body } = await submit(env);
  assert.equal((await owner(env, "POST", "/api/decide", { id: body.id, action: "explode" })).status, 400);
  const res = await worker.fetch(new Request("https://inbox.test/api/decide", { method: "POST", body: "not json", headers: { authorization: "Bearer " + KEY } }), env);
  assert.equal(res.status, 400);
  assert.equal((await owner(env, "GET", "/api/nothing-here")).status, 404);
  assert.equal((await worker.fetch(new Request("https://inbox.test/elsewhere"), env)).status, 404);
});

// ------------------------------------------------------------------ browsers

test("the health check answers without a key", async () => {
  const res = await worker.fetch(new Request("https://inbox.test/"), freshEnv());
  assert.deepEqual(await res.json(), { ok: true, service: "beatpad-inbox" });
  assert.equal(res.headers.get("access-control-allow-origin"), "*");
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
});

test("only the community page's address may use it from a browser when ALLOWED_ORIGIN is set", async () => {
  const env = freshEnv({ ALLOWED_ORIGIN: "https://sam.github.io" });
  let res = await worker.fetch(new Request("https://inbox.test/api/items", { method: "OPTIONS", headers: { origin: "https://sam.github.io" } }), env);
  assert.equal(res.status, 204);
  assert.equal(res.headers.get("access-control-allow-origin"), "https://sam.github.io");
  assert.match(res.headers.get("access-control-allow-headers"), /authorization/);
  res = await worker.fetch(new Request("https://inbox.test/", { headers: { origin: "https://evil.example" } }), env);
  assert.equal(res.headers.get("access-control-allow-origin"), null);
  const sent = await worker.fetch(await sendRequest(good(), goodFile(), { origin: "https://sam.github.io" }), env);
  assert.equal(sent.headers.get("access-control-allow-origin"), "https://sam.github.io");
});
