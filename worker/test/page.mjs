// The community page in a real browser (headless Chromium via Playwright) talking to the real
// Worker (workerd via miniflare). Needs miniflare (npm install) and Playwright installed.
//   node test/page.mjs            screenshots go to $SHOTS (default ./shots)
import { Miniflare } from "miniflare";
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const { chromium } = createRequire(import.meta.url)("playwright");
const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");
const shots = process.env.SHOTS || path.join(here, "shots");
fs.mkdirSync(shots, { recursive: true });
const KEY = "owner-key-owner-key-1234";

// the inbox
const mf = new Miniflare({
  modules: true, script: fs.readFileSync(path.join(here, "..", "worker.js"), "utf8"), compatibilityDate: "2025-01-01",
  kvNamespaces: ["INBOX"], bindings: { ADMIN_KEY: KEY }, port: 0,
});
const inbox = (await mf.ready).origin;

// the page, served like GitHub Pages would
const site = http.createServer((req, res) => {
  const file = path.join(repo, decodeURIComponent(new URL(req.url, "http://x").pathname).replace(/\/$/, "/index.html"));
  if (!file.startsWith(repo) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) { res.writeHead(404).end(); return; }
  const type = { ".html": "text/html", ".json": "application/json", ".wav": "audio/wav" }[path.extname(file)] || "application/octet-stream";
  res.writeHead(200, { "content-type": type }).end(fs.readFileSync(file));
}).listen(0);
const page0 = `http://127.0.0.1:${site.address().port}/`;

// test files
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "beatpad-page-"));
const ffm = (...a) => execFileSync("ffmpeg", ["-loglevel", "error", "-y", ...a]);
const good = path.join(repo, "sounds", "ping.wav");
const long = path.join(tmp, "long.wav"); ffm("-f", "lavfi", "-i", "sine=frequency=440:duration=40", "-ar", "8000", long);
const big = path.join(tmp, "big.wav"); ffm("-f", "lavfi", "-i", "sine=frequency=440:duration=28", "-ar", "48000", "-ac", "2", big);
const text = path.join(tmp, "notes.wav"); fs.writeFileSync(text, "this is just some words, definitely not a sound file at all");
assert.ok(fs.statSync(big).size > 4 * 1024 * 1024, "the big test file must be over 4 MB");

const owner = async (p, body) => {
  const r = await fetch(inbox + p, { method: body ? "POST" : "GET", headers: { authorization: "Bearer " + KEY, "content-type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  return r.json();
};

const browser = await chromium.launch({ args: ["--autoplay-policy=no-user-gesture-required"] });
const ctx = await browser.newContext({ viewport: { width: 1100, height: 900 }, deviceScaleFactor: 1 });
const page = await ctx.newPage();
const problems = [];
page.on("pageerror", (e) => problems.push("pageerror: " + e.message));
page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) problems.push("console: " + m.text()); });
let checks = 0;
const ok = (cond, what) => { assert.ok(cond, what); checks++; };
const text$ = (sel) => page.locator(sel).innerText();

async function fillForm(file, { name = "Air horn", author = "Sam" } = {}) {
  await page.fill("#author", author);
  await page.fill("#sound", name);
  await page.setInputFiles("#file", file);
  await page.waitForFunction(() => document.querySelector("#check").classList.contains("show"));
}

// ---- A. no inbox address: can't send
await page.goto(page0);
await page.waitForSelector("#grid .pad");
ok(await page.locator("#setup").isVisible(), "a note says sending isn't on yet");
await fillForm(good);
await page.check("#rules");
ok(await page.locator("#go").isDisabled(), "SEND stays off without an inbox");
ok(/inbox/.test(await text$("#goHint")), "the hint says why");
ok((await page.locator("#grid .pad").count()) === 8, "the 8 community sounds are listed");

// ---- B. with the inbox
await page.goto(page0 + "?inbox=" + encodeURIComponent(inbox));
await page.waitForSelector("#grid .pad");
ok(!(await page.locator("#setup").isVisible()), "no warning when the inbox is set");
ok(await page.locator("#go").isDisabled(), "nothing filled in yet");

// ---- C. files that must be turned away
await fillForm(text);
ok(/Couldn't read/.test(await text$("#meta")), "text pretending to be wav: " + await text$("#meta"));
await page.check("#rules");
ok(await page.locator("#go").isDisabled(), "still disabled");
await page.setInputFiles("#file", long);
await page.waitForFunction(() => /Too long/.test(document.querySelector("#meta").innerText));
ok(await page.locator("#go").isDisabled(), "too long");
await page.setInputFiles("#file", big);
await page.waitForFunction(() => /Too big/.test(document.querySelector("#meta").innerText));
ok(await page.locator("#go").isDisabled(), "too big");

// ---- D. a good one, and a screenshot of it ready to send
await page.setInputFiles("#file", good);
await page.waitForFunction(() => /seconds/.test(document.querySelector("#meta").innerText) && document.querySelector("#meta b").className === "ok");
ok(/^Ready/.test(await text$("#goHint")), "ready: " + await text$("#goHint"));
ok(await page.locator("#go").isEnabled(), "SEND is on");
await page.waitForTimeout(500);
await page.screenshot({ path: path.join(shots, "p1-form-ready.png"), fullPage: false });

// ---- E. sending it
await page.click("#go");
await page.waitForSelector("#thanks.show");
ok(!(await page.locator("#form").isVisible()), "the form gives way to the thank-you");
await page.screenshot({ path: path.join(shots, "p2-sent.png") });
let list = (await owner("/api/items")).items;
ok(list.length === 1 && list[0].sound === "Air horn" && list[0].author === "Sam" && list[0].status === "pending", "the inbox got it: " + JSON.stringify(list));

await page.click("#again");
ok(await page.locator("#form").isVisible() && (await page.inputValue("#sound")) === "", "SEND ANOTHER resets the form");

// ---- F. a name with markup is shown as plain text, never run
await fillForm(good, { name: "<img src=x onerror=window.__x=1>Boom", author: "<b>Eve</b>" });
await page.check("#rules");
await page.click("#go");
await page.waitForSelector("#thanks.show");
list = (await owner("/api/items")).items;
ok(list.length === 2 && !/[<>]/.test(list[0].sound + list[0].author), "markup is stripped by the inbox");

// ---- G. the bot trap says "thanks" and stores nothing
await page.click("#again");
await fillForm(good, { name: "Bot sound" });
await page.check("#rules");
await page.evaluate(() => { document.querySelector("#website").value = "http://spam.example"; });
await page.click("#go");
await page.waitForSelector("#thanks.show");
ok((await owner("/api/items")).items.length === 2, "nothing stored for the bot");

// ---- H. the rate limit is explained, not a blank failure
for (let i = 0; i < 5; i++) {
  const form = new FormData(); form.set("author", "x"); form.set("sound", "Filler " + i); form.set("category", "Fun");
  form.set("file", new Blob([fs.readFileSync(good)], { type: "audio/wav" }), "a.wav");
  const packed = new Response(form);
  await fetch(inbox + "/api/submit", { method: "POST", body: new Uint8Array(await packed.arrayBuffer()), headers: { "content-type": packed.headers.get("content-type") } });
}
await page.click("#again");
await fillForm(good, { name: "One too many" });
await page.check("#rules");
await page.click("#go");
await page.waitForFunction(() => document.querySelector("#sendText").classList.contains("err"), null, { timeout: 15000 }).catch(async () => {
  const kv = await mf.getKVNamespace("INBOX");
  const counters = [];
  for (const k of (await kv.list({ prefix: "hr:" })).keys) counters.push(k.name + "=" + (await kv.get(k.name)));
  throw new Error("no error shown; sendText=" + (await text$("#sendText")) + " thanks=" + (await page.locator("#thanks").isVisible()) + " counters=" + counters.join(","));
});
ok(/hour/.test(await text$("#sendText")), "the limit is explained: " + await text$("#sendText"));
ok(await page.locator("#sendText.err").isVisible(), "the error is shown in red: " + await text$("#sendText"));
ok(await page.locator("#go").isEnabled(), "and they can try again");

// ---- I. owner mode
await page.goto(page0 + "?inbox=" + encodeURIComponent(inbox));
ok(!(await page.locator("#owner").isVisible()), "owner mode is hidden at first");
await page.click("#ownerLink");
ok(await page.locator("#owner").isVisible(), "the Owner link opens it");
await page.fill("#key", "not-the-key-not-the-key");
await page.click("#unlock");
await page.waitForFunction(() => document.querySelector("#lockErr").innerText.length > 0);
ok(/owner key/.test(await text$("#lockErr")), "wrong key: " + await text$("#lockErr"));
ok(await page.locator("#desk").isHidden(), "still locked");

// pretend the scheduled check has run on three of them
const items = (await owner("/api/items")).items;
const byName = (n) => items.find((i) => i.sound === n);
const air = items.filter((i) => i.sound === "Air horn")[0], boom = items.find((i) => /Boom/.test(i.sound)), filler = items.find((i) => i.sound === "Filler 0");
await owner("/api/report", { id: air.id, report: { verdict: "clean", flags: [], heard: "", top: ["Sound effect 40%"], seconds: 1.1 } });
await owner("/api/report", { id: boom.id, report: { verdict: "flagged", heard: "what the f***", top: ["Speech 99%"], seconds: 2, flags: [
  { kind: "swearing", level: "bad", detail: "Swearing in what is said: f***" }, { kind: "speech", level: "note", detail: "Has talking or singing" }] } });
await owner("/api/report", { id: filler.id, report: { verdict: "unusable", reason: "The sound is 90 seconds long. The limit is 30 seconds.", flags: [], heard: "", top: [] } });

await page.fill("#key", KEY);
await page.check("#remember");
await page.click("#unlock");
await page.waitForSelector("#desk:not([hidden])");
await page.waitForFunction(() => document.querySelectorAll("#items .item").length > 0 && document.querySelector("#items .flags"));
const names = await page.locator("#items .item .name").allInnerTexts();
ok(names.length === 5, "all 5 waiting sounds are listed (the limit stopped the rest): " + names.length);
ok(/Boom/.test(names[0]), "the flagged one is first: " + names[0]);
ok(names[1] === "Air horn" && names[2] === "Filler 0" && names.slice(3).sort().join() === "Filler 1,Filler 2",
   "then clean, can't-be-used, and the ones not checked yet last: " + names.join(" | "));
ok(/f\*\*\*/.test(await text$("#items .item:first-child .flags")), "the swearing is shown masked");
ok(!/fuck|shit/i.test(await page.content()), "no bad words anywhere on the page");
ok(/APPROVE ANYWAY/.test(await text$("#items .item:first-child .acts")), "flagged ones say APPROVE ANYWAY");
const unusableCard = page.locator("#items .item", { hasText: "Filler 0" });
ok(await unusableCard.locator("button.yes").isDisabled(), "a sound that can't be used can't be approved");
ok(/90 seconds/.test(await unusableCard.innerText()), "and it says why");
ok((await page.evaluate(() => window.__x)) === undefined, "the markup in a name never ran");
ok(/onerror=window/.test(await page.locator("#items").innerText()), "the odd name is shown as plain text");
await page.waitForTimeout(600);
await page.screenshot({ path: path.join(shots, "p3-owner.png"), fullPage: true });

// play one: the file is fetched with the key
const reqs = [];
page.on("request", (r) => { if (r.url().includes("/api/file/")) reqs.push(r.headers()["authorization"]); });
await page.locator("#items .item", { hasText: "Air horn" }).locator("button.ghost").click();
await page.waitForFunction(() => [...document.querySelectorAll("#items button.ghost")].some((b) => b.innerText === "STOP"));
ok(reqs.length === 1 && reqs[0] === "Bearer " + KEY, "playing fetched the sound with the owner key");

// approve the clean one: it leaves Waiting, counts move
await page.locator("#items .item", { hasText: "Air horn" }).locator("button.yes").click();
await page.waitForFunction(() => ![...document.querySelectorAll("#items .name")].some((n) => n.innerText === "Air horn"));
ok(/1\s*Approved/.test((await text$("#counts")).replace(/\n/g, " ")), "the Approved count is 1: " + (await text$("#counts")).replace(/\n/g, " "));
ok((await owner("/api/item/" + air.id)).item.status === "approved", "the inbox agrees");

// reject takes two taps
const rej = page.locator("#items .item", { hasText: "Filler 0" }).locator("button.no");
await rej.click();
ok((await rej.innerText()) === "SURE?", "first tap asks");
ok((await owner("/api/item/" + filler.id)).item.status === "pending", "nothing happened yet");
await rej.click();
await page.waitForFunction(() => ![...document.querySelectorAll("#items .name")].some((n) => n.innerText === "Filler 0"));
ok((await owner("/api/item/" + filler.id)).item.status === "rejected", "second tap rejects");

// the All view shows every status
await page.locator("#chipsOwner .chip", { hasText: "ALL" }).click();
const pills = (await page.locator("#items .pill").allInnerTexts()).map((t) => t.toLowerCase());
ok(pills.includes("approved") && pills.includes("rejected"), "All shows decided ones too: " + pills.join(","));

// remembered across a reload, forgotten after LOCK
await page.goto(page0 + "?inbox=" + encodeURIComponent(inbox) + "#owner");
await page.waitForSelector("#desk:not([hidden])");
ok(true, "remembered key unlocks by itself");
await page.click("#lockBtn");
await page.goto(page0 + "?inbox=" + encodeURIComponent(inbox) + "#owner");
await page.waitForSelector("#lock:not([hidden])");
ok(await page.locator("#desk").isHidden(), "after LOCK the key is forgotten");

// ---- J. phone size
const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true });
const p2 = await phone.newPage();
await p2.goto(page0 + "?inbox=" + encodeURIComponent(inbox));
await p2.waitForSelector("#grid .pad");
await p2.fill("#author", "Sam"); await p2.fill("#sound", "Air horn");
await p2.setInputFiles("#file", good);
await p2.waitForFunction(() => document.querySelector("#check").classList.contains("show"));
await p2.check("#rules");
const overflow = await p2.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
ok(overflow <= 1, "no sideways scrolling on a phone (" + overflow + "px over)");
ok(await p2.locator("#go").isEnabled(), "SEND is enabled on a phone once everything is filled in");
await p2.waitForTimeout(500);
await p2.locator("#form").screenshot({ path: path.join(shots, "p4-phone-form.png") });
await p2.goto(page0 + "?inbox=" + encodeURIComponent(inbox) + "#owner");
await p2.fill("#key", KEY); await p2.click("#unlock");
await p2.waitForSelector("#desk:not([hidden])");
await p2.waitForSelector("#items .item .flags");
const overflow2 = await p2.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
ok(overflow2 <= 1, "owner desk fits a phone (" + overflow2 + "px over)");
await p2.waitForTimeout(600);
await p2.locator("#owner").screenshot({ path: path.join(shots, "p5-phone-owner.png") });

ok(problems.length === 0, "no page errors: " + problems.join(" | "));
await browser.close(); await mf.dispose(); site.close();
fs.rmSync(tmp, { recursive: true, force: true });
console.log("PAGE OK -", checks, "checks");
