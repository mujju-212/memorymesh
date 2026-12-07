import { useEffect, useState } from "react";
import { api } from "./api/client";
import { ImpactView } from "./components/CodeGraph/ImpactView";
import { GraphCanvas } from "./components/Graph/GraphCanvas";
import { VerifyDisputesView } from "./components/Health/VerifyDisputesView";
import { LandingPage } from "./components/Landing/LandingPage";
import { type DrawerState, InspectorDrawer } from "./components/Layout/InspectorDrawer";
import { QueryBar, type QueryKind } from "./components/Layout/QueryBar";
import { SideNav } from "./components/Layout/SideNav";
import { TopBar } from "./components/Layout/TopBar";
import { TimelineView } from "./components/Timeline/TimelineView";
import { RememberModal } from "./components/Vault/RememberModal";
import { VaultView } from "./components/Vault/VaultView";
import type { GraphKind, GraphNode, GraphResponse, OverviewResponse, ViewMode } from "./types/memory";

export default function App() {
  const [surface, setSurface] = useState<"landing" | "explorer">(
    typeof window !== "undefined" && window.location.hash === "#explorer" ? "explorer" : "landing"
  );
  const [apiOnline, setApiOnline] = useState(true);
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [selectedProject, setSelectedProject] = useState<string | null>(null);
  const [mode, setMode] = useState<ViewMode>("graph");
  const [graphKind, setGraphKind] = useState<GraphKind>("unified");
  const [layer, setLayer] = useState("all");
  const [includeHistorical, setIncludeHistorical] = useState(false);
  const [includeSymbols, setIncludeSymbols] = useState(false);
  const [selectedCluster, setSelectedCluster] = useState<string | null>(null);
  const [graphData, setGraphData] = useState<GraphResponse | null>(null);
  const [drawer, setDrawer] = useState<DrawerState>({ kind: "closed" });
  const [editMode, setEditMode] = useState(false);
  const [rememberOpen, setRememberOpen] = useState(false);
  const [mobileRail, setMobileRail] = useState(false);
  const [loading, setLoading] = useState(false);
  const [queryBusy, setQueryBusy] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  const reloadAll = async () => {
    setLoading(true);
    try {
      const ov = await api.overview();
      setApiOnline(true);
      setOverview(ov);
      if (!selectedProject && ov.projects.length === 1) {
        setSelectedProject(ov.projects[0].project_id);
      }
      setRefreshKey((k) => k + 1);
    } catch {
      setApiOnline(false);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    reloadAll();
    const onHash = () => {
      setSurface(window.location.hash === "#explorer" ? "explorer" : "landing");
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (surface !== "explorer") return;
    let alive = true;
    setLoading(true);
    api
      .graph({
        kind: graphKind,
        project: selectedProject,
        layer,
        includeHistorical,
        includeSymbols,
      })
      .then((res) => alive && setGraphData(res))
      .catch(() => {})
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [surface, graphKind, selectedProject, layer, includeHistorical, includeSymbols, refreshKey]);

  const handleQuery = async (query: string, queryKind: QueryKind) => {
    setQueryBusy(true);
    try {
      if (queryKind === "hybrid") {
        const res = await api.search(query, selectedProject, "project", 20);
        setDrawer({ kind: "query", query, queryKind, hits: res.hits });
      } else if (queryKind === "ask") {
        const res = await api.ask(query, selectedProject);
        const resultObj = (res.result as Record<string, unknown> | undefined) ?? {};
        const beliefs = (resultObj.primary_beliefs as never[] | undefined) ?? [];
        setDrawer({ kind: "query", query, queryKind, hits: beliefs, answer: res });
      } else {
        const res = await api.contextPreview(query, selectedProject, 1500);
        setDrawer({
          kind: "query",
          query,
          queryKind,
          hits: [],
          contextText: String(res.text ?? ""),
          contextMeta: { tokens: Number(res.tokens ?? 0), budget: Number(res.budget ?? 1500) },
        });
      }
    } catch (e) {
      setDrawer({
        kind: "query",
        query: `${query} (${String(e)})`,
        queryKind,
        hits: [],
      });
    } finally {
      setQueryBusy(false);
    }
  };

  const focusNodeById = (nodeId: string) => {
    const found = graphData?.nodes.find((n) => n.id === nodeId);
    if (found) {
      setMode("graph");
      setDrawer({ kind: "node", node: found });
    }
  };

  const selectedNodeId = drawer.kind === "node" ? drawer.node.id : null;

  const enterExplorer = (initialQuery?: string) => {
    window.location.hash = "#explorer";
    setSurface("explorer");
    if (initialQuery) {
      void handleQuery(initialQuery, "hybrid");
    }
  };

  const openLanding = () => {
    window.location.hash = "#overview";
    setSurface("landing");
  };

  if (surface === "landing") {
    return (
      <LandingPage
        overview={overview}
        apiOnline={apiOnline}
        onEnterExplorer={enterExplorer}
      />
    );
  }

  return (
    <div className="app-shell">
      <TopBar
        overview={overview}
        selectedProject={selectedProject}
        onSelectProject={setSelectedProject}
        editMode={editMode}
        onToggleEditMode={() => setEditMode((v) => !v)}
        onOpenRemember={() => setRememberOpen(true)}
        onRefresh={reloadAll}
        onToggleRail={() => setMobileRail((v) => !v)}
        onOpenLanding={openLanding}
        loading={loading}
      />

      <div className="workspace-body">
        <SideNav
          mode={mode}
          onSelectMode={setMode}
          clusters={graphData?.clusters ?? []}
          selectedCluster={selectedCluster}
          onSelectCluster={setSelectedCluster}
          disputesCount={overview?.counts.disputes ?? 0}
          workspaceRoot={overview?.workspace_root}
          openMobile={mobileRail}
          onCloseMobile={() => setMobileRail(false)}
        />

        <main className="stage">
          {!apiOnline && (
            <div className="pill-badge pill-DISPUTED" style={{ margin: "10px 14px 0", whiteSpace: "normal" }}>
              Static deploy mode — no local workspace API attached on this origin. Run <code>memorymesh ui</code> locally to inspect live repo graphs &amp; facts.
            </div>
          )}
          {mode === "graph" && (
            <GraphCanvas
              data={graphData}
              kind={graphKind}
              onChangeKind={setGraphKind}
              layer={layer}
              onChangeLayer={setLayer}
              includeHistorical={includeHistorical}
              onToggleHistorical={() => setIncludeHistorical((v) => !v)}
              includeSymbols={includeSymbols}
              onToggleSymbols={() => setIncludeSymbols((v) => !v)}
              selectedCluster={selectedCluster}
              selectedNodeId={selectedNodeId}
              onSelectNode={(node: GraphNode) => setDrawer({ kind: "node", node })}
            />
          )}
          {mode === "vault" && (
            <VaultView
              project={selectedProject}
              refreshKey={refreshKey}
              onExplainFact={(factId) => setDrawer({ kind: "fact", factId })}
            />
          )}
          {mode === "timeline" && (
            <TimelineView
              project={selectedProject}
              onExplainFact={(factId) => setDrawer({ kind: "fact", factId })}
            />
          )}
          {mode === "codegraph" && (
            <ImpactView
              project={selectedProject}
              editMode={editMode}
              onExplainFact={(factId) => setDrawer({ kind: "fact", factId })}
              onRebuilt={reloadAll}
            />
          )}
          {(mode === "verify" || mode === "disputes") && (
            <VerifyDisputesView
              mode={mode}
              project={selectedProject}
              editMode={editMode}
              refreshKey={refreshKey}
              onMutated={reloadAll}
            />
          )}

          <QueryBar onSubmitQuery={handleQuery} loading={queryBusy} />
        </main>

        <InspectorDrawer
          state={drawer}
          editMode={editMode}
          onClose={() => setDrawer({ kind: "closed" })}
          onFocusNode={focusNodeById}
          onMutated={reloadAll}
        />
      </div>

      <RememberModal
        open={rememberOpen}
        project={selectedProject}
        onClose={() => setRememberOpen(false)}
        onSaved={reloadAll}
      />
    </div>
  );
}
