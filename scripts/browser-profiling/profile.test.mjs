import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import vm from "node:vm";
import { LIMITS, Profile, sanitize, statistics, summarize } from "./profile.mjs";
import { installProbe } from "./probe.mjs";

const row = {
  kind: "navigation",
  engine: "chromium",
  variant: "current",
  route: "inventory",
  mode: "cold-context",
  sample: 0,
  lcp_ms: null,
  visibility: "visible",
};
function temporary(run) {
  const path = mkdtempSync(join(tmpdir(), "ss-browser-test-"));
  try {
    run(path);
  } finally {
    rmSync(path, { recursive: true, force: true });
  }
}

test("sample allowlist drops raw URLs, credentials, payloads and event targets", () => {
  const safe = sanitize(
    {
      ...row,
      url: "https://synthetic.invalid/private",
      cookie: "SYNTHETIC_SECRET",
      target: "SYNTHETIC_PATH",
      body: "SYNTHETIC_BODY",
    },
    ["current"],
  );
  assert.deepEqual(safe, row);
  assert.doesNotMatch(JSON.stringify(safe), /SYNTHETIC|https:/);
});

test("invalid metrics and identity enums are rejected instead of redacted into apparent success", () => {
  for (const value of [-1, Infinity, NaN, true, "100"])
    assert.throws(() => sanitize({ ...row, lcp_ms: value }, ["current"]));
  assert.throws(() => sanitize({ ...row, route: "/private/path" }, ["current"]));
  assert.throws(() => sanitize(row, ["another"]));
  assert.throws(() => sanitize({ ...row, support: { lcp: "false" } }, ["current"]));
});

test("unsupported/null metrics remain unknown, and threshold-censored events are not zero filled", () => {
  assert.equal(sanitize(row, ["current"]).lcp_ms, null);
  assert.deepEqual(statistics([{ value: null }, { value: 16 }, { value: 24 }], "value"), {
    n: 2,
    missing_or_censored: 1,
    min: 16,
    median: 20,
    p95: 24,
    max: 24,
  });
  assert.deepEqual(statistics([{ value: null }], "value"), {
    n: 0,
    missing_or_censored: 1,
    min: null,
    median: null,
    p95: null,
    max: null,
  });
  assert.equal(statistics([{ value: 12 }, { value: 1 }, { value: 5 }], "value").p95, 12);
});

test("summary preserves observed event sample sizes separately from document counts and failures", () => {
  const result = summarize([
    row,
    {
      ...row,
      kind: "interaction",
      action_settled_ms: 500,
      event_duration_max_ms: null,
      event_status: "no-entry-at-16ms",
    },
    { ...row, kind: "failure" },
  ]);
  assert.equal(result.length, 1);
  assert.equal(result[0].n_documents, 1);
  assert.equal(result[0].n_interactions, 1);
  assert.equal(result[0].interaction.event_duration_max_ms.n, 0);
  assert.equal(result[0].event_status_counts["no-entry-at-16ms"], 1);
});

test("row/byte caps produce partial profiles and explicit omissions", () =>
  temporary((path) => {
    const profile = new Profile(path, {}, ["current"], { ...LIMITS, rows: 1 });
    assert.equal(profile.write(row), true);
    assert.equal(profile.write(row), false);
    profile.finish();
    const manifest = JSON.parse(readFileSync(path + "/manifest.json"));
    assert.equal(manifest.status, "partial");
    assert.equal(manifest.samples.rows, 1);
    assert.equal(manifest.samples.omitted, 1);
  }));

test("oversized rows are omitted and do not consume the manifest reserve", () =>
  temporary((path) => {
    const profile = new Profile(path, {}, ["current"], { ...LIMITS, row_bytes: 10 });
    assert.equal(profile.write(row), false);
    profile.finish();
    assert.equal(statSync(path + "/samples.ndjson").size, 0);
    assert.equal(JSON.parse(readFileSync(path + "/manifest.json")).samples.omitted, 1);
  }));

test("final profiles have private files, seven-day retention and bounded summary/hash", () =>
  temporary((path) => {
    const profile = new Profile(path, { driver: "playwright-browser" }, ["current"]);
    profile.write(row);
    profile.finish();
    profile.finish();
    const manifest = JSON.parse(readFileSync(path + "/manifest.json"));
    assert.equal(manifest.status, "complete");
    assert.equal(new Date(manifest.expires_at) - new Date(manifest.created_at), 7 * 86400000);
    assert.match(manifest.metadata.sample_sha256, /^[0-9a-f]{64}$/);
    assert.ok(statSync(path + "/manifest.json").size <= LIMITS.manifest_bytes);
    assert.equal(statSync(path + "/manifest.json").mode & 0o777, 0o600);
    assert.equal(statSync(path + "/samples.ndjson").mode & 0o777, 0o600);
  }));

test("explicit interruption cannot become a complete profile", () =>
  temporary((path) => {
    const profile = new Profile(path, {}, ["current"]);
    profile.write(row);
    profile.finish(true);
    assert.equal(JSON.parse(readFileSync(path + "/manifest.json")).status, "interrupted");
  }));

test("existing and dangling manifest/sample symlinks are refused without following targets", () => {
  for (const file of ["manifest.json", "samples.ndjson"])
    temporary((path) => {
      symlinkSync(path + "/missing-target", path + "/" + file);
      assert.throws(() => new Profile(path, {}, ["current"]));
    });
  temporary((path) => {
    writeFileSync(path + "/keep", "preserve");
    symlinkSync(path + "/keep", path + "/manifest.pending");
    assert.throws(() => new Profile(path, {}, ["current"]));
    assert.equal(readFileSync(path + "/keep", "utf8"), "preserve");
  });
});

test("manifest byte budget refuses oversized metadata before creating an apparent successful manifest", () =>
  temporary((path) => {
    assert.throws(() => new Profile(path, { excess: "x".repeat(LIMITS.manifest_bytes) }, ["current"]));
  }));

function probe(types) {
  const handlers = {},
    observers = [],
    performance = {
      now: () => 100,
      setResourceTimingBufferSize() {},
      addEventListener: (type, fn) => (handlers[type] = fn),
      getEntriesByType: () => [],
      getEntriesByName: () => [],
    };
  class Observer {
    static supportedEntryTypes = types;
    constructor(callback) {
      this.callback = callback;
      observers.push(this);
    }
    observe(options) {
      this.options = options;
    }
  }
  const context = {
    window: {},
    document: { visibilityState: "visible" },
    PerformanceObserver: Observer,
    performance,
    addEventListener: (type, fn) => (handlers[type] = fn),
    URL,
  };
  vm.runInNewContext(`(${installProbe.toString()})()`, context);
  return { tool: context.window.__browserTiming, handlers, observers, performance };
}
test("probe records advertised support and trusted-key input without inventing unsupported API observations", () => {
  const p = probe([]);
  p.tool.arm();
  p.handlers.keydown({ isTrusted: false, timeStamp: 90 });
  assert.equal(p.tool.collect().action_settled_ms, null);
  p.handlers.keydown({ isTrusted: true, timeStamp: 90 });
  p.performance.now = () => 190;
  const result = p.tool.collect();
  assert.equal(result.action_settled_ms, 100);
  assert.equal(result.event_entries, null);
  assert.equal(result.longtask_count, null);
  assert.equal(result.lcp_ms, null);
});

test("probe bounds event buffers and reports resource timing overflow", () => {
  const p = probe(["event"]);
  assert.equal(p.observers[0].options.durationThreshold, 16);
  p.observers[0].callback({
    getEntries: () =>
      Array.from({ length: 257 }, () => ({
        startTime: 90,
        duration: 16,
        processingStart: 91,
        processingEnd: 92,
        interactionId: 1,
      })),
  });
  p.handlers.resourcetimingbufferfull();
  assert.equal(p.tool.collect().observer_omitted, 2);
});
