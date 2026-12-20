import { createContext, ReactNode, useContext, useEffect, useState } from "react";
import { matchPath, useLocation, useNavigate } from "react-router-dom";

import { apiFetch } from "@/lib/api";
import { useSession, useSessionGeneration } from "@/lib/auth";
import { referenceQueries } from "@/lib/reference-query";

export type DashboardProject = {
  id: string;
  name: string;
  created_at: string;
};

type DashboardWorkspaceContextValue = {
  canCreateProject: boolean;
  createProject: (name: string) => Promise<DashboardProject>;
  inProjectArea: boolean;
  projectCount: number;
  projectLoadError: string | null;
  projectSectionLabel: string;
  projects: DashboardProject[];
  projectsReady: boolean;
  refreshProjects: () => Promise<void>;
  selectedProject: string;
  selectedProjectName: string;
  switchProject: (projectId: string) => void;
};

const DashboardWorkspaceContext = createContext<DashboardWorkspaceContextValue | null>(null);

export function DashboardWorkspaceProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const session = useSession();
  const generation = useSessionGeneration();
  const [canCreateProject, setCanCreateProject] = useState(false);
  const [projectLoadError, setProjectLoadError] = useState<string | null>(null);
  const [projects, setProjects] = useState<DashboardProject[]>([]);
  const [projectsReady, setProjectsReady] = useState(false);
  const [dashboardProjectId, setDashboardProjectId] = useState("");
  const [workspaceGeneration, setWorkspaceGeneration] = useState(generation);
  const currentWorkspace = workspaceGeneration === generation;

  const inventoryMatch = matchPath("/projects/:projectId/inventory", location.pathname);
  const importMatch = matchPath("/projects/:projectId/import", location.pathname);
  const runMatch = matchPath("/projects/:projectId/runs/:runId", location.pathname);
  const overviewMatch = matchPath("/projects/:projectId/overview", location.pathname);
  const findingsMatch = matchPath("/projects/:projectId/findings", location.pathname);
  const notificationsMatch = matchPath("/projects/:projectId/notifications", location.pathname);
  const policiesMatch = matchPath("/projects/:projectId/policies", location.pathname);
  const changesMatch = matchPath("/projects/:projectId/changes", location.pathname);
  const sourcesMatch = matchPath("/projects/:projectId/sources", location.pathname)
    || matchPath("/projects/:projectId/sources/:sourceId/history", location.pathname);
  const comparisonMatch = matchPath("/projects/:projectId/comparisons/:comparisonId", location.pathname);
  const routeProjectId = inventoryMatch?.params.projectId
    || importMatch?.params.projectId
    || runMatch?.params.projectId
    || overviewMatch?.params.projectId
    || findingsMatch?.params.projectId
    || notificationsMatch?.params.projectId
    || policiesMatch?.params.projectId
    || changesMatch?.params.projectId
    || sourcesMatch?.params.projectId
    || comparisonMatch?.params.projectId
    || "";
  const inProjectArea = location.pathname.startsWith("/projects");
  const projectSectionLabel = inventoryMatch
    ? "Inventory"
    : policiesMatch
      ? "Policy settings"
    : notificationsMatch
      ? "Notifications"
    : findingsMatch
      ? "Findings"
      : changesMatch || comparisonMatch
        ? "Changes"
        : sourcesMatch
          ? "Sources"
    : importMatch
      ? "Import Scan"
      : runMatch
        ? "Run Explorer"
        : "Dashboard";
  const selectedProject = routeProjectId || (currentWorkspace ? dashboardProjectId : "");

  useEffect(() => {
    if (routeProjectId) {
      setDashboardProjectId(routeProjectId);
    }
  }, [routeProjectId]);

  async function refreshProjects() {
    const data = ((await apiFetch("/projects")) as DashboardProject[]) || [];
    setProjects(data);
    setDashboardProjectId((current) => {
      if (routeProjectId && data.some((project) => project.id === routeProjectId)) {
        return routeProjectId;
      }
      if (current && data.some((project) => project.id === current)) {
        return current;
      }
      return data[0]?.id || "";
    });
  }

  async function createProject(name: string) {
    const created = (await apiFetch("/projects", {
      method: "POST",
      body: JSON.stringify({ name: name.trim() }),
    })) as DashboardProject;
    setDashboardProjectId(created.id);
    await refreshProjects();
    return created;
  }

  function switchProject(projectId: string) {
    referenceQueries.activateProject(projectId);
    setDashboardProjectId(projectId);
    if (!inProjectArea) return;

    if (inventoryMatch) {
      const portableParams = new URLSearchParams(location.search);
      portableParams.delete("runs");
      const portableQuery = portableParams.toString();
      navigate(`/projects/${projectId}/inventory${portableQuery ? `?${portableQuery}` : ""}`);
      return;
    }
    if (findingsMatch) {
      navigate(`/projects/${projectId}/findings`);
      return;
    }
    if (notificationsMatch) {
      navigate(`/projects/${projectId}/notifications`);
      return;
    }
    if (policiesMatch) {
      navigate(`/projects/${projectId}/policies`);
      return;
    }
    if (changesMatch || comparisonMatch) {
      navigate(`/projects/${projectId}/changes`);
      return;
    }
    if (sourcesMatch) {
      navigate(`/projects/${projectId}/sources`);
      return;
    }
    if (overviewMatch) {
      navigate(`/projects/${projectId}/overview`);
      return;
    }
    if (importMatch) {
      navigate(`/projects/${projectId}/import`);
      return;
    }
    if (runMatch) {
      navigate(`/projects/${projectId}/inventory`);
      return;
    }
    navigate("/projects");
  }

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    async function loadWorkspace() {
      setProjectsReady(false);
      try {
        referenceQueries.activateProject(routeProjectId || selectedProject);
        const projectData = await apiFetch("/projects", { signal: controller.signal });
        if (cancelled) return;
        setWorkspaceGeneration(generation);
        setCanCreateProject(session.status === "authenticated" && !!session.user?.is_sysadmin);
        const rows = ((projectData as DashboardProject[]) || []) as DashboardProject[];
        setProjects(rows);
        setDashboardProjectId((current) => {
          if (routeProjectId && rows.some((project) => project.id === routeProjectId)) {
            return routeProjectId;
          }
          if (current && rows.some((project) => project.id === current)) {
            return current;
          }
          return rows[0]?.id || "";
        });
        setProjectLoadError(null);
      } catch (err) {
        if (cancelled) return;
        setWorkspaceGeneration(generation);
        setCanCreateProject(false);
        setProjects([]);
        setDashboardProjectId("");
        setProjectLoadError(err instanceof Error ? err.message : "Failed to load dashboard workspace");
      } finally {
        if (!cancelled) {
          setProjectsReady(true);
        }
      }
    }

    loadWorkspace().catch(() => undefined);
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [routeProjectId, generation, session.status, session.user?.is_sysadmin]);

  const value = {
    canCreateProject: currentWorkspace && canCreateProject,
    createProject,
    inProjectArea,
    projectCount: currentWorkspace ? projects.length : 0,
    projectLoadError: currentWorkspace ? projectLoadError : null,
    projectSectionLabel,
    projects: currentWorkspace ? projects : [],
    projectsReady: currentWorkspace && projectsReady,
    refreshProjects,
    selectedProject,
    selectedProjectName: currentWorkspace ? projects.find((project) => project.id === selectedProject)?.name || "" : "",
    switchProject,
  };

  return <DashboardWorkspaceContext.Provider value={value}>{children}</DashboardWorkspaceContext.Provider>;
}

export function useDashboardWorkspace() {
  const context = useContext(DashboardWorkspaceContext);
  if (!context) {
    throw new Error("useDashboardWorkspace must be used within DashboardWorkspaceProvider");
  }
  return context;
}
