import { chromium, firefox, webkit } from "playwright";
import { existsSync, readFileSync } from "node:fs";
import { installProbe } from "./probe.mjs";
import { Profile, sha256 } from "./profile.mjs";
const config = JSON.parse(readFileSync("/input/config.json", "utf8"));
if (
  !Array.isArray(config.variants) ||
  config.variants.length < 1 ||
  config.variants.length > 3 ||
  config.variants.some(
    (v, i) =>
      !/^v[0-2]$/.test(v.alias) ||
      v.alias !== `v${i}` ||
      v.origin !== `http://ui-${i}:3000` ||
      !/^[a-z][a-z0-9-]{0,23}$/.test(v.label) ||
      !/^sha256:[0-9a-f]{64}$/.test(v.image_id) ||
      !/^[0-9a-f]{40}$/.test(v.source_revision),
  ) ||
  new Set(config.variants.map((v) => v.label)).size !== config.variants.length ||
  !/^sha256:[0-9a-f]{64}$/.test(config.browser_image_id) ||
  !/^sha256:[0-9a-f]{64}$/.test(config.fixture_image_id) ||
  !/^[0-9a-f]{64}$/.test(config.profile_format_sha256) ||
  !Number.isInteger(config.repetitions) ||
  config.repetitions < 1 ||
  config.repetitions > 5 ||
  !Number.isInteger(config.deadline_seconds) ||
  config.deadline_seconds < 15 ||
  config.deadline_seconds > 900 ||
  typeof config.smoke !== "boolean" ||
  !["x86_64", "amd64"].includes(config.host_architecture) ||
  !Array.isArray(config.engines) ||
  config.engines.length < 1 ||
  config.engines.length > 3 ||
  new Set(config.engines).size !== config.engines.length ||
  config.engines.some((x) => !["chromium", "firefox", "webkit"].includes(x))
)
  throw Error("Unsupported local profiling configuration");
const smoke = config.smoke,
  repeats = smoke ? 1 : config.repetitions;
const P = "00000000-0000-4000-8000-000000000001",
  R = "00000000-0000-4000-8000-000000000101",
  C = "00000000-0000-4000-8000-000000000201";
const variants = config.variants.map((v) => [v.label, v.origin]);
const routes = [
  ["login", "/"],
  ["dashboard", `/projects/${P}/overview`],
  ["inventory", `/projects/${P}/inventory`],
  ["run", `/projects/${P}/runs/${R}`],
  ["findings", `/projects/${P}/findings`],
  ["comparison", `/projects/${P}/comparisons/${C}`],
];
const engines = {},
  deadline = Date.now() + config.deadline_seconds * 1000;
let stopped = false,
  interrupted = false;
process.on("SIGTERM", () => (stopped = true));
process.on("SIGINT", () => (stopped = true));
const sourceFiles = [
  "measure.mjs",
  "probe.mjs",
  "fixture-api.mjs",
  "profile.mjs",
  "run.py",
  "package-lock.json",
];
const metadata = {
  driver: "playwright-browser",
  mode: smoke ? "validation-smoke" : "small-cohort",
  harness_node: process.version,
  engines,
  data_seed: "share-sentinel-browser-fixture-v1",
  source_sha256: Object.fromEntries([
    ...sourceFiles.map((name) => [name, sha256(readFileSync(new URL(name, import.meta.url)))]),
    ["profile_format.py", config.profile_format_sha256],
  ]),
  runtime_images: {
    variants: config.variants.map(({ label, image_id, source_revision }) => ({
      label,
      image_id,
      source_revision,
    })),
    browser: config.browser_image_id,
    fixture: config.fixture_image_id,
  },
  conditions: {
    viewport: [1440, 1000],
    device_scale_factor: 1,
    locale: "en-US",
    timezone: "UTC",
    color_scheme: "light",
    host_architecture: config.host_architecture,
    browser_container_cpus: 2,
    browser_container_memory_mib: 2048,
    api_fixed_delay_ms: 80,
    api_quiet_window_ms: 100,
    network: "owned internal Docker network; no host ports or remote target",
    cpu_throttle: "no CDP throttle; shared host; two-CPU container ceiling",
    cold: "new browser context; no HTTP cache/storage reuse; browser process and OS/server caches not flushed",
    warm: "same-context canonical document navigation after cold interaction; public assets may be reused, API is no-store",
    cohort_repetitions: repeats,
    fixture_rows: { runs: 1, inventory_items: 1, findings: 0, resource_changes: 0 },
  },
  limitations: [
    "Synthetic fixed-delay API, one sequential user and small UI payloads; not backend throughput, customer capacity or SLO evidence.",
    "Image source revisions are operator declarations, not attestations. Framework/runtime changes are not isolated causal effects.",
    "Shared host interference and n<=5 prevent statistical confidence. Empirical nearest-rank p95 equals max for these sample sizes; median uses the conventional midpoint.",
    "EventTiming threshold16ms has quantized durations; missing entries are censored observations, never zero latency. This is not INP.",
    "Input-to-settled includes debounce, asynchronous fixture requests, a100ms quiet window and automation observation overhead.",
    "Visible/settled route readiness includes automation observation; document LCP is captured before input and is not SPA-ready time.",
    "ResourceTiming transferSize is a browser-reported estimate, not packet-captured wire bytes. Request events can include public cache hits; cross-engine accounting can differ.",
    "HTTP secure_context support is recorded. Long Tasks support is measured; its W3C draft is discontinued. No target, attribution, URL, body, credentials or user text is persisted.",
  ],
};
const profile = new Profile(
  "/proof",
  metadata,
  variants.map(([label]) => label),
);
async function quiet(page, state) {
  for (let i = 0; i < 200; i++) {
    if (state.inflight.size === 0 && Date.now() - state.last >= 100) return;
    await page.waitForTimeout(10);
  }
  throw Error("quiet timeout");
}
async function frames(page) {
  await page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
  );
}
async function routeReady(page, name) {
  if (name === "login") await page.getByLabel("Email", { exact: true }).waitFor();
  else if (name === "dashboard" || name === "run")
    await page
      .getByRole("heading", { name: "Synthetic complete collection", exact: true })
      .first()
      .waitFor();
  else if (name === "inventory") {
    await page.getByRole("heading", { name: "Files & Folders", exact: true }).waitFor();
    await page.getByText("example.txt", { exact: true }).first().waitFor();
  } else if (name === "findings") {
    await page.getByRole("heading", { name: "Findings", exact: true }).waitFor();
    await page.getByText("No findings in view", { exact: true }).waitFor();
  } else {
    await page.getByRole("heading", { name: /^Synthetic baseline.*Synthetic current$/ }).waitFor();
    await page.getByLabel("Search resources", { exact: true }).waitFor();
  }
}
function classify(request) {
  const path = new URL(request.url()).pathname;
  return path.startsWith("/api/") ? "api" : path.startsWith("/assets/") ? "asset" : "other";
}
async function interact(page, name, base, state) {
  let field, response;
  if (name === "run") field = page.getByRole("tab", { name: "Diagnostics", exact: true });
  else if (name === "login") field = page.getByLabel("Email", { exact: true });
  else if (name === "dashboard") field = page.getByPlaceholder("Name or note", { exact: true });
  else if (name === "inventory")
    field = page.getByPlaceholder("Search file, path, library, share, site, or host", { exact: true });
  else if (name === "findings")
    field = page.getByPlaceholder("Title, resource, or policy", { exact: true });
  else field = page.getByLabel("Search resources", { exact: true });
  await field.focus();
  const before = state.api;
  await page.evaluate(() => window.__browserTiming.arm());
  if (!["run", "login"].includes(name)) {
    response = page.waitForResponse(
      (r) => {
        const u = new URL(r.url());
        return (
          u.origin === base &&
          (name === "inventory"
            ? /^search~"s"$/.test(u.searchParams.get("query_dsl") || "")
            : u.searchParams.get("q") === "s") &&
          (name === "dashboard"
            ? u.pathname.endsWith("/runs")
            : name === "inventory"
              ? u.pathname.endsWith("/inventory/items")
              : name === "findings"
                ? u.pathname.endsWith("/findings")
                : u.pathname.endsWith("/resource-changes"))
        );
      },
      { timeout: 10000 },
    );
  }
  await field.press(name === "run" ? "Enter" : "s");
  if (response) await response;
  if (name === "run") {
    await page.getByRole("tab", { name: "Diagnostics", exact: true }).evaluate((el) => {
      if (el.getAttribute("aria-selected") !== "true") throw Error("Diagnostics tab not selected");
    });
    await page
      .getByText(/^No (Collection Issues|Connection Observations|Diagnostics) In View$/)
      .waitFor();
  } else if (name === "login") {
    if ((await field.inputValue()) !== "s") throw Error("Input contract");
  } else {
    await page.waitForFunction(() =>
      Array.from(
        document.querySelectorAll(
          '[aria-label="Loading inventory"], [aria-label="Loading server-filtered runs"], [aria-label="Loading findings"], [aria-label="Loading resource changes"]',
        ),
      ).every((el) => el.getClientRects().length === 0),
    );
  }
  await quiet(page, state);
  await frames(page);
  return {
    ...(await page.evaluate(() => window.__browserTiming.collect())),
    action_api_requests: state.api - before,
  };
}
try {
  for (const engine of config.engines) {
    const type = { chromium, firefox, webkit }[engine];
    const browser = await type.launch({ headless: true });
    engines[engine] = browser.version();
    try {
      for (let sample = 0; sample < repeats; sample++) {
        const order = [
          ...variants.slice(sample % variants.length),
          ...variants.slice(0, sample % variants.length),
        ];
        for (const [variant, base] of order)
          for (const [name, path] of routes) {
            if (stopped || existsSync("/proof/STOP") || Date.now() > deadline) {
              interrupted = true;
              throw Error("stop");
            }
            const context = await browser.newContext({
              viewport: { width: 1440, height: 1000 },
              deviceScaleFactor: 1,
              locale: "en-US",
              timezoneId: "UTC",
              colorScheme: "light",
              serviceWorkers: "block",
            });
            await context.addInitScript(installProbe);
            if (name !== "login")
              await context.addCookies([{ name: "fixture_session", value: "1", url: base }]);
            const page = await context.newPage();
            page.setDefaultTimeout(10000);
            page.setDefaultNavigationTimeout(15000);
            const state = {
              api: 0,
              asset: 0,
              other: 0,
              last: Date.now(),
              inflight: new Set(),
              httpErrors: 0,
              pageErrors: 0,
              outside: 0,
            };
            page.on("pageerror", () => state.pageErrors++);
            page.on("request", (req) => {
              if (new URL(req.url()).origin !== base) state.outside++;
              const kind = classify(req);
              state[kind]++;
              state.inflight.add(req);
              state.last = Date.now();
            });
            const finished = (req) => {
              state.inflight.delete(req);
              state.last = Date.now();
            };
            page.on("requestfinished", finished);
            page.on("requestfailed", finished);
            page.on("response", (res) => {
              if (res.status() < 400) return;
              const p = new URL(res.url()).pathname;
              if (
                name === "login" &&
                ["/api/auth/me", "/api/auth/refresh"].includes(p) &&
                res.status() === 401
              )
                return;
              state.httpErrors++;
            });
            let activeMode = "cold-context";
            try {
              for (const mode of smoke ? ["cold-context"] : ["cold-context", "warm-navigation"]) {
                activeMode = mode;
                const header = { variant, engine, route: name, mode, sample };
                state.api =
                  state.asset =
                  state.other =
                  state.httpErrors =
                  state.pageErrors =
                  state.outside =
                    0;
                state.inflight.clear();
                state.last = Date.now();
                await page.bringToFront();
                await page.goto(base + path, { waitUntil: "domcontentloaded" });
                await routeReady(page, name);
                const visible = await page.evaluate(() => performance.now());
                await quiet(page, state);
                await frames(page);
                const settled = await page.evaluate(() => performance.now());
                const data = await page.evaluate(() => window.__browserTiming.collect());
                if (
                  state.outside ||
                  state.httpErrors ||
                  state.pageErrors ||
                  data.observer_omitted ||
                  data.visibility !== "visible"
                ) {
                  profile.failed++;
                  profile.write({
                    ...header,
                    kind: "failure",
                    failure_code: state.outside
                      ? "outside-origin-request"
                      : state.httpErrors
                        ? "unexpected-http-status"
                        : state.pageErrors
                          ? "page-javascript-error"
                          : "observer-overflow",
                    http_errors: state.httpErrors,
                    page_errors: state.pageErrors,
                  });
                  continue;
                }
                profile.write({
                  ...header,
                  kind: "navigation",
                  visible_ready_ms: visible,
                  settled_ready_ms: settled,
                  ...data,
                  api_requests: state.api,
                  asset_requests: state.asset,
                  other_requests: state.other,
                  http_errors: 0,
                  page_errors: 0,
                });
                const action = await interact(page, name, base, state);
                if (
                  state.outside ||
                  state.httpErrors ||
                  state.pageErrors ||
                  action.observer_omitted ||
                  action.visibility !== "visible" ||
                  action.action_settled_ms === null
                )
                  throw Error("Interaction observation contract");
                profile.write({
                  ...header,
                  kind: "interaction",
                  ...action,
                  event_status: !action.support.event
                    ? "unsupported"
                    : action.event_entries
                      ? "observed"
                      : "no-entry-at-16ms",
                });
              }
            } catch {
              profile.failed++;
              profile.write({
                variant,
                engine,
                route: name,
                mode: activeMode,
                sample,
                kind: "failure",
                failure_code: "route-or-interaction-contract",
                http_errors: state.httpErrors,
                page_errors: state.pageErrors,
              });
            } finally {
              await context.close();
              profile.manifest("in_progress");
            }
          }
      }
    } finally {
      await browser.close();
    }
  }
} catch {
  if (!interrupted) profile.failed++;
} finally {
  profile.finish(interrupted);
  console.log(
    JSON.stringify({
      rows: profile.rows.length,
      failed: profile.failed,
      omitted: profile.omitted,
      interrupted,
    }),
  );
}
if (interrupted || profile.failed || profile.omitted) process.exitCode = 1;
