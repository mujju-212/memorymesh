import type {
  DisputesResponse,
  FactRecord,
  GraphKind,
  GraphResponse,
  ImpactResponse,
  OverviewResponse,
  VerifyReport,
} from "../types/memory";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : {};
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

  graph: (opts: {
    kind: GraphKind;
    project?: string | null;
    layer?: string;
    includeHistorical?: boolean;
    includeSymbols?: boolean;
    asOf?: string;
  }) =>
    req<GraphResponse>(
      `/api/graph${qs({
        kind: opts.kind,
        project: opts.project,
        layer: opts.layer,
        include_historical: opts.includeHistorical,
        include_symbols: opts.includeSymbols,
        as_of: opts.asOf,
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

  diff: (fromTime: string, toTime: string, subject?: string) =>
    req<Record<string, unknown>>(`/api/diff${qs({ from_time: fromTime, to_time: toTime, subject })}`),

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
  }) =>
    req<Record<string, unknown>>("/api/remember", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  retract: (episodeId: string, reason: string) =>
    req<Record<string, unknown>>("/api/retract", {
      method: "POST",
      body: JSON.stringify({ episode_id: episodeId, reason }),
    }),

  ask: (question: string, project?: string | null) =>
    req<Record<string, unknown>>("/api/ask", {
      method: "POST",
      body: JSON.stringify({ question, project }),
    }),

  contextPreview: (query: string | null, project?: string | null, budgetTokens = 1500) =>
    req<Record<string, unknown>>("/api/context", {
      method: "POST",
      body: JSON.stringify({ query, project, budget_tokens: budgetTokens }),
    }),
};
