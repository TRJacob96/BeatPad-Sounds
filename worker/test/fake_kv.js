// A stand-in for a Workers KV namespace that keeps the real limits, so the tests catch
// mistakes that would only show up on Cloudflare.
export class FakeKV {
  constructor() {
    this.data = new Map();
    this.now = Date.now();
    this.ops = { get: 0, put: 0, delete: 0, list: 0 };
  }

  tick(seconds) { this.now += seconds * 1000; }

  live(key) {
    const item = this.data.get(key);
    if (!item) return null;
    if (item.expires && item.expires <= this.now) { this.data.delete(key); return null; }
    return item;
  }

  async get(key, type = "text") {
    this.ops.get++;
    const item = this.live(key);
    if (!item) return null;
    if (type === "arrayBuffer") return item.value.slice(0).buffer ? item.value.slice(0).buffer : item.value;
    const text = new TextDecoder().decode(item.value);
    return type === "json" ? JSON.parse(text) : text;
  }

  async put(key, value, options = {}) {
    this.ops.put++;
    if (Buffer.byteLength(key) > 512) throw new Error("KV key longer than 512 bytes");
    let bytes;
    if (typeof value === "string") bytes = new TextEncoder().encode(value);
    else if (value instanceof Uint8Array) bytes = new Uint8Array(value);
    else if (value instanceof ArrayBuffer) bytes = new Uint8Array(value.slice(0));
    else throw new Error("KV values must be strings or bytes");
    if (bytes.length > 25 * 1024 * 1024) throw new Error("KV value over 25 MB");
    if (options.expirationTtl !== undefined && options.expirationTtl < 60) throw new Error("KV expirationTtl must be at least 60");
    let metadata = null;
    if (options.metadata !== undefined) {
      if (Buffer.byteLength(JSON.stringify(options.metadata)) > 1024) throw new Error("KV metadata over 1024 bytes");
      metadata = JSON.parse(JSON.stringify(options.metadata));
    }
    this.data.set(key, {
      value: bytes, metadata,
      expires: options.expirationTtl ? this.now + options.expirationTtl * 1000 : null,
      ttl: options.expirationTtl || null,
    });
  }

  async delete(key) {
    this.ops.delete++;
    this.data.delete(key);
  }

  async list({ prefix = "", limit = 1000, cursor } = {}) {
    this.ops.list++;
    const names = [...this.data.keys()].filter((k) => k.startsWith(prefix) && this.live(k)).sort();
    const start = cursor ? Number(cursor) : 0;
    const page = names.slice(start, start + limit);
    const done = start + limit >= names.length;
    return {
      keys: page.map((name) => ({ name, metadata: this.live(name).metadata || undefined })),
      list_complete: done,
      cursor: done ? undefined : String(start + limit),
    };
  }

  ttlOf(key) { const i = this.data.get(key); return i ? i.ttl : undefined; }
  has(key) { return !!this.live(key); }
}
