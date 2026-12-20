import http from "node:http";
const now = "2026-12-20T12:00:00Z";
const project = {
  id: "00000000-0000-4000-8000-000000000001",
  name: "Synthetic security assessment / " + "LongProjectName".repeat(7),
  created_at: now,
};
const user = {
  id: "review-user",
  email: "synthetic@example.test",
  is_active: true,
  is_sysadmin: true,
  is_approved: true,
  approved_at: now,
  approved_by_user_id: null,
  ui_theme: "system",
};
const run = {
  id: "00000000-0000-4000-8000-000000000101",
  name: "Synthetic complete collection",
  description: "Fixture only; no real collection data",
  status: "COMPLETE",
  created_at: now,
  artifact_size: 1024,
  artifact_sha256: null,
  artifact_content_type: "application/x-ndjson",
  target_scope: {},
  ingest_progress: { line_offset: 4 },
  summary: {
    endpoints: 1,
    resources: 1,
    items: 1,
    errors: 0,
    actionable_issues: 0,
    connection_observations: 0,
  },
  collection_context: null,
};
const stats = {
  runs_total: 1,
  runs_complete: 1,
  runs_ingesting: 0,
  scope_runs: 1,
  endpoints: 1,
  shares: 1,
  items: 1,
  files: 1,
  directories: 0,
  file_types: 1,
  unique_hosts: 1,
  latest_run_at: now,
};
const security = {
  allow_self_registration: false,
  auth_require_csrf: true,
  auth_cookie_secure: false,
  allow_never_expiring_api_tokens: false,
  password_min_length: 14,
  password_require_lowercase: true,
  password_require_uppercase: true,
  password_require_number: true,
  password_require_special: false,
  auth_login_max_attempts: 5,
  auth_login_window_seconds: 60,
  auth_login_lockout_seconds: 60,
  default_api_token_expiry_days: 30,
};
http
  .createServer((req, res) => {
    const url = new URL(req.url, "http://api");
    const p = url.pathname;
    const cookie = req.headers.cookie || "";
    let status = 200,
      body;
    if (p === "/auth/refresh") {
      status = 401;
      body = { detail: "Sign in required" };
    } else if (p === "/auth/registration-settings") body = { ...security, sso_enabled: false };
    else if (p === "/auth/me") {
      if (cookie.includes("fixture_session=1")) body = user;
      else {
        status = 401;
        body = { detail: "Sign in required" };
      }
    } else if (p === "/auth/login") {
      body = { user };
      res.setHeader("Set-Cookie", [
        "fixture_session=1; Path=/; HttpOnly; SameSite=Lax",
        "share_sentinel_csrf=fixture; Path=/; SameSite=Lax",
      ]);
    } else if (p === "/auth/logout" || p === "/auth/logout-all") {
      body = { ok: true };
      res.setHeader("Set-Cookie", "fixture_session=; Path=/; Max-Age=0");
    } else if (p === "/projects") body = [project];
    else if (p === "/projects/00000000-0000-4000-8000-000000000001") body = project;
    else if (
      p ===
      "/projects/00000000-0000-4000-8000-000000000001/comparisons/00000000-0000-4000-8000-000000000201"
    )
      body = {
        id: "00000000-0000-4000-8000-000000000201",
        project_id: "00000000-0000-4000-8000-000000000001",
        source_id: null,
        algorithm_current: true,
        algorithm_version: "resource-evidence-v3",
        state: "complete",
        baseline_run: {
          id: "00000000-0000-4000-8000-000000000102",
          name: "Synthetic baseline",
          created_at: now,
          status: "COMPLETE",
        },
        current_run: {
          id: "00000000-0000-4000-8000-000000000101",
          name: "Synthetic current",
          created_at: now,
          status: "COMPLETE",
        },
        summary: {
          appeared: 0,
          disappeared: 0,
          changed: 0,
          indeterminate: 0,
          total: 0,
          item_churn_computed: true,
          resource_summary_exact: false,
        },
        compatibility: {
          status: "partial",
          structural_interpretable: false,
          content_interpretable: false,
          access_context_comparable: false,
          access_interpretable: false,
          reasons: ["Synthetic bounded coverage"],
        },
      };
    else if (p.endsWith("/coverage"))
      body = {
        comparison_id: "00000000-0000-4000-8000-000000000201",
        source_id: null,
        conclusions_available: false,
        baseline: null,
        current: null,
        observed_count_deltas: { endpoints: null, resources: null, items: null },
        limitations: ["Synthetic retained coverage only"],
      };
    else if (p.endsWith("/resource-changes"))
      body = {
        items: [],
        next_cursor: null,
        algorithm_version: "resource-evidence-v3",
        algorithm_current: true,
      };
    else if (p.endsWith("/item-changes"))
      body = {
        items: [],
        next_cursor: null,
        comparison_state: "complete",
        algorithm_current: true,
        interpretation: { exact: false, limitations: ["Synthetic retained coverage only"] },
      };
    else if (p.endsWith("/my-role")) body = { role: "admin" };
    else if (p.endsWith("/inventory/stats")) body = stats;
    else if (p.endsWith("/inventory/extensions"))
      body = { items: [{ ext: ".txt", count: 1 }], counts_are_lower_bounds: false };
    else if (p.endsWith("/runs")) body = { items: [run], next_cursor: null };
    else if (p.endsWith("/runs/00000000-0000-4000-8000-000000000101")) body = run;
    else if (p.endsWith("/activity"))
      body = {
        items: [
          {
            id: 1,
            ts: now,
            action: "INGEST_COMPLETED",
            metadata: { line_offset: 4, counts: run.summary },
          },
        ],
        next_cursor: null,
      };
    else if (p.endsWith("/diff"))
      body = {
        available: false,
        baseline_run_id: null,
        current_run_id: "00000000-0000-4000-8000-000000000101",
      };
    else if (p.endsWith("/inventory/investigations"))
      body = { items: [], truncated: false, max_items: 200 };
    else if (p.endsWith("/inventory/items"))
      body = {
        items: [
          {
            id: 1,
            run_id: "00000000-0000-4000-8000-000000000101",
            run_name: run.name,
            endpoint_key: "synthetic.test:445",
            hostname: "synthetic",
            ip: "192.0.2.1",
            resource_name: "Documents",
            access_level: "READ",
            access_capabilities: null,
            share_type: "disk",
            resource_type: "share",
            provider: "smb",
            path: "\\\\synthetic.test\\Documents\\" + "long-path-".repeat(15) + "example.txt",
            name: "example.txt",
            is_dir: false,
            size_bytes: 1024,
            mtime: now,
            deleted: false,
          },
        ],
        next_cursor: null,
      };
    else if (
      p.endsWith("/inventory/resources") ||
      p.endsWith("/inventory/endpoints") ||
      p.endsWith("/errors") ||
      p.endsWith("/findings") ||
      p.endsWith("/sources") ||
      p.endsWith("/comparisons")
    )
      body = {
        items: [],
        next_cursor: null,
        summary: { open: 0, acknowledged: 0, accepted_risk: 0, resolved: 0, total: 0 },
      };
    else if (p.endsWith("/finding-policies"))
      body = {
        items: [{ id: "sample", version: 1, title: "Synthetic policy", severity: "low", enabled: true }],
      };
    else if (p === "/settings/overview")
      body = {
        security,
        users: { total: 1, active: 1, pending: 0, sysadmins: 1 },
        tokens: { total: 0, active: 0, revoked: 0, never_expires: 0, last_active_at: null },
        projects: { total: 1 },
        recent_audit: [],
      };
    else {
      status = 404;
      body = { detail: "Unimplemented fixture" };
    }
    setTimeout(() => {
      res.writeHead(status, {
        "Content-Type": "application/json",
        "Cache-Control": "private, no-store",
      });
      res.end(JSON.stringify(body));
    }, 80);
  })
  .listen(8000, "0.0.0.0");
