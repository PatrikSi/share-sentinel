// Installed in each fresh document, never persisted to the product or its storage.
export function installProbe() {
  const types = PerformanceObserver.supportedEntryTypes || [];
  const support = {
    lcp: types.includes("largest-contentful-paint"),
    event: types.includes("event"),
    longtask: types.includes("longtask"),
    secure_context: window.isSecureContext,
  };
  const store = { lcp: null, events: [], tasks: [], omitted: 0, actionStart: null };
  const append = (key, value) => {
    if (store[key].length < 256) store[key].push(value);
    else store.omitted++;
  };
  if (support.lcp)
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) store.lcp = entry.startTime;
    }).observe({ type: "largest-contentful-paint", buffered: true });
  if (support.event)
    new PerformanceObserver((list) => {
      for (const e of list.getEntries())
        append("events", {
          start: e.startTime,
          duration: e.duration,
          inputDelay: Math.max(0, e.processingStart - e.startTime),
          processing: Math.max(0, e.processingEnd - e.processingStart),
          interaction: e.interactionId || 0,
        });
    }).observe({ type: "event", buffered: true, durationThreshold: 16 });
  if (support.longtask)
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) append("tasks", { start: e.startTime, duration: e.duration });
    }).observe({ type: "longtask", buffered: true });
  performance.setResourceTimingBufferSize(512);
  performance.addEventListener("resourcetimingbufferfull", () => store.omitted++);
  addEventListener(
    "keydown",
    (event) => {
      if (window.__browserTimingArmed && event.isTrusted && store.actionStart === null)
        store.actionStart =
          Number.isFinite(event.timeStamp) &&
          event.timeStamp >= 0 &&
          event.timeStamp <= performance.now() + 1
            ? event.timeStamp
            : performance.now();
    },
    true,
  );
  window.__browserTiming = {
    support,
    arm() {
      store.actionStart = null;
      window.__browserTimingArmed = true;
    },
    collect() {
      const now = performance.now(),
        start = store.actionStart;
      const actionEvents = start === null ? [] : store.events.filter((e) => e.start >= start - 2);
      const actionTasks = start === null ? [] : store.tasks.filter((e) => e.start >= start);
      const nav = performance.getEntriesByType("navigation")[0];
      const resources = performance.getEntriesByType("resource");
      const assets = resources.filter((e) => new URL(e.name).pathname.startsWith("/assets/"));
      const api = resources.filter((e) => new URL(e.name).pathname.startsWith("/api/"));
      const max = (rows, key) => (rows.length ? Math.max(...rows.map((e) => e[key])) : null);
      return {
        visibility: document.visibilityState,
        support,
        lcp_ms: support.lcp ? store.lcp : null,
        fcp_ms: performance.getEntriesByName("first-contentful-paint")[0]?.startTime ?? null,
        dom_content_loaded_ms: nav?.domContentLoadedEventEnd ?? null,
        document_transfer_bytes: nav?.transferSize ?? null,
        asset_timing_count: assets.length,
        asset_transfer_bytes: assets.reduce((n, e) => n + e.transferSize, 0),
        asset_encoded_bytes: assets.reduce((n, e) => n + e.encodedBodySize, 0),
        asset_decoded_bytes: assets.reduce((n, e) => n + e.decodedBodySize, 0),
        api_timing_count: api.length,
        api_transfer_bytes: api.reduce((n, e) => n + e.transferSize, 0),
        api_duration_max_ms: max(api, "duration"),
        longtask_count: support.longtask ? store.tasks.length : null,
        longtask_total_ms: support.longtask ? store.tasks.reduce((n, e) => n + e.duration, 0) : null,
        longtask_max_ms: support.longtask ? max(store.tasks, "duration") : null,
        event_entries: support.event ? actionEvents.length : null,
        event_duration_max_ms: support.event ? max(actionEvents, "duration") : null,
        event_input_delay_max_ms: support.event ? max(actionEvents, "inputDelay") : null,
        event_processing_max_ms: support.event ? max(actionEvents, "processing") : null,
        event_interaction_count: support.event
          ? new Set(actionEvents.filter((e) => e.interaction > 0).map((e) => e.interaction)).size
          : null,
        action_longtask_count: support.longtask ? actionTasks.length : null,
        action_longtask_total_ms: support.longtask
          ? actionTasks.reduce((n, e) => n + e.duration, 0)
          : null,
        action_settled_ms: start === null ? null : now - start,
        observer_omitted: store.omitted,
      };
    },
  };
}
