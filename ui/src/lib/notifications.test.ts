import { describe, expect, it } from "vitest";

import { deliveriesResponse, destinationResponse, statusResponse } from "@/lib/notifications";

describe("public notification response projection", () => {
  it("keeps additive private fields out of retained page data", () => {
    const timestamp = "2026-12-20T12:00:00Z";
    const destination = destinationResponse({
      id: "destination",
      label: "Operations",
      kind: "webhook",
      target_hint: "https://approved.example",
      enabled: true,
      revision: 1,
      created_at: timestamp,
      updated_at: timestamp,
      signing_secret: "synthetic-private-value",
      target: "synthetic-private-value",
    });
    const status = statusResponse({
      encryption_configured: true,
      webhook_configured: true,
      email_configured: false,
      dispatcher_healthy: false,
      dispatcher_last_seen_at: null,
      history_days: 30,
      delivery_counts: {},
      semantics: "at_least_once",
      max_event_age_days: 7,
      smtp_password: "synthetic-private-value",
    });
    const history = deliveriesResponse({
      items: [
        {
          id: "delivery",
          event_id: "event",
          destination_id: "destination",
          destination_label: "Operations",
          kind: "finding.created",
          state: "dead",
          attempts: 8,
          redrives: 0,
          revision: 1,
          next_attempt_at: timestamp,
          created_at: timestamp,
          finished_at: timestamp,
          last_error_code: null,
          raw_payload: "synthetic-private-value",
        },
      ],
      next_cursor: null,
      credentials: "synthetic-private-value",
    });
    expect(JSON.stringify({ destination, status, history })).not.toContain("synthetic-private-value");
    expect(destination.target_hint).toBe("https://approved.example");
    expect(history.items[0].state).toBe("dead");
  });
});
