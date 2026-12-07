import { ArrowRight, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";

export type QueryKind = "hybrid" | "ask" | "context";

interface QueryBarProps {
  onSubmitQuery: (query: string, kind: QueryKind) => void;
  loading: boolean;
}

export function QueryBar({ onSubmitQuery, loading }: QueryBarProps) {
  const [text, setText] = useState("");
  const [kind, setKind] = useState<QueryKind>("hybrid");
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "/" && document.activeElement?.tagName !== "INPUT" && document.activeElement?.tagName !== "TEXTAREA") {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const q = text.trim();
    if (!q || loading) return;
    onSubmitQuery(q, kind);
  };

  return (
    <div className="query-dock-wrap">
      <form className="query-dock" onSubmit={handleSubmit} role="search" aria-label="Search or ask MemoryMesh">
        <Search size={15} style={{ color: "var(--cerulean)", marginLeft: 4, flexShrink: 0 }} />
        <input
          ref={inputRef}
          type="search"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Ask memory or search facts… (/)"
          aria-label="MemoryMesh query input"
        />
        <div className="pill-group" role="group" aria-label="Query mode">
          {(["hybrid", "ask", "context"] as QueryKind[]).map((k) => (
            <button
              key={k}
              type="button"
              className="seg-btn mono"
              aria-pressed={kind === k}
              onClick={() => setKind(k)}
            >
              {k === "hybrid" ? "Hybrid" : k === "ask" ? "Ask" : "Context"}
            </button>
          ))}
        </div>
        <button type="submit" className="btn btn-primary" disabled={loading || !text.trim()}>
          <span>{loading ? "..." : "Run"}</span>
          <ArrowRight size={13} />
        </button>
      </form>
    </div>
  );
}
