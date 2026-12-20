import { createElement, lazy, useState, type ComponentType } from "react";

import { CODE_PREFETCH } from "@/lib/runtime-config";

const loaders = {
  AccountPage: () => import("@/pages/account-page").then((module) => ({ default: module.AccountPage })),
  ProjectsPage: () => import("@/pages/projects-page").then((module) => ({ default: module.ProjectsPage })),
  SettingsApiTokensPage: () => import("@/pages/settings-api-tokens-page").then((module) => ({ default: module.SettingsApiTokensPage })),
  SettingsAuditLogsPage: () => import("@/pages/settings-audit-logs-page").then((module) => ({ default: module.SettingsAuditLogsPage })),
  SettingsIamPage: () => import("@/pages/settings-iam-page").then((module) => ({ default: module.SettingsIamPage })),
  SettingsIamUserPage: () => import("@/pages/settings-iam-user-page").then((module) => ({ default: module.SettingsIamUserPage })),
  SettingsLayout: () => import("@/pages/settings-layout").then((module) => ({ default: module.SettingsLayout })),
  SettingsOverviewPage: () => import("@/pages/settings-overview-page").then((module) => ({ default: module.SettingsOverviewPage })),
  SettingsProjectDetailPage: () => import("@/pages/settings-project-detail-page").then((module) => ({ default: module.SettingsProjectDetailPage })),
  SettingsProjectsPage: () => import("@/pages/settings-projects-page").then((module) => ({ default: module.SettingsProjectsPage })),
  ComparisonPage: () => import("@/pages/comparison-page").then((module) => ({ default: module.ComparisonPage })),
  FindingsPage: () => import("@/pages/findings-page").then((module) => ({ default: module.FindingsPage })),
  ChangesPage: () => import("@/pages/changes-page").then((module) => ({ default: module.ChangesPage })),
  SourcesPage: () => import("@/pages/sources-page").then((module) => ({ default: module.SourcesPage })),
  SourceHistoryPage: () => import("@/pages/source-history-page").then((module) => ({ default: module.SourceHistoryPage })),
  ProjectInventoryPage: () => import("@/pages/project-inventory-page").then((module) => ({ default: module.ProjectInventoryPage })),
  RunDetailPage: () => import("@/pages/run-detail-page").then((module) => ({ default: module.RunDetailPage })),
  ProjectImportPage: () => import("@/pages/project-import-page").then((module) => ({ default: module.ProjectImportPage })),
  ProjectNotificationsPage: () => import("@/pages/project-notifications-page").then((module) => ({ default: module.ProjectNotificationsPage })),
  ProjectPoliciesPage: () => import("@/pages/project-policies-page").then((module) => ({ default: module.ProjectPoliciesPage })),
};

type RouteModule = keyof typeof loaders;
const pending = new Map<RouteModule, Promise<{ default: ComponentType }>>();
const prepared = new Map<RouteModule, ComponentType>();

function loadRoute(name: RouteModule): Promise<{ default: ComponentType }> {
  const existing = pending.get(name);
  if (existing) return existing;
  const promise = loaders[name]().then((module) => {
    prepared.set(name, module.default);
    return module;
  }).catch((error: unknown) => {
    pending.delete(name);
    throw error;
  });
  pending.set(name, promise);
  return promise;
}

export function lazyRoute(name: RouteModule) {
  const SuspendedRoute = lazy(() => loadRoute(name));
  return function PreparedRoute() {
    // Keep this choice stable for the mounted instance so later shell updates
    // never replace its component type and reset an operator's draft.
    const [ReadyRoute] = useState<ComponentType | null>(() => prepared.get(name) || null);
    return createElement(ReadyRoute || SuspendedRoute);
  };
}

function routeModules(pathname: string): RouteModule[] {
  if (pathname === "/account") return ["AccountPage"];
  if (pathname.startsWith("/settings")) {
    const page = pathname.includes("/tokens") ? "SettingsApiTokensPage"
      : pathname.includes("/audit") ? "SettingsAuditLogsPage"
        : pathname.includes("/general") || /^\/settings\/?$/.test(pathname) ? "SettingsOverviewPage"
          : /\/users\/[^/]+/.test(pathname) ? "SettingsIamUserPage"
            : /\/projects\/[^/]+/.test(pathname) ? "SettingsProjectDetailPage"
              : pathname.includes("/projects") ? "SettingsProjectsPage" : "SettingsIamPage";
    return ["SettingsLayout", page];
  }
  if (!pathname.startsWith("/projects")) return [];
  if (pathname.includes("/policies")) return ["ProjectPoliciesPage"];
  if (pathname.includes("/notifications")) return ["ProjectNotificationsPage"];
  if (pathname.includes("/comparisons/")) return ["ComparisonPage"];
  if (pathname.includes("/findings")) return ["FindingsPage"];
  if (pathname.includes("/inventory")) return ["ProjectInventoryPage"];
  if (pathname.includes("/sources/") && pathname.endsWith("/history")) return ["SourceHistoryPage"];
  if (pathname.includes("/sources")) return ["SourcesPage"];
  if (pathname.includes("/changes")) return ["ChangesPage"];
  if (pathname.includes("/runs/")) return ["RunDetailPage"];
  if (pathname.includes("/import")) return ["ProjectImportPage"];
  return ["ProjectsPage"];
}

/** Prepare public code for the route already requested, alongside session bootstrap.
 * This performs no data read and avoids serial layout/child Suspense waterfalls.
 */
export function prepareRequestedRoute(pathname: string): Promise<unknown> {
  return Promise.all(routeModules(pathname).map(loadRoute));
}

/** Code-only prefetch on explicit navigation intent; never fetches API data. */
export function prefetchRoute(pathname: string, authenticated = false): void {
  if (!authenticated || !CODE_PREFETCH) return;
  const connection = (navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }).connection;
  if (connection?.saveData || connection?.effectiveType === "2g" || connection?.effectiveType === "slow-2g") return;
  for (const name of routeModules(pathname)) void loadRoute(name).catch(() => undefined);
}
