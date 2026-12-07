export type ViewMode =
  | "graph"
  | "wiki"
  | "vault"
  | "timeline"
  | "codegraph"
  | "verify"
  | "disputes"
  | "playground"
  | "activity"
  | "sync";

export type GraphKind = "unified" | "memory" | "code";

export interface ProjectSummary {
  project_id: string;
  name: string;
  rel_path: string;
  last_scan_at?: string | null;
  last_commit?: string | null;
  scanner_version?: string | null;
}

export interface OverviewResponse {
  workspace_id: string | null;
  workspace_root: string | null;
  db_path: string;
  projects: ProjectSummary[];
  counts: {
    events: number;
    facts: number;
    by_status: Record<string, number>;
    code_nodes: number;
    code_edges: number;
    vectors: number;
    disputes: number;
  };
}

export interface GraphNode {
  id: string;
  raw_node_id?: string;
  label: string;
  path?: string;
  kind?: string;
  layer: string;
  cluster: string;
  graph_kind: "memory" | "code";
  facts: FactRecord[];
  active_count: number;
  historical_count: number;
  disputed_count: number;
  cascade_count: number;
  degree: number;
  summary?: string;
}

export interface GraphEdge {
  source: string;
  target: string;
  type: string;
  status: string;
  confidence: string;
  fact_id?: string;
  graph_kind?: "memory" | "code" | "bridge" | "hierarchy";
}

export interface GraphResponse {
  kind: GraphKind;
  project_id: string | null;
  nodes: GraphNode[];
  edges: GraphEdge[];
  clusters: { name: string; count: number }[];
  communities: { community_id: number; label: string; size: number; members: string[] }[];
  god_nodes: { id: string; label: string; degree: number; layer: string }[];
  claim_refs: { fact_id: string; node_id: string; entity_id: string; predicate: string; value: string; reason: string }[];
  summary: {
    total_nodes: number;
    total_edges: number;
    memory_nodes: number;
    code_nodes: number;
    disputed_nodes: number;
    cascade_alert_nodes: number;
  };
}

export interface FactRecord {
  fact_id: string;
  entity_id?: string;
  entity?: string;
  predicate: string;
  value: string;
  status: string;
  status_reason?: string | null;
  trust?: number;
  confidence: number;
  valid_from: string;
  valid_to?: string | null;
  recorded_at?: string;
  episode_id?: string;
  context?: Record<string, string>;
  quote?: string;
  source_class?: string;
  citation?: number;
  rrf_score?: number;
}

export interface WikiFactEntry {
  fact_id: string;
  predicate: string;
  value: string;
  status: string;
  confidence?: number;
  trust?: number;
  valid_from?: string;
  valid_to?: string | null;
  context?: Record<string, string>;
  quote?: string;
}

export interface WikiPage {
  entity_id: string;
  title: string;
  kind: string;
  category?: "memory" | "subsystem";
  summary: string;
  source_files?: { path: string; name: string; lang: string; symbols?: number }[];
  key_symbols?: { kind: string; name: string; path: string; lang: string }[];
  wiring?: { imports: string[]; imported_by: string[] };
  narrative?: string;
  agent_article?: string | null;
  readme_excerpt?: string;
  active_facts: WikiFactEntry[];
  proposals: WikiFactEntry[];
  decisions: WikiFactEntry[];
  disputes: WikiFactEntry[];
  historical_facts: WikiFactEntry[];
  cascade_warnings: WikiFactEntry[];
}

export interface WikiResponse {
  workspace_id: string | null;
  total_pages: number;
  pages: WikiPage[];
}

export interface VerifyReport {
  project_id: string | null;
  ok: boolean;
  head?: string | null;
  last_commit?: string | null;
  commit_stale: boolean;
  drifts: {
    kind: string;
    subject: string;
    predicate: string;
    memory_value: string | null;
    file_value: string | null;
    file_path?: string | null;
    fact_id?: string | null;
  }[];
  injections: {
    rule: string;
    line: number;
    snippet: string;
    path: string;
  }[];
  open_disputes: number;
  unmapped_predicates: string[];
}

export interface ImpactResponse {
  project_id: string;
  target_path: string;
  target_node_id: string;
  direct_importers: string[];
  transitive_importers: string[];
  related_tests: string[];
  linked_facts: FactRecord[];
  defines: string[];
  module_summary?: {
    imports: string[];
    imported_by: string[];
    tested_by: string[];
    nodes: { node_id: string; kind: string; name: string }[];
  };
}

export interface DisputesResponse {
  disputes: {
    entity?: string;
    predicate?: string;
    claims: {
      fact_id: string;
      entity: string;
      predicate: string;
      value: string;
      confidence: number;
      trust?: number;
      source: string;
      valid_from: string;
      quote?: string;
    }[];
  }[];
  review_queue: {
    item_id: string;
    kind: string;
    claim_id: string;
    detail?: Record<string, unknown>;
  }[];
}
