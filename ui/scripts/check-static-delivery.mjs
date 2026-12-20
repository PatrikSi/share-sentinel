import assert from "node:assert/strict";

// Run against an isolated production UI image, without credentials or API reads:
// node scripts/check-static-delivery.mjs http://localhost:3000
const base = new URL(process.argv[2] || "http://localhost:3000");
const gzipEnabled = process.env.STATIC_ASSET_GZIP !== "off";
const checks = [];
function security(response) {
  assert.match(response.headers.get("content-security-policy") || "", /frame-ancestors 'none'/);
  assert.equal(response.headers.get("x-content-type-options"), "nosniff");
  assert.equal(response.headers.get("x-frame-options"), "DENY");
  assert.ok(response.headers.get("referrer-policy"));
  assert.ok(response.headers.get("permissions-policy"));
}
async function get(path, headers = {}) {
  const response = await fetch(new URL(path, base), { headers, signal: AbortSignal.timeout(10_000) });
  security(response);
  checks.push({ path, status: response.status, headers: Object.fromEntries(response.headers) });
  return response;
}
const shell = await get("/index.html", { "Accept-Encoding": "gzip" });
assert.equal(shell.status, 200);
const html = await shell.text();
for (const path of ["/index.html", "/projects/synthetic/overview", "/runtime-config.js", "/startup-check.js"]) {
  const response = await get(path, { "Accept-Encoding": "gzip" });
  assert.equal(response.status, 200);
  assert.match(response.headers.get("cache-control") || "", /no-cache/);
  assert.equal(response.headers.get("content-encoding"), null);
  await response.arrayBuffer();
}
const assets = [...new Set([...html.matchAll(/(?:src|href)="(\/assets\/[^"?]+\.(?:js|css))"/g)].map((match) => match[1]))];
assert.ok(assets.some((asset) => asset.endsWith(".js")));
assert.ok(assets.some((asset) => asset.endsWith(".css")));
for (const path of assets) {
  const identity = await get(path, { "Accept-Encoding": "identity" });
  const original = new Uint8Array(await identity.arrayBuffer());
  assert.equal(identity.status, 200);
  assert.equal(identity.headers.get("content-encoding"), null);
  assert.match(identity.headers.get("cache-control") || "", /max-age=\d{7,}/);
  if (gzipEnabled) assert.match(identity.headers.get("vary") || "", /Accept-Encoding/i);
  const etag = identity.headers.get("etag");
  assert.ok(etag);
  const compressed = await get(path, { "Accept-Encoding": "gzip" });
  assert.equal(compressed.status, 200);
  assert.deepEqual(new Uint8Array(await compressed.arrayBuffer()), original);
  assert.equal(compressed.headers.get("content-encoding"), gzipEnabled ? "gzip" : null);
  if (gzipEnabled) assert.match(compressed.headers.get("vary") || "", /Accept-Encoding/i);
  const conditional = await get(path, { "Accept-Encoding": "identity", "If-None-Match": etag });
  assert.equal(conditional.status, 304);
  if (gzipEnabled) assert.match(conditional.headers.get("vary") || "", /Accept-Encoding/i);
}
const missing = await get("/assets/does-not-exist.js", { "Accept-Encoding": "gzip" });
assert.equal(missing.status, 404);
assert.equal(missing.headers.get("content-encoding"), null);
for (const [path, name] of [["/third-party-licenses.txt", "react-dom"], ["/third-party-css-licenses.txt", "Tailwind CSS"]]) {
  const response = await get(path);
  assert.equal(response.status, 200);
  const notice = await response.text();
  assert.ok(notice.includes(name));
  assert.ok(notice.includes("MIT License"));
  assert.ok(notice.includes("Permission is hereby granted"));
  assert.ok(!notice.includes('<html'));
}
console.log(JSON.stringify({ base: base.origin, gzipEnabled, checks }, null, 2));
