import { getAuthToken } from "./auth";
import type {
  DisputesResponse,
  FactRecord,
  GraphKind,
  GraphResponse,
  ImpactResponse,
  OverviewResponse,
  VerifyReport,
  WikiResponse,
} from "../types/memory";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const token = getAuthToken();
  const authHeader: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...authHeader, ...(init?.headers ?? {}) },
    ...init,
  });
  const text = await res.text();
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let data: any = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      if (!res.ok) {
        throw new Error(text.slice(0, 200) || `HTTP ${res.status}`);
      }
      throw new Error(`Invalid JSON response (HTTP ${res.status})`);
    }
  }
  if (!res.ok) {
    throw new Error(data?.detail || data?.error || `HTTP ${res.status}`);
  }
  return data as T;
}

function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") {
      sp.set(k, String(v));
    }
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const api = {
  overview: () => req<OverviewResponse>("/api/overview"),

  mode: () =>
    req<{
      mode: string;
      auth_required: boolean;
      db_path?: string;
      supabase_url?: string | null;
      supabase_anon_key?: string | null;
    }>("/api/mode"),

  listTokens: () =>
    req<{ tokens: Record<string, unknown>[] }>("/api/tokens"),

  createToken: (label: string) =>
    req<{ id: string; label: string; token: string; token_prefix: string; created_at: string }>(
      "/api/tokens",
      {
        method: "POST",
        body: JSON.stringify({ label }),
      }
    ),

  revokeToken: (tokenId: string) =>
    req<{ ok: boolean; revoked: string }>(`/api/tokens/${encodeURIComponent(tokenId)}`, {
      method: "DELETE",
    }),

  wiki: (project?: string | null) =>
    req<WikiResponse>(`/api/wiki${qs({ project })}`),

  ingest: (body: {
    text: string;
    source_id?: string;
    source_class?: string;
    role?: string;
    agent_id?: string;
    occurred_at?: string;
  }) =>
    req<{ claims_ingested: number; episodes_processed: number; results: Record<string, unknown>[]; rejected: Record<string, unknown>[] }>(
      "/api/ingest",
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  connectProject: (body: {
    path?: string;
    repo_url?: string;
    branch?: string;
    github_token?: string;
    name?: string;
    git_history?: number;
  }) =>
    req<{
      ok: boolean;
      project_id: string;
      path: string;
      files_scanned: number;
      claims_stored: number;
      llm_claims?: number;
      commits_replayed?: number;
      historical_transitions?: number;
      codegraph: Record<string, unknown>;
    }>("/api/projects/connect", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  deleteProject: (projectId: string) =>
    req<{ ok: boolean; removed: string }>(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: "DELETE",
    }),

  graph: (opts: {
    kind: GraphKind;
    project?: string | null;
    layer?: string;
    includeHistorical?: boolean;
    includeSymbols?: boolean;
    asOf?: string;
    maxNodes?: number;
  }) =>
    req<GraphResponse>(
      `/api/graph${qs({
        kind: opts.kind,
        project: opts.project,
        layer: opts.layer,
        include_historical: opts.includeHistorical,
        include_symbols: opts.includeSymbols,
        as_of: opts.asOf,
        max_nodes: opts.maxNodes,
      })}`
    ),

  facts: (opts: {
    project?: string | null;
    status?: string;
    q?: string;
    asOf?: string;
    knownAt?: string;
    limit?: number;
  }) =>
    req<{ total: number; facts: FactRecord[] }>(
      `/api/facts${qs({
        project: opts.project,
        status: opts.status,
        q: opts.q,
        as_of: opts.asOf,
        known_at: opts.knownAt,
        limit: opts.limit ?? 300,
      })}`
    ),

  explain: (factId: string) => req<Record<string, unknown>>(`/api/facts/${encodeURIComponent(factId)}/explain`),

  history: (subject: string, predicate?: string, project?: string | null) =>
    req<Record<string, unknown>>(`/api/history${qs({ subject, predicate, project })}`),

  diff: (fromTime: string, toTime: string, subject?: string, project?: string | null) =>
    req<Record<string, unknown>>(`/api/diff${qs({ from_time: fromTime, to_time: toTime, subject, project })}`),

  search: (q: string, project?: string | null, scope = "project", limit = 20) =>
    req<{ query: string; hits: FactRecord[] }>(`/api/search${qs({ q, project, scope, limit })}`),

  impact: (file: string, project?: string | null) =>
    req<ImpactResponse>(`/api/codegraph/impact${qs({ file, project })}`),

  rebuildCodegraph: (project?: string | null) =>
    req<Record<string, unknown>>("/api/codegraph/rebuild", {
      method: "POST",
      body: JSON.stringify({ project }),
    }),

  verify: (project?: string | null) =>
    req<VerifyReport>(`/api/verify${qs({ project })}`),

  updateProject: (project?: string | null) =>
    req<Record<string, unknown>>("/api/update", {
      method: "POST",
      body: JSON.stringify({ project }),
    }),

  disputes: (project?: string | null) =>
    req<DisputesResponse>(`/api/disputes${qs({ project })}`),

  resolveDispute: (body: {
    winner_claim_id: string;
    loser_claim_ids: string[];
    reason: string;
  }) =>
    req<Record<string, unknown>>("/api/disputes/resolve", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  remember: (body: {
    subject: string;
    predicate: string;
    value: string;
    quote: string;
    source_class: string;
    context?: Record<string, string>;
    project?: string | null;
    ttl_days?: number;
  }) =>
    req<Record<string, unknown>>("/api/remember", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  forget: (episodeId: string, reason: string) =>
    req<Record<string, unknown>>("/api/forget", {
      method: "POST",
      body: JSON.stringify({ episode_id: episodeId, reason }),
    }),

  mergeAlias: (canonical: string, alias: string) =>
    req<Record<string, unknown>>("/api/aliases/merge", {
      method: "POST",
      body: JSON.stringify({ canonical, alias }),
    }),

  promotePredicate: (name: string, cardinality = "single", valueType = "string") =>
    req<Record<string, unknown>>("/api/predicates/promote", {
      method: "POST",
      body: JSON.stringify({ name, cardinality, value_type: valueType }),
    }),

  retract: (episodeId: string, reason: string) =>
    req<Record<string, unknown>>("/api/retract", {
      method: "POST",
      body: JSON.stringify({ episode_id: episodeId, reason }),
    }),

  retractClaim: (claimId: string, reason: string) =>
    req<Record<string, unknown>>("/api/retract-claim", {
      method: "POST",
      body: JSON.stringify({ claim_id: claimId, reason }),
    }),

  doctor: () =>
    req<{
      ok: boolean;
      status: string;
      target: string;
      counts: { ok: number; warn: number; fail: number };
      summary: string;
      checks: Array<{
        name: string;
        status: string;
        summary: string;
        details?: Record<string, unknown>;
        hint?: string | null;
      }>;
    }>("/api/doctor"),

  prune: (dryRun = false, reason?: string) =>
    req<{
      dry_run: boolean;
      db_path: string;
      checked: number;
      expired_count: number;
      pruned_count: number;
      expired: Array<{
        fact_id?: string | null;
        episode_id?: string | null;
        entity_id?: string | null;
        predicate?: string | null;
        value?: string | null;
        expires_at?: string | null;
      }>;
    }>("/api/prune", {
      method: "POST",
      body: JSON.stringify({
        dry_run: dryRun,
        ...(reason ? { reason } : {}),
      }),
    }),

  summary: (project?: string | null) =>
    req<{ project: string | null; markdown: string }>(`/api/summary${qs({ project })}`),

  compare: (question: string, project?: string | null) =>
    req<Record<string, unknown>>("/api/compare", {
      method: "POST",
      body: JSON.stringify({ question, project }),
    }),

  activity: (limit = 100, project?: string | null) =>
    req<{ total: number; events: Record<string, unknown>[] }>(`/api/activity${qs({ limit, project })}`),

  ask: (question: string, project?: string | null, sessionId?: string | null) =>
    req<Record<string, unknown>>("/api/ask", {
      method: "POST",
      body: JSON.stringify({ question, project, session_id: sessionId || undefined }),
    }),

  semanticContradictions: (subject?: string | null) =>
    req<{ total: number; contradictions: Record<string, unknown>[] }>(
      `/api/contradictions/semantic${qs({ subject })}`
    ),

  verifyDraft: (draftText: string, subject?: string | null) =>
    req<{
      grounded: boolean;
      contradictions: Record<string, unknown>[];
      checked_sentences: number;
      checked_active_facts: number;
    }>("/api/verify-draft", {
      method: "POST",
      body: JSON.stringify({ draft_text: draftText, subject: subject || undefined }),
    }),

  contextPreview: (query: string | null, project?: string | null, budgetTokens = 1500) =>
    req<Record<string, unknown>>("/api/context", {
      method: "POST",
      body: JSON.stringify({ query, project, budget_tokens: budgetTokens }),
    }),
};
