import { Suspense, useEffect, useRef, type ReactElement } from "react";
import { Navigate, Route, Routes, useLocation, useParams } from "react-router-dom";

import { AppFooter } from "@/components/app-footer";
import { ProjectNav } from "@/components/project-nav";
import { StatePanel } from "@/components/state-panel";
import { TopNav } from "@/components/top-nav";
import { bootstrapSession, resetSession, useSession } from "@/lib/auth";
import { DashboardWorkspaceProvider } from "@/lib/dashboard-workspace";
import { NotificationDisclosureProvider } from "@/lib/notification-disclosure";
import { PolicyPublicationProvider } from "@/lib/policy-publication";
import { lazyRoute, prepareRequestedRoute } from "@/lib/route-modules";
import { LoginPage } from "@/pages/login-page";

const AccountPage = lazyRoute("AccountPage");
const ProjectsPage = lazyRoute("ProjectsPage");
const SettingsApiTokensPage = lazyRoute("SettingsApiTokensPage");
const SettingsAuditLogsPage = lazyRoute("SettingsAuditLogsPage");
const SettingsIamPage = lazyRoute("SettingsIamPage");
const SettingsIamUserPage = lazyRoute("SettingsIamUserPage");
const SettingsLayout = lazyRoute("SettingsLayout");
const SettingsOverviewPage = lazyRoute("SettingsOverviewPage");
const SettingsProjectDetailPage = lazyRoute("SettingsProjectDetailPage");
const SettingsProjectsPage = lazyRoute("SettingsProjectsPage");
const ComparisonPage = lazyRoute("ComparisonPage");
const FindingsPage = lazyRoute("FindingsPage");
const ChangesPage = lazyRoute("ChangesPage");
const SourcesPage = lazyRoute("SourcesPage");
const SourceHistoryPage = lazyRoute("SourceHistoryPage");
const ProjectInventoryPage = lazyRoute("ProjectInventoryPage");
const RunDetailPage = lazyRoute("RunDetailPage");
const ProjectImportPage = lazyRoute("ProjectImportPage");
const ProjectNotificationsPage = lazyRoute("ProjectNotificationsPage");
const ProjectPoliciesPage = lazyRoute("ProjectPoliciesPage");

function RequireAuth({ children }: { children: ReactElement }) {
  const location = useLocation();
  const session = useSession();

  if (session.status === "unknown") {
    return (
      <section className="mx-auto mt-16 max-w-md">
        <StatePanel title="Checking Session" description="Validating the current browser session." />
      </section>
    );
  }

  if (session.status === "error") {
    return (
      <section className="mx-auto mt-16 max-w-md">
        <StatePanel
          actions={
            <button className="rounded-md bg-emerald-700 px-3 py-2 text-sm font-semibold text-white hover:bg-emerald-600" onClick={resetSession} type="button">
              Retry session check
            </button>
          }
          description={`${session.error || "The authentication service could not be reached."} Your login state has not been changed.`}
          title="Session Check Unavailable"
          tone="error"
        />
      </section>
    );
  }

  if (session.status !== "authenticated") {
    const next = `${location.pathname}${location.search}${location.hash}`;
    return <Navigate to={`/?next=${encodeURIComponent(next)}`} replace />;
  }
  return children;
}

function RunDetailRoute() {
  const { projectId, runId } = useParams<{ projectId: string; runId: string }>();
  return <Suspense fallback={<StatePanel description="Loading the run explorer and collected evidence." title="Loading run" />}><RunDetailPage key={`${projectId || ""}:${runId || ""}`} /></Suspense>;
}

function ProjectInventoryRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <Suspense fallback={<StatePanel description="Loading server-paginated project inventory." title="Loading inventory" />}><ProjectInventoryPage key={projectId || ""} /></Suspense>;
}

function ProjectOverviewRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <ProjectsPage key={projectId || ""} />;
}

function ProjectFindingsRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <Suspense fallback={<StatePanel description="Loading the project findings queue." title="Loading findings" />}><FindingsPage key={projectId || ""} /></Suspense>;
}

function ProjectChangesRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <Suspense fallback={<StatePanel description="Loading materialized comparison history." title="Loading changes" />}><ChangesPage key={projectId || ""} /></Suspense>;
}

function ProjectSourcesRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <Suspense fallback={<StatePanel description="Loading collection source health." title="Loading sources" />}><SourcesPage key={projectId || ""} /></Suspense>;
}

function SourceHistoryRoute() {
  const { projectId, sourceId } = useParams<{ projectId: string; sourceId: string }>();
  return <Suspense fallback={<StatePanel description="Loading retained source runs and coverage." title="Loading collection history" />}><SourceHistoryPage key={`${projectId || ""}:${sourceId || ""}`} /></Suspense>;
}

function ComparisonRoute() {
  const { projectId, comparisonId } = useParams<{ projectId: string; comparisonId: string }>();
  return (
    <Suspense fallback={<StatePanel description="Loading the resource comparison workspace." title="Loading comparison" />}>
      <ComparisonPage key={`${projectId || ""}:${comparisonId || ""}`} />
    </Suspense>
  );
}

function ProjectImportRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <Suspense fallback={<StatePanel description="Loading the validated scan import workflow." title="Loading import" />}><ProjectImportPage key={projectId || ""} /></Suspense>;
}

function ProjectNotificationsRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <Suspense fallback={<StatePanel description="Loading notification configuration and delivery recovery." title="Loading notifications" />}><ProjectNotificationsPage key={projectId || ""} /></Suspense>;
}

function ProjectPoliciesRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <Suspense fallback={<StatePanel description="Loading current policy settings and immutable history." title="Loading policy settings" />}><ProjectPoliciesPage key={projectId || ""} /></Suspense>;
}

function SettingsIamUserRoute() {
  const { userId } = useParams<{ userId: string }>();
  return <SettingsIamUserPage key={userId || ""} />;
}

function SettingsProjectDetailRoute() {
  const { projectId } = useParams<{ projectId: string }>();
  return <SettingsProjectDetailPage key={projectId || ""} />;
}

export function App() {
  const location = useLocation();
  const session = useSession();
  const mainRef = useRef<HTMLElement | null>(null);
  const showNav = location.pathname !== "/" && session.status === "authenticated";

  useEffect(() => {
    void prepareRequestedRoute(location.pathname).catch(() => undefined);
  }, [location.pathname]);

  useEffect(() => {
    if (session.status === "unknown") {
      void bootstrapSession();
    }
  }, [session.status]);

  useEffect(() => {
    let saved = "system";
    try { saved = localStorage.getItem("share_sentinel_theme") || "system"; } catch { /* Browser storage is optional. */ }
    const root = document.documentElement;
    if (saved === "system") {
      const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
      root.classList.toggle("dark", dark);
    } else {
      root.classList.toggle("dark", saved === "dark");
    }
  }, []);

  useEffect(() => {
    const section = location.pathname.startsWith("/settings")
      ? "Settings"
      : location.pathname.includes("/policies")
        ? "Policy settings"
      : location.pathname.includes("/notifications")
        ? "Notifications"
      : location.pathname.includes("/findings")
        ? "Findings"
        : location.pathname.includes("/sources")
          ? "Sources"
          : location.pathname.includes("/changes")
            ? "Changes"
      : location.pathname.includes("/inventory")
        ? "Inventory"
        : location.pathname.includes("/comparisons/")
          ? "Resource comparison"
        : location.pathname.includes("/import")
          ? "Import scan"
          : location.pathname.includes("/runs/")
            ? "Run details"
            : location.pathname.startsWith("/projects")
              ? "Projects"
              : location.pathname.startsWith("/account")
                ? "Account"
                : "Sign in";
    document.title = `${section} · Share Sentinel`;
    mainRef.current?.focus({ preventScroll: true });
  }, [location.pathname]);

  const appShell = (
    <div className={showNav ? "app-shell app-shell-authenticated" : "app-shell"}>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      {showNav ? <TopNav /> : null}
      {showNav ? <ProjectNav /> : null}
      <main
        className={showNav ? "app-main" : "app-login-main"}
        id="main-content"
        ref={mainRef}
        tabIndex={-1}
      >
        <section className={showNav ? "app-content" : ""}>
          <Suspense fallback={<div aria-live="polite" role="status"><StatePanel title="Loading workspace" description="Loading the selected page." /></div>}>
          <Routes>
            <Route path="/" element={<LoginPage />} />
            <Route
              path="/projects"
              element={
                <RequireAuth>
                  <ProjectsPage />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/overview"
              element={
                <RequireAuth>
                  <ProjectOverviewRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/policies"
              element={<RequireAuth><ProjectPoliciesRoute /></RequireAuth>}
            />
            <Route
              path="/projects/:projectId/notifications"
              element={<RequireAuth><ProjectNotificationsRoute /></RequireAuth>}
            />
            <Route
              path="/projects/:projectId/findings"
              element={
                <RequireAuth>
                  <ProjectFindingsRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/runs/:runId"
              element={
                <RequireAuth>
                  <RunDetailRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/inventory"
              element={
                <RequireAuth>
                  <ProjectInventoryRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/changes"
              element={
                <RequireAuth>
                  <ProjectChangesRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/sources"
              element={
                <RequireAuth>
                  <ProjectSourcesRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/sources/:sourceId/history"
              element={<RequireAuth><SourceHistoryRoute /></RequireAuth>}
            />
            <Route
              path="/projects/:projectId/comparisons/:comparisonId"
              element={
                <RequireAuth>
                  <ComparisonRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/projects/:projectId/import"
              element={
                <RequireAuth>
                  <ProjectImportRoute />
                </RequireAuth>
              }
            />
            <Route
              path="/admin"
              element={
                <RequireAuth>
                  <Navigate to="/settings/users" replace />
                </RequireAuth>
              }
            />
            <Route
              path="/settings"
              element={
                <RequireAuth>
                  <SettingsLayout />
                </RequireAuth>
              }
            >
              <Route index element={<Navigate to="/settings/users" replace />} />
              <Route path="general" element={<SettingsOverviewPage />} />
              <Route path="users" element={<SettingsIamPage />} />
              <Route path="users/:userId" element={<SettingsIamUserRoute />} />
              <Route path="projects" element={<SettingsProjectsPage />} />
              <Route path="projects/:projectId" element={<SettingsProjectDetailRoute />} />
              <Route path="tokens" element={<SettingsApiTokensPage />} />
              <Route path="audit" element={<SettingsAuditLogsPage />} />
              <Route path="overview" element={<Navigate to="/settings/general" replace />} />
              <Route path="iam" element={<Navigate to="/settings/users" replace />} />
              <Route path="iam/users/:userId" element={<SettingsIamUserRoute />} />
              <Route path="rbac" element={<Navigate to="/settings/users" replace />} />
              <Route path="api-tokens" element={<Navigate to="/settings/tokens" replace />} />
              <Route path="audit-logs" element={<Navigate to="/settings/audit" replace />} />
            </Route>
            <Route
              path="/account"
              element={
                <RequireAuth>
                  <AccountPage />
                </RequireAuth>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </Suspense>
        </section>
      </main>
      <AppFooter />
    </div>
  );

  return <NotificationDisclosureProvider><PolicyPublicationProvider>{showNav ? <DashboardWorkspaceProvider>{appShell}</DashboardWorkspaceProvider> : appShell}</PolicyPublicationProvider></NotificationDisclosureProvider>;
}
