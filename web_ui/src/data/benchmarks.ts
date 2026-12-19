export type RichSegment = string | { code: string };

export interface BenchmarkBar {
  id: string;
  label: string;
  sublabel: RichSegment[];
  mmLabel: string;
  otherLabel: string;
  mmPct: number;
  otherPct: number;
  winner: "memorymesh" | "graphify";
  deltaBadge: string;
  note: RichSegment[];
}

export interface ComparisonMatrixRow {
  id: string;
  dimension: RichSegment[];
  memorymesh: RichSegment[];
  graphify: RichSegment[];
  rag: RichSegment[];
  advantage: "MemoryMesh" | "Graphify" | "Complementary";
}

export interface EvalSuiteRow {
  name: string;
  heldOut: number;
  staleLeak: number;
  conflictAcc: number;
  p95Ms: number;
}

export interface ProofCardItem {
  id: string;
  chip: string;
  quote: RichSegment[];
  meta: string;
}

export const MAJOR_PROJECT_METRICS: BenchmarkBar[] = [
  {
    id: "cold-init",
    label: "Cold Init + Backend Python AST",
    sublabel: [
      "5.06s init (4 config files, 60 facts) + 8.04s backend AST (233 files, 2,064 nodes, 3,698 edges; +4.49s for 245 root Python files) vs 718 polyglot files",
    ],
    mmLabel: "13.10 s",
    otherLabel: "105.14 s",
    mmPct: 12.5,
    otherPct: 100,
    winner: "memorymesh",
    deltaBadge: "8.0x faster",
    note: ["MemoryMesh completes cold init + backend AST 8.0x faster (shorter bar is faster)."],
  },
  {
    id: "noop-update",
    label: "Incremental No-Op Update",
    sublabel: ["Re-running incremental update when git HEAD (", { code: "155517aa" }, ") is unchanged"],
    mmLabel: "2.25 s",
    otherLabel: "24.01 s",
    mmPct: 9.4,
    otherPct: 100,
    winner: "memorymesh",
    deltaBadge: "10.7x faster",
    note: ["MemoryMesh is 10.7x faster; Graphify v0.9.127 re-checked 4 unsupported files."],
  },
  {
    id: "config-env",
    label: "Deterministic Config & Env",
    sublabel: [
      "37 ",
      { code: "requirements.txt" },
      " pins, ",
      { code: "python:3.11-slim" },
      " + ",
      { code: "node:20-alpine" },
      " Docker base, ports 5000/3000, and 19 ",
      { code: ".env.example" },
      " vars",
    ],
    mmLabel: "60 facts",
    otherLabel: "0 pins/env",
    mmPct: 100,
    otherPct: 6,
    winner: "memorymesh",
    deltaBadge: "0 LLM tokens",
    note: [
      "Graphify skipped ",
      { code: ".env.example" },
      ", ",
      { code: "Dockerfile" },
      ", and ",
      { code: "pyproject.toml" },
      ".",
    ],
  },
  {
    id: "context-density",
    label: "Context Density (1,200 tok budget)",
    sublabel: [
      "Packing verified answers for ",
      { code: "app/auth/utils.py" },
      " within a strict 1,200-token context window",
    ],
    mmLabel: "232 tok · 0 cut",
    otherLabel: "639–2,086 cut",
    mmPct: 100,
    otherPct: 31,
    winner: "memorymesh",
    deltaBadge: "0 truncated",
    note: [
      "MemoryMesh packs exact dependencies, ports, and callers in 232 tokens; Graphify truncated 639–2,086 BFS hits.",
    ],
  },
  {
    id: "impact-speed",
    label: "Impact Speed (app/auth/utils.py)",
    sublabel: [
      "Reverse importer traversal: 41 direct importers, 69 transitive importers, and 5 linked test files",
    ],
    mmLabel: "1.43 s",
    otherLabel: "2.01 s",
    mmPct: 71.1,
    otherPct: 100,
    winner: "memorymesh",
    deltaBadge: "28.9% faster",
    note: ["Faster Python blast radius plus linked active memory claims and affected test suites."],
  },
  {
    id: "polyglot-scope",
    label: "Polyglot TSX/TS & Doc Extraction",
    sublabel: [
      "Total frontend + backend polyglot AST and LLM-assisted document/PDF/video coverage on NexLab",
    ],
    mmLabel: "2,064 + 2,112 py",
    otherLabel: "6,269 nodes",
    mmPct: 54,
    otherPct: 100,
    winner: "graphify",
    deltaBadge: "Graphify leads",
    note: [
      "Graphify leads on polyglot TSX/TS frontend AST (2,633 TSX/TS nodes on NexLab) and LLM-assisted doc/PDF/video extraction.",
    ],
  },
];

export const COMPARISON_ROWS: ComparisonMatrixRow[] = [
  {
    id: "cold-init",
    dimension: ["Cold Init + Backend Python AST"],
    memorymesh: [
      "13.10 s (5.06s init + 8.04s 233 backend files -> 2,064 nodes, 3,698 edges; +4.49s 245 root Python files) — 8.0x faster",
    ],
    graphify: [
      "105.14 s across 718 polyglot files (6,269 nodes, 17,421 edges, 220 communities)",
    ],
    rag: ["Chunk embedding pass only; no deterministic AST or importer dependency edges"],
    advantage: "MemoryMesh",
  },
  {
    id: "noop-update",
    dimension: ["Incremental No-Op Update"],
    memorymesh: ["2.25 s when git HEAD is unchanged — 10.7x faster"],
    graphify: ["24.01 s (re-checked 4 unsupported files on unchanged commit)"],
    rag: ["Re-hashes/re-embeds chunks or rebuilds full community summaries"],
    advantage: "MemoryMesh",
  },
  {
    id: "config-env",
    dimension: ["Deterministic Config & Env"],
    memorymesh: [
      "60 verified facts (37 ",
      { code: "requirements.txt" },
      " pins, ",
      { code: "python:3.11-slim" },
      " + ",
      { code: "node:20-alpine" },
      " Docker base, ports 5000/3000, 19 ",
      { code: ".env.example" },
      " vars) at 0 LLM tokens",
    ],
    graphify: [
      "0 pins/env (skipped ",
      { code: ".env.example" },
      ", ",
      { code: "Dockerfile" },
      ", and ",
      { code: "pyproject.toml" },
      ")",
    ],
    rag: ["Unstructured text snippets; cannot guarantee exact key/pin retrieval or drift diffs"],
    advantage: "MemoryMesh",
  },
  {
    id: "context-density",
    dimension: ["Context Density (1,200 tok budget)"],
    memorymesh: [
      "232 / 1,200 tokens (0 cut) in 2.09 s via budgeted ",
      { code: "get_context" },
    ],
    graphify: ["679–2,125 graph hits (639–2,086 truncated!) in 2.11–2.30 s"],
    rag: ["Fixed top-k prose chunks; over-consumes budget and mixes superseded facts"],
    advantage: "MemoryMesh",
  },
  {
    id: "impact-speed",
    dimension: ["Impact Speed (", { code: "app/auth/utils.py" }, ")"],
    memorymesh: ["1.43 s (41 direct, 69 transitive importers, 5 tests + linked claims)"],
    graphify: ["2.01 s static graph neighborhood walk (no memory-claim coupling)"],
    rag: ["Not supported; similarity search cannot trace transitive Python callers"],
    advantage: "MemoryMesh",
  },
  {
    id: "eval-correctness",
    dimension: ["Eval Correctness & Stale Leakage"],
    memorymesh: [
      "Deterministic conflict policy (413 automated tests), sub-second multi-repo recall",
    ],
    graphify: [
      "Static ",
      { code: "graph.json" },
      " snapshot — no bi-temporal ",
      { code: "as_of" },
      " replay or conflict arbitration",
    ],
    rag: [
      "Temporal Hybrid: 89.1% (15.6% stale); Semantic RAG: 76.6% (43.8% stale); Static GraphRAG: 62.5% (68.8% stale)",
    ],
    advantage: "MemoryMesh",
  },
  {
    id: "quarantine",
    dimension: ["Prompt-Injection Quarantine"],
    memorymesh: [
      "Screens docs/transcripts for overrides, hidden Unicode & directive HTML comments; isolates to ",
      { code: "QUARANTINED" },
    ],
    graphify: ["No built-in indirect prompt-injection firewall on ingested docs"],
    rag: ["Raw chunk retrieval surfaces injected instructions directly into agent context"],
    advantage: "MemoryMesh",
  },
  {
    id: "polyglot-graphify",
    dimension: ["Where Graphify Leads (TSX/TS & Multimodal)"],
    memorymesh: [
      "Python stdlib AST ",
      { code: "CodeGraph" },
      " + Markdown brief (no built-in TSX/TS/PDF/video AST)",
    ],
    graphify: [
      "Polyglot TSX/TS frontend AST (2,633 TSX/TS nodes on NexLab) & LLM-assisted doc/PDF/video extraction",
    ],
    rag: ["Chunk-based PDF/doc ingestion when backed by external OCR/parsers"],
    advantage: "Graphify",
  },
];

export const EVAL_SUITES: EvalSuiteRow[] = [
  { name: "MemoryMesh (Phases 0–5)", heldOut: 100.0, staleLeak: 0.0, conflictAcc: 100.0, p95Ms: 228.8 },
  { name: "Temporal Hybrid Baseline", heldOut: 89.1, staleLeak: 15.6, conflictAcc: 74.0, p95Ms: 140.0 },
  { name: "Semantic RAG Baseline", heldOut: 76.6, staleLeak: 43.8, conflictAcc: 52.0, p95Ms: 95.0 },
  { name: "Static GraphRAG Baseline", heldOut: 62.5, staleLeak: 68.8, conflictAcc: 38.0, p95Ms: 185.0 },
];

export const PROOF_CARDS: ProofCardItem[] = [
  {
    id: "proof-cold",
    chip: "[13.10s vs 105.14s · 8.0x faster]",
    quote: [
      "On NexLab (953 files, 313,450 words), MemoryMesh initialized 4 config manifests in 5.06s and built 233 backend Python AST files (2,064 nodes, 3,698 edges) in 8.04s — 8.0x faster than Graphify v0.9.127 (105.14s).",
    ],
    meta: "NexLab · D:\\AVTIVE PROJ\\Major project · Cold Init + AST",
  },
  {
    id: "proof-noop",
    chip: "[2.25s vs 24.01s · 10.7x faster]",
    quote: [
      "Re-running incremental updates on an unchanged commit (",
      { code: "155517aa" },
      ") finished in 2.25s with MemoryMesh vs 24.01s on Graphify v0.9.127.",
    ],
    meta: "NexLab · Incremental No-Op Benchmark",
  },
  {
    id: "proof-config",
    chip: "[60 verified facts · 0 LLM tokens]",
    quote: [
      "Extracted 37 ",
      { code: "requirements.txt" },
      " pins, ",
      { code: "python:3.11-slim" },
      " + ",
      { code: "node:20-alpine" },
      " Docker images, ports 5000/3000, and 19 ",
      { code: ".env.example" },
      " keys offline — where Graphify returned 0 pins/env.",
    ],
    meta: "Zero-LLM Deterministic Repo Scanners",
  },
  {
    id: "proof-context",
    chip: "[232 / 1,200 tok · 0 cut]",
    quote: [
      "Under a strict 1,200-token context budget, MemoryMesh answered in 2.09s using 232 tokens with zero cuts, whereas Graphify BFS returned 679–2,125 hits with 639–2,086 truncated in 2.11–2.30s.",
    ],
    meta: "Budgeted Context Recall Benchmark",
  },
  {
    id: "proof-impact",
    chip: "[1.43s · 41 direct / 69 transitive]",
    quote: [
      "Blast-radius inspection on ",
      { code: "app/auth/utils.py" },
      " completed in 1.43s (vs 2.01s Graphify), surfacing 41 direct importers, 69 transitive modules, and 5 linked test suites.",
    ],
    meta: "Python Stdlib AST Impact Traversal",
  },
  {
    id: "proof-eval",
    chip: "[Deterministic · 413 tests]",
    quote: [
      "Passed 413 automated tests including synthetic conflict & bi-temporal suites, idempotent multi-repo indexing, and sub-second offline Q&A across 6,500+ indexed facts.",
    ],
    meta: "Phase 5 Real Eval & 5,000-File Scale Budget",
  },
];
