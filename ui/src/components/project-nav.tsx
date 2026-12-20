import { useLayoutEffect, useRef } from "react";
import { Link, useLocation } from "react-router-dom";

import { useSession } from "@/lib/auth";
import { prefetchRoute } from "@/lib/route-modules";

import { useDashboardWorkspace } from "@/lib/dashboard-workspace";

const PROJECT_NAV_ITEMS = [
  { key: "overview", label: "Overview" },
  { key: "findings", label: "Findings" },
  { key: "inventory", label: "Inventory" },
  { key: "changes", label: "Changes" },
  { key: "sources", label: "Sources" },
  { key: "notifications", label: "Notifications" },
  { key: "policies", label: "Policy settings" },
] as const;

function activeSection(pathname: string): (typeof PROJECT_NAV_ITEMS)[number]["key"] {
  if (pathname.includes("/policies")) return "policies";
  if (pathname.includes("/notifications")) return "notifications";
  if (pathname.includes("/findings")) return "findings";
  if (pathname.includes("/inventory")) return "inventory";
  if (pathname.includes("/changes") || pathname.includes("/comparisons/")) return "changes";
  if (pathname.includes("/sources")) return "sources";
  return "overview";
}

export function ProjectNav() {
  const location = useLocation();
  const session = useSession();
  const { inProjectArea, selectedProject, selectedProjectName } = useDashboardWorkspace();
  const nav = useRef<HTMLElement | null>(null);
  const current = activeSection(location.pathname);
  useLayoutEffect(() => {
    const element = nav.current;
    if (!element) return;
    const revealCurrent = () => {
      const active = element.querySelector<HTMLElement>('[aria-current="page"]');
      if (!active) return;
      const bounds = element.getBoundingClientRect(), selected = active.getBoundingClientRect();
      if (selected.left < bounds.left) element.scrollLeft += selected.left - bounds.left - 8;
      else if (selected.right > bounds.right) element.scrollLeft += selected.right - bounds.right + 8;
    };
    // Move only the horizontal navigation viewport, preserving document scroll.
    revealCurrent();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(revealCurrent);
    observer?.observe(element);
    return () => observer?.disconnect();
  }, [current, selectedProject, inProjectArea]);

  if (!inProjectArea || !selectedProject) return null;

  return (
    <div className="project-nav-shell">
      <nav aria-label={`${selectedProjectName || "Project"} workspace`} className="project-nav" ref={nav}>
        {PROJECT_NAV_ITEMS.map((item) => (
          <Link
            aria-current={current === item.key ? "page" : undefined}
            className={`project-nav-link ${current === item.key ? "is-active" : ""}`}
            key={item.key}
            onFocus={() => prefetchRoute(`/projects/${encodeURIComponent(selectedProject)}/${item.key}`, session.status === "authenticated")}
            onPointerEnter={() => prefetchRoute(`/projects/${encodeURIComponent(selectedProject)}/${item.key}`, session.status === "authenticated")}
            to={`/projects/${encodeURIComponent(selectedProject)}/${item.key}`}
          >
            {item.label}
          </Link>
        ))}
        <Link
          aria-label="Collection data is snapshot evidence; open Sources to verify freshness"
          className="project-nav-freshness"
          title="Collection data is not live. Verify source freshness before drawing conclusions."
          to={`/projects/${encodeURIComponent(selectedProject)}/sources`}
        >
          <span aria-hidden="true" /> Snapshot evidence
        </Link>
      </nav>
    </div>
  );
}
