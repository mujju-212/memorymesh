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
    returned_nodes?: number;
    returned_edges?: number;
    truncated?: boolean;
    max_nodes?: number;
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
  confidence_label?: "Verified" | "Inferred" | "Disputed" | "Needs review" | string;
  trust?: number;
  valid_from?: string;
  valid_to?: string | null;
  context?: Record<string, string>;
  quote?: string;
  source_id?: string | null;
  source_class?: string | null;
  entity_title?: string;
}

export interface WikiDiagramNode {
  id: string;
  label: string;
  files: number;
  symbols: number;
  role: "core" | "caller" | "focus" | "foundation" | string;
}

export interface WikiDiagramEdge {
  source: string;
  target: string;
  count: number;
}

export interface WikiDiagram {
  title: string;
  caption: string;
  nodes: WikiDiagramNode[];
  edges: WikiDiagramEdge[];
}

export interface WikiSourceFile {
  node_id?: string;
  path: string;
  name: string;
  lang: string;
  symbols?: number;
  out_edges?: number;
  in_edges?: number;
  is_test?: boolean;
}

export interface WikiKeySymbol {
  node_id?: string;
  kind: string;
  name: string;
  path: string;
  lang: string;
  in_deg?: number;
  out_deg?: number;
  score?: number;
}

export interface WikiPage {
  entity_id: string;
  project_id?: string | null;
  title: string;
  kind: string;
  category?: "overview" | "subsystem" | "memory";
  summary: string;
  last_scan_at?: string | null;
  last_commit?: string | null;
  source_files?: WikiSourceFile[];
  test_files?: WikiSourceFile[];
  key_symbols?: WikiKeySymbol[];
  wiring?: { imports: string[]; imported_by: string[] };
  diagram?: WikiDiagram | null;
  subsystem_index?: { entity_id: string; title: string; files: number; symbols: number; langs: string[] }[];
  config_facts?: WikiFactEntry[];
  related_memory?: WikiFactEntry[];
  relationships?: {
    outgoing: { predicate: string; target_id: string; target_title: string }[];
    incoming: { predicate: string; source_id: string; source_title: string }[];
  };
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
  projects?: { project_id: string; name: string }[];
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
  error?: string | null;
  warnings?: string[];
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
  unmapped_predicates?: {
    predicate: string;
    name: string;
    count: number;
    inferred_type: string;
    sample_value: string;
  }[];
}
