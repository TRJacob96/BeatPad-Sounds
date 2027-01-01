// BeatPad inbox: a small Cloudflare Worker.
//
// Anyone can send a sound in from the community page. Only the owner, who holds ADMIN_KEY,
// can list, play, approve or reject what came in. Sounds wait here (in Workers KV, which is
// private) until they are approved. A scheduled GitHub Action then checks them and copies the
// approved ones into the public sounds repo.
//
// Bindings this needs:  INBOX (a KV namespace)   ADMIN_KEY (a secret, 16+ characters)
// Optional:             ALLOWED_ORIGIN (the address of the community page, e.g. https://name.github.io)

const CATEGORIES = ["Drums", "Bass", "FX", "Fun", "Nature", "Voice", "Music", "Alerts", "Other"];

const MAX_FILE = 4 * 1024 * 1024;        // the biggest sound we take
const MAX_BODY = MAX_FILE + 64 * 1024;   // plus the form fields around it
const PER_HOUR = 5;                      // sounds one address may send per hour
const PER_DAY_ALL = 120;                 // sounds the whole inbox takes per day (KV allows 1000 writes a day)
const WRONG_KEYS = 20;                   // wrong owner keys one address may try per hour
const KEEP_DECIDED = 30 * 24 * 3600;     // how long the record of a decided sound stays (seconds)

class Problem extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export default {
  async fetch(request, env) {
    const cors = corsHeaders(request, env);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    let response;
    try {
      response = await route(request, env);
    } catch (e) {
      if (e instanceof Problem) {
        response = reply({ ok: false, error: e.message }, e.status);
      } else {
        console.error("inbox error", e && e.stack);
        response = reply({ ok: false, error: "Something went wrong on our side. Try again later." }, 500);
      }
    }
    for (const [name, value] of Object.entries(cors)) response.headers.set(name, value);
    response.headers.set("X-Content-Type-Options", "nosniff");
    return response;
  },
};

// ---------------------------------------------------------------- routing

async function route(request, env) {
  const url = new URL(request.url);
  const path = url.pathname.replace(/\/+$/, "") || "/";
  const method = request.method;

  if (method === "GET" && path === "/") return reply({ ok: true, service: "beatpad-inbox" });
  if (method === "POST" && path === "/api/submit") return submit(request, env);

  if (!path.startsWith("/api/")) throw new Problem(404, "Not found.");

  // everything below is for the owner (and the GitHub Action, which holds the same key)
  await requireOwner(request, env);

  if (method === "GET" && path === "/api/items") return listItems(env);
  let m;
  if (method === "GET" && (m = path.match(/^\/api\/item\/([a-z0-9]+)$/))) return getItem(env, m[1]);
  if (method === "GET" && (m = path.match(/^\/api\/file\/([a-z0-9]+)$/))) return getFile(env, m[1]);
  if (method === "POST" && path === "/api/decide") return decide(request, env);
  if (method === "POST" && path === "/api/report") return saveReport(request, env);
  if (method === "POST" && path === "/api/published") return markPublished(request, env);
  throw new Problem(404, "Not found.");
}

// ---------------------------------------------------------------- sending a sound in

async function submit(request, env) {
  const type = request.headers.get("content-type") || "";
  if (!type.toLowerCase().startsWith("multipart/form-data")) throw new Problem(400, "Send the sound from the community page.");

  const body = await readCapped(request, MAX_BODY);
  let form;
  try {
    form = await new Response(body, { headers: { "content-type": type } }).formData();
  } catch (e) {
    throw new Problem(400, "That upload couldn't be read.");
  }

  // a hidden field that real people never fill in; bots do. Pretend it worked.
  if (String(form.get("website") || "").trim() !== "") return reply({ ok: true, id: "ignored" });

  const sound = cleanText(form.get("sound"), 40);
  const author = cleanText(form.get("author"), 30);
  let category = cleanText(form.get("category"), 20);
  if (!CATEGORIES.includes(category)) category = "Other";
  if (sound.length < 2) throw new Problem(400, "Give the sound a name.");
  if (author.length < 1) throw new Problem(400, "Put your name (or a nickname) in.");

  const file = form.get("file");
  if (!file || typeof file === "string" || typeof file.arrayBuffer !== "function") throw new Problem(400, "Pick a sound file.");
  if (file.size > MAX_FILE) throw new Problem(413, "That file is too big. The limit is 4 MB.");
  const bytes = new Uint8Array(await file.arrayBuffer());
  const kind = sniff(bytes);
  if (!kind) throw new Problem(415, "That doesn't look like a sound. Use a wav, mp3 or ogg file.");
  if (bytes.length < 200) throw new Problem(400, "That file is too small to be a sound.");

  await takeTurn(env, request);

  const id = newId();
  const meta = {
    id, author, sound, category, kind,
    size: bytes.length,
    created: new Date().toISOString(),
    status: "pending",
    report: null,
  };
  await env.INBOX.put("f:" + id, bytes);
  await saveMeta(env, meta);
  return reply({ ok: true, id });
}

// Reads the upload, giving up as soon as it is bigger than the limit. Works whether or not the
// browser said how big it would be.
async function readCapped(request, limit) {
  const said = Number(request.headers.get("content-length"));
  if (said > limit) throw new Problem(413, "That file is too big. The limit is 4 MB.");
  if (!request.body) throw new Problem(400, "That upload was empty.");
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.length;
    if (total > limit) {
      await reader.cancel();
      throw new Problem(413, "That file is too big. The limit is 4 MB.");
    }
    chunks.push(value);
  }
  const all = new Uint8Array(total);
  let at = 0;
  for (const c of chunks) {
    all.set(c, at);
    at += c.length;
  }
  return all;
}

// the rate limits. Kept simple: KV is not perfectly up to date, so a fast burst can slip a few extra through.
async function takeTurn(env, request) {
  const who = request.headers.get("cf-connecting-ip") || "unknown";
  const now = new Date();
  const hour = now.toISOString().slice(0, 13);
  const day = now.toISOString().slice(0, 10);

  const all = await count(env, "day:" + day);
  if (all >= PER_DAY_ALL) throw new Problem(503, "The inbox is full for today. Try again tomorrow.");
  const mine = await count(env, "hr:" + who + ":" + hour);
  if (mine >= PER_HOUR) throw new Problem(429, "That's a lot of sounds. Try again in an hour.");

  await env.INBOX.put("day:" + day, String(all + 1), { expirationTtl: 2 * 24 * 3600 });
  await env.INBOX.put("hr:" + who + ":" + hour, String(mine + 1), { expirationTtl: 2 * 3600 });
}

async function count(env, key) {
  return parseInt((await env.INBOX.get(key)) || "0", 10) || 0;
}

// ---------------------------------------------------------------- owner side

async function requireOwner(request, env) {
  const key = env.ADMIN_KEY || "";
  if (key.length < 16) throw new Problem(503, "The owner key isn't set up on the inbox yet.");

  const who = request.headers.get("cf-connecting-ip") || "unknown";
  const slot = "bad:" + who + ":" + new Date().toISOString().slice(0, 13);
  const tried = await count(env, slot);
  if (tried >= WRONG_KEYS) throw new Problem(429, "Too many wrong keys. Wait an hour.");

  const header = request.headers.get("authorization") || "";
  const given = header.startsWith("Bearer ") ? header.slice(7).trim() : "";
  if (!sameText(given, key)) {
    await env.INBOX.put(slot, String(tried + 1), { expirationTtl: 2 * 3600 });
    throw new Problem(401, "That isn't the owner key.");
  }
}

async function listItems(env) {
  const items = [];
  let cursor;
  for (let page = 0; page < 5; page++) {
    const out = await env.INBOX.list({ prefix: "m:", cursor, limit: 1000 });
    for (const k of out.keys) {
      const m = k.metadata;
      if (!m) continue;
      items.push({
        id: k.name.slice(2), author: m.a, sound: m.s, category: m.c, created: m.t,
        size: m.z, status: m.st, verdict: m.v || null, flags: m.n || 0,
      });
    }
    if (out.list_complete) break;
    cursor = out.cursor;
  }
  items.sort((a, b) => (a.id < b.id ? 1 : -1)); // newest first
  return reply({ ok: true, items });
}

async function getMeta(env, id) {
  const meta = await env.INBOX.get("m:" + id, "json");
  if (!meta) throw new Problem(404, "No sound with that id.");
  return meta;
}

async function getItem(env, id) {
  return reply({ ok: true, item: await getMeta(env, id) });
}

async function getFile(env, id) {
  const meta = await getMeta(env, id);
  const bytes = await env.INBOX.get("f:" + id, "arrayBuffer");
  if (!bytes) throw new Problem(404, "The sound file is gone (it was " + meta.status + ").");
  return new Response(bytes, {
    headers: { "content-type": MIME[meta.kind] || "application/octet-stream", "cache-control": "no-store" },
  });
}

async function decide(request, env) {
  const body = await readJson(request);
  const meta = await getMeta(env, String(body.id || ""));
  if (body.action === "approve") {
    if (meta.status !== "pending") throw new Problem(409, "That one is already " + meta.status + ".");
    if (meta.report && meta.report.verdict === "unusable") throw new Problem(409, "That sound can't be used: " + (meta.report.reason || "it isn't valid audio") + ".");
    meta.status = "approved";
  } else if (body.action === "reject") {
    if (meta.status !== "pending" && meta.status !== "approved") throw new Problem(409, "That one is already " + meta.status + ".");
    meta.status = "rejected";
    await env.INBOX.delete("f:" + meta.id);
  } else {
    throw new Problem(400, "Action must be approve or reject.");
  }
  meta.decided = new Date().toISOString();
  await saveMeta(env, meta);
  return reply({ ok: true, status: meta.status });
}

async function saveReport(request, env) {
  const body = await readJson(request);
  const meta = await getMeta(env, String(body.id || ""));
  if (meta.status !== "pending" && meta.status !== "approved") throw new Problem(409, "That one is already " + meta.status + ".");
  meta.report = cleanReport(body.report);
  await saveMeta(env, meta);
  return reply({ ok: true });
}

async function markPublished(request, env) {
  const body = await readJson(request);
  const meta = await getMeta(env, String(body.id || ""));
  if (meta.status !== "approved") throw new Problem(409, "Only approved sounds can be published.");
  meta.status = "published";
  meta.entry = cleanText(body.entry, 80);
  meta.decided = new Date().toISOString();
  await saveMeta(env, meta);
  await env.INBOX.delete("f:" + meta.id);
  return reply({ ok: true });
}

// ---------------------------------------------------------------- storing records

// The full record is the value. A short copy rides along as KV metadata (max 1 KB) so one
// list() call is enough to show everything without reading each record.
async function saveMeta(env, meta) {
  const small = {
    a: meta.author, s: meta.sound, c: meta.category, t: meta.created, z: meta.size, st: meta.status,
    v: meta.report ? meta.report.verdict : null, n: meta.report ? meta.report.flags.length : 0,
  };
  const options = { metadata: small };
  if (meta.status === "rejected" || meta.status === "published") options.expirationTtl = KEEP_DECIDED;
  await env.INBOX.put("m:" + meta.id, JSON.stringify(meta), options);
}

const VERDICTS = ["clean", "review", "flagged", "unusable"];

function cleanReport(r) {
  r = r && typeof r === "object" ? r : {};
  if (!VERDICTS.includes(r.verdict)) throw new Problem(400, "That isn't a valid report.");
  const flags = (Array.isArray(r.flags) ? r.flags : []).slice(0, 8).map((f) => ({
    kind: cleanText(f && f.kind, 20),
    level: f && f.level === "bad" ? "bad" : "note",
    detail: cleanText(f && f.detail, 200),
  }));
  return {
    verdict: r.verdict,
    flags,
    heard: cleanText(r.heard, 300),
    top: (Array.isArray(r.top) ? r.top : []).slice(0, 5).map((t) => cleanText(t, 40)),
    reason: cleanText(r.reason, 200),
    seconds: Number(r.seconds) > 0 ? Math.round(Number(r.seconds) * 10) / 10 : 0,
    checked: new Date().toISOString(),
  };
}

// ---------------------------------------------------------------- small helpers

const MIME = { wav: "audio/wav", mp3: "audio/mpeg", ogg: "audio/ogg", m4a: "audio/mp4", flac: "audio/flac" };

function sniff(b) {
  const at = (i, s) => s.split("").every((c, k) => b[i + k] === c.charCodeAt(0));
  if (b.length < 12) return null;
  if (at(0, "RIFF") && at(8, "WAVE")) return "wav";
  if (at(0, "OggS")) return "ogg";
  if (at(0, "fLaC")) return "flac";
  if (at(0, "ID3") || (b[0] === 0xff && (b[1] & 0xe0) === 0xe0)) return "mp3";
  if (at(4, "ftyp")) return "m4a";
  return null;
}

function cleanText(value, limit) {
  let text = typeof value === "string" ? value : "";
  text = text.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/[<>`]/g, "").replace(/\s+/g, " ").trim();
  return Array.from(text).slice(0, limit).join("").trim();
}

function newId() {
  const random = crypto.getRandomValues(new Uint8Array(4));
  return Date.now().toString(36) + Array.from(random, (b) => b.toString(16).padStart(2, "0")).join("");
}

// compares without stopping at the first difference, so timing doesn't leak the key
function sameText(a, b) {
  const x = new TextEncoder().encode(a);
  const y = new TextEncoder().encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] || 0) ^ (y[i] || 0);
  return diff === 0;
}

async function readJson(request) {
  const length = Number(request.headers.get("content-length") || 0);
  if (length > 64 * 1024) throw new Problem(413, "That request is too big.");
  try {
    const data = await request.json();
    if (data && typeof data === "object") return data;
  } catch (e) { /* falls through */ }
  throw new Problem(400, "Send JSON.");
}

function reply(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}

function corsHeaders(request, env) {
  const allowed = (env.ALLOWED_ORIGIN || "*").split(",").map((s) => s.trim()).filter(Boolean);
  const origin = request.headers.get("origin");
  const headers = {
    "access-control-allow-methods": "GET, POST, OPTIONS",
    "access-control-allow-headers": "authorization, content-type",
    "access-control-max-age": "86400",
    "vary": "Origin",
  };
  if (allowed.includes("*")) headers["access-control-allow-origin"] = "*";
  else if (origin && allowed.includes(origin)) headers["access-control-allow-origin"] = origin;
  return headers;
}
