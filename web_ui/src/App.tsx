import { useEffect, useState } from "react";
import { type CloudSession, clearSession, getSession, parseOAuthErrorIfPresent, parseOAuthHashIfPresent } from "./api/auth";
import { api } from "./api/client";
import { AuthGate } from "./components/Auth/AuthGate";
import { ImpactView } from "./components/CodeGraph/ImpactView";
import { GraphCanvas } from "./components/Graph/GraphCanvas";
import { VerifyDisputesView } from "./components/Health/VerifyDisputesView";
import { LandingPage } from "./components/Landing/LandingPage";
import { type DrawerState, InspectorDrawer } from "./components/Layout/InspectorDrawer";
import { QueryBar, type QueryKind } from "./components/Layout/QueryBar";
import { SideNav } from "./components/Layout/SideNav";
import { TopBar } from "./components/Layout/TopBar";
import { TimelineView } from "./components/Timeline/TimelineView";
import { ConnectRepoModal } from "./components/Vault/ConnectRepoModal";
import { IngestModal } from "./components/Vault/IngestModal";
import { RememberModal } from "./components/Vault/RememberModal";
import { VaultView } from "./components/Vault/VaultView";
import { ActivityView } from "./components/Activity/ActivityView";
import { PlaygroundView } from "./components/Playground/PlaygroundView";
import { WikiView } from "./components/Wiki/WikiView";
import { DocsView } from "./components/Docs/DocsView";
import { SyncSettingsView } from "./components/Sync/SyncSettingsView";
import type { GraphKind, GraphNode, GraphResponse, OverviewResponse, ViewMode } from "./types/memory";

export default function App() {
  const [surface, setSurface] = useState<"landing" | "explorer" | "docs">(() => {
    if (typeof window === "undefined") return "landing";
    const h = window.location.hash || "";
    if (
      h === "#explorer" ||
      h.startsWith("#explorer") ||
      h.includes("access_token=") ||
      h.includes("error=") ||
      window.location.search.includes("error=")
    ) {
      return "explorer";
    }
    if (h === "#docs") return "docs";
    return "landing";
  });
  const [apiOnline, setApiOnline] = useState(true);
  const [modeInfo, setModeInfo] = useState<{
    mode: string;
    auth_required: boolean;
    supabase_url?: string | null;
    supabase_anon_key?: string | null;
  } | null>(null);
  const [oauthError] = useState<string | null>(() => parseOAuthErrorIfPresent());
  const [session, setSession] = useState<CloudSession | null>(() => parseOAuthHashIfPresent() || getSession());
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
  const [editMode, setEditMode] = useState(true);
  const [rememberOpen, setRememberOpen] = useState(false);
  const [ingestOpen, setIngestOpen] = useState(false);
  const [connectRepoOpen, setConnectRepoOpen] = useState(false);
  const [mobileRail, setMobileRail] = useState(false);
  const [loading, setLoading] = useState(false);
  const [queryBusy, setQueryBusy] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [askSessionId] = useState(() => `web-${Math.random().toString(36).slice(2, 10)}`);
  const [pendingFocusNodeId, setPendingFocusNodeId] = useState<string | null>(null);

  const reloadAll = async () => {
    setLoading(true);
    try {
      const ov = await api.overview();
      setApiOnline(true);
      setOverview(ov);
      setRefreshKey((k) => k + 1);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      if (
        getSession() &&
        (msg.includes("Invalid or expired session") ||
          msg.includes("Invalid or revoked sync token") ||
          msg.includes("HTTP 401"))
      ) {
        clearSession();
        setSession(null);
      } else {
        setApiOnline(false);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    api
      .mode()
      .then((m) => setModeInfo(m))
      .catch(() => {});
    reloadAll();
    const onHash = () => {
      const h = window.location.hash || "";
      setSurface(
        h === "#explorer" || h.startsWith("#explorer") || h.includes("access_token=") || h.includes("error=")
          ? "explorer"
          : h === "#docs"
          ? "docs"
          : "landing"
      );
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (surface !== "explorer") return;
    if (!modeInfo) return;
    if (modeInfo.auth_required && !session) return;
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
      .catch(() => alive && setGraphData(null))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [surface, modeInfo, session, graphKind, selectedProject, layer, includeHistorical, includeSymbols, refreshKey]);

  const handleQuery = async (query: string, queryKind: QueryKind) => {
    setQueryBusy(true);
    try {
      if (queryKind === "hybrid") {
        const res = await api.search(query, selectedProject, "project", 20);
        setDrawer({ kind: "query", query, queryKind, hits: res.hits });
      } else if (queryKind === "ask") {
        const res = await api.ask(query, selectedProject, askSessionId);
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

  useEffect(() => {
    if (!pendingFocusNodeId || !graphData) return;
    const found = graphData.nodes.find((n) => n.id === pendingFocusNodeId);
    if (found) {
      setDrawer({ kind: "node", node: found });
      setPendingFocusNodeId(null);
    }
  }, [graphData, pendingFocusNodeId]);

  const focusNodeById = (nodeId: string) => {
    setMode("graph");
    const found = graphData?.nodes.find((n) => n.id === nodeId);
    if (found) {
      setDrawer({ kind: "node", node: found });
      setPendingFocusNodeId(null);
    } else {
      setPendingFocusNodeId(nodeId);
      setIncludeSymbols(true);
    }
  };

  const selectedNodeId = drawer.kind === "node" ? drawer.node.id : null;

  const enterExplorer = (initialQuery?: string, initialMode?: ViewMode, openModal?: "connect" | "ingest") => {
    window.location.hash = "#explorer";
    setSurface("explorer");
    if (initialMode) setMode(initialMode);
    if (openModal === "connect") setConnectRepoOpen(true);
    if (openModal === "ingest") setIngestOpen(true);
    if (initialQuery) {
      void handleQuery(initialQuery, "ask");
    }
  };

  const openLanding = () => {
    window.location.hash = "#overview";
    setSurface("landing");
  };

  const openDocs = () => {
    window.location.hash = "#docs";
    setSurface("docs");
  };

  if (surface === "docs") {
    return (
      <DocsView
        onBackLanding={openLanding}
        onEnterExplorer={() => enterExplorer(undefined, "graph")}
      />
    );
  }

  if (surface === "landing") {
    return (
      <LandingPage
        overview={overview}
        apiOnline={apiOnline}
        onEnterExplorer={enterExplorer}
        onOpenDocs={openDocs}
      />
    );
  }

  if (modeInfo?.auth_required && !session) {
    return (
      <AuthGate
        supabaseUrl={modeInfo.supabase_url ?? null}
        supabaseAnonKey={modeInfo.supabase_anon_key ?? null}
        initialError={oauthError}
        onAuthenticated={(sess) => {
          setSession(sess);
          void reloadAll();
        }}
        onBackLanding={openLanding}
        onOpenDocs={openDocs}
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
        onOpenIngest={() => setIngestOpen(true)}
        onOpenConnectRepo={() => setConnectRepoOpen(true)}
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
          <div className="stage-workspace">
            <div className="stage-body">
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
          {mode === "wiki" && (
            <WikiView
              project={selectedProject}
              refreshKey={refreshKey}
              onOpenDisputes={() => setMode("disputes")}
              onSelectProject={(pid) => setSelectedProject(pid)}
              onShowInGraph={focusNodeById}
              onAskWiki={(q) => void handleQuery(q, "ask")}
            />
          )}
          {mode === "vault" && (
            <VaultView
              project={selectedProject}
              refreshKey={refreshKey}
              editMode={editMode}
              onExplainFact={(factId) => setDrawer({ kind: "fact", factId })}
              onMutated={reloadAll}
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

          {mode === "playground" && <PlaygroundView project={selectedProject} />}
          {mode === "activity" && (
            <ActivityView project={selectedProject} refreshKey={refreshKey} editMode={editMode} onMutated={reloadAll} />
          )}
          {mode === "sync" && (
            <SyncSettingsView
              sessionEmail={session?.email}
              onSignOut={
                modeInfo?.auth_required
                  ? () => {
                      clearSession();
                      setSession(null);
                    }
                  : undefined
              }
            />
          )}
          </div>

            <InspectorDrawer
              state={drawer}
              editMode={editMode}
              onClose={() => setDrawer({ kind: "closed" })}
              onFocusNode={focusNodeById}
              onMutated={reloadAll}
            />
          </div>

          <QueryBar onSubmitQuery={handleQuery} loading={queryBusy} />
        </main>
      </div>

      <RememberModal
        open={rememberOpen}
        project={selectedProject}
        onClose={() => setRememberOpen(false)}
        onSaved={reloadAll}
      />

      <IngestModal
        open={ingestOpen}
        onClose={() => setIngestOpen(false)}
        onSuccess={reloadAll}
      />

      <ConnectRepoModal
        open={connectRepoOpen}
        isCloud={modeInfo?.mode === "cloud"}
        onClose={() => setConnectRepoOpen(false)}
        onSuccess={reloadAll}
      />
    </div>
  );
}
