import { ArrowLeft, ArrowRight, BookOpen, Cloud, KeyRound, Lock, Mail, Network, ShieldCheck } from "lucide-react";
import { type FormEvent, useState } from "react";
import {
  type CloudSession,
  buildOAuthUrl,
  saveSession,
  signInWithPassword,
  signUpWithPassword,
} from "../../api/auth";

export interface AuthGateProps {
  supabaseUrl: string | null;
  supabaseAnonKey: string | null;
  initialError?: string | null;
  onAuthenticated: (session: CloudSession) => void;
  onBackLanding: () => void;
  onOpenDocs: () => void;
}

export function AuthGate({
  supabaseUrl,
  supabaseAnonKey,
  initialError = null,
  onAuthenticated,
  onBackLanding,
  onOpenDocs,
}: AuthGateProps) {
  const [tab, setTab] = useState<"account" | "token">("account");
  const [authMode, setAuthMode] = useState<"signin" | "signup">("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [syncToken, setSyncToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(initialError);
  const [info, setInfo] = useState<string | null>(null);

  const handleAccountSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    setInfo(null);
    if (!supabaseUrl || !supabaseAnonKey) {
      setErr("Supabase Auth is not configured on this deployment. Sign in with a Personal Sync Token instead.");
      return;
    }
    if (!email.trim() || !password) {
      setErr("Enter both email and password.");
      return;
    }
    setBusy(true);
    try {
      if (authMode === "signin") {
        const session = await signInWithPassword(supabaseUrl, supabaseAnonKey, email.trim(), password);
        onAuthenticated(session);
      } else {
        const res = await signUpWithPassword(supabaseUrl, supabaseAnonKey, email.trim(), password);
        if (res.session) {
          onAuthenticated(res.session);
        } else {
          setInfo(res.message);
        }
      }
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  const handleTokenSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    setInfo(null);
    const tok = syncToken.trim();
    if (!tok.startsWith("mm_tok_")) {
      setErr("Personal sync tokens start with mm_tok_...");
      return;
    }
    setBusy(true);
    try {
      const res = await fetch("/api/overview", {
        headers: { Authorization: `Bearer ${tok}` },
      });
      if (!res.ok) {
        throw new Error(res.status === 401 ? "Invalid or revoked sync token." : `Verification failed (HTTP ${res.status})`);
      }
      const session: CloudSession = { access_token: tok, email: "Sync Token Session", via: "sync_token" };
      saveSession(session);
      onAuthenticated(session);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      style={{
        minHeight: "100vh",
        display: "flex",
        flexDirection: "column",
        background:
          "radial-gradient(ellipse 80% 55% at 50% 0%, rgba(0, 168, 232, 0.24), transparent 65%), linear-gradient(180deg, #00171f 0%, #002b47 62%, #003459 100%)",
        color: "#ffffff",
      }}
    >
      {/* Top Bar */}
      <header
        style={{
          padding: "14px 24px",
          borderBottom: "1px solid rgba(0, 168, 232, 0.22)",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          background: "rgba(0, 23, 31, 0.72)",
          backdropFilter: "blur(10px)",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <button
            type="button"
            onClick={onBackLanding}
            style={{
              background: "rgba(255,255,255,0.08)",
              color: "#ffffff",
              border: "1px solid rgba(255,255,255,0.16)",
              borderRadius: 6,
              padding: "6px 11px",
              fontSize: 12.5,
              cursor: "pointer",
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
            }}
          >
            <ArrowLeft size={13} /> Overview
          </button>
          <span
            style={{
              width: 28,
              height: 28,
              borderRadius: 6,
              background: "linear-gradient(135deg, #007ea7, #00a8e8)",
              display: "inline-flex",
              alignItems: "center",
              justifyContent: "center",
            }}
          >
            <Network size={15} color="#fff" />
          </span>
          <span className="mono" style={{ fontWeight: 700, fontSize: 15 }}>
            MemoryMesh Cloud
          </span>
        </div>

        <button
          type="button"
          onClick={onOpenDocs}
          style={{
            background: "transparent",
            color: "#7dd3fc",
            border: "1px solid rgba(0,168,232,0.35)",
            borderRadius: 6,
            padding: "6px 12px",
            fontSize: 12.5,
            fontWeight: 600,
            cursor: "pointer",
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
          }}
        >
          <BookOpen size={13} /> Setup Docs
        </button>
      </header>

      {/* Center Auth Card */}
      <main style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", padding: "32px 16px" }}>
        <div
          style={{
            width: "100%",
            maxWidth: 440,
            background: "#ffffff",
            color: "#00171f",
            borderRadius: 12,
            border: "1px solid rgba(0, 168, 232, 0.35)",
            boxShadow: "0 24px 60px rgba(0, 0, 0, 0.42)",
            padding: 28,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Cloud size={20} style={{ color: "#007ea7" }} />
              <h1 style={{ margin: 0, fontSize: 20, letterSpacing: "-0.02em" }}>Sign in to MemoryMesh</h1>
            </div>
            <span
              className="mono"
              style={{
                fontSize: 10.5,
                padding: "3px 8px",
                borderRadius: 999,
                background: "#f4fafe",
                color: "#003459",
                border: "1px solid rgba(0, 126, 167, 0.25)",
                display: "inline-flex",
                alignItems: "center",
                gap: 4,
              }}
            >
              <ShieldCheck size={11} /> RLS Isolated
            </span>
          </div>

          <p style={{ margin: "0 0 18px", fontSize: 13.5, color: "#475569", lineHeight: 1.5 }}>
            Access your synced knowledge graph, Wiki, disputes, and personal laptop tokens across machines.
          </p>

          {/* Auth Method Switcher */}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 1fr",
              gap: 6,
              padding: 4,
              borderRadius: 8,
              background: "#f4fafe",
              border: "1px solid rgba(0, 52, 89, 0.12)",
              marginBottom: 18,
            }}
          >
            <button
              type="button"
              onClick={() => {
                setTab("account");
                setErr(null);
              }}
              style={{
                padding: "7px 10px",
                borderRadius: 6,
                border: "none",
                cursor: "pointer",
                fontWeight: 600,
                fontSize: 12.5,
                background: tab === "account" ? "#00171f" : "transparent",
                color: tab === "account" ? "#ffffff" : "#003459",
              }}
            >
              Supabase Account
            </button>
            <button
              type="button"
              onClick={() => {
                setTab("token");
                setErr(null);
              }}
              style={{
                padding: "7px 10px",
                borderRadius: 6,
                border: "none",
                cursor: "pointer",
                fontWeight: 600,
                fontSize: 12.5,
                background: tab === "token" ? "#00171f" : "transparent",
                color: tab === "token" ? "#ffffff" : "#003459",
              }}
            >
              Sync Token (mm_tok_)
            </button>
          </div>

          {err && (
            <div
              style={{
                padding: "10px 12px",
                borderRadius: 7,
                background: "#fef2f2",
                border: "1px solid #fecaca",
                color: "#991b1b",
                fontSize: 12.5,
                marginBottom: 14,
              }}
            >
              {err}
            </div>
          )}

          {info && (
            <div
              style={{
                padding: "10px 12px",
                borderRadius: 7,
                background: "#f0f9ff",
                border: "1px solid #bae6fd",
                color: "#003459",
                fontSize: 12.5,
                marginBottom: 14,
              }}
            >
              {info}
            </div>
          )}

          {tab === "account" ? (
            <>
              {/* OAuth Providers */}
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 16 }}>
                <button
                  type="button"
                  disabled={!supabaseUrl}
                  onClick={() => supabaseUrl && (window.location.href = buildOAuthUrl(supabaseUrl, "github"))}
                  className="btn"
                  style={{ justifyContent: "center", padding: "9px 12px", fontWeight: 600 }}
                >
                  Continue with GitHub
                </button>
                <button
                  type="button"
                  disabled={!supabaseUrl}
                  onClick={() => supabaseUrl && (window.location.href = buildOAuthUrl(supabaseUrl, "google"))}
                  className="btn"
                  style={{ justifyContent: "center", padding: "9px 12px", fontWeight: 600 }}
                >
                  Continue with Google
                </button>
              </div>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  margin: "12px 0 16px",
                  color: "#64748b",
                  fontSize: 11.5,
                }}
              >
                <div style={{ flex: 1, height: 1, background: "#e2e8f0" }} />
                <span className="mono">OR EMAIL</span>
                <div style={{ flex: 1, height: 1, background: "#e2e8f0" }} />
              </div>

              <form onSubmit={handleAccountSubmit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <label style={{ display: "flex", flexDirection: "column", gap: 5, fontSize: 12.5, fontWeight: 600 }}>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                    <Mail size={13} /> Email
                  </span>
                  <input
                    type="email"
                    className="input-ctl"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="you@domain.com"
                    required
                  />
                </label>

                <label style={{ display: "flex", flexDirection: "column", gap: 5, fontSize: 12.5, fontWeight: 600 }}>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                    <Lock size={13} /> Password
                  </span>
                  <input
                    type="password"
                    className="input-ctl"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••"
                    required
                  />
                </label>

                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={busy}
                  style={{ justifyContent: "center", padding: "10px 14px", marginTop: 4 }}
                >
                  {busy
                    ? "Signing in..."
                    : authMode === "signin"
                    ? "Sign In to Cloud Workspace"
                    : "Create Cloud Account"}
                  <ArrowRight size={14} />
                </button>
              </form>

              <div style={{ marginTop: 14, textAlign: "center", fontSize: 12.5, color: "#475569" }}>
                {authMode === "signin" ? (
                  <>
                    New to MemoryMesh Cloud?{" "}
                    <button
                      type="button"
                      onClick={() => setAuthMode("signup")}
                      style={{ background: "none", border: "none", color: "#007ea7", fontWeight: 700, cursor: "pointer", padding: 0 }}
                    >
                      Create an account
                    </button>
                  </>
                ) : (
                  <>
                    Already have an account?{" "}
                    <button
                      type="button"
                      onClick={() => setAuthMode("signin")}
                      style={{ background: "none", border: "none", color: "#007ea7", fontWeight: 700, cursor: "pointer", padding: 0 }}
                    >
                      Sign in
                    </button>
                  </>
                )}
              </div>
            </>
          ) : (
            <form onSubmit={handleTokenSubmit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 5, fontSize: 12.5, fontWeight: 600 }}>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                  <KeyRound size={13} /> Personal Sync Token
                </span>
                <input
                  type="password"
                  className="input-ctl mono"
                  value={syncToken}
                  onChange={(e) => setSyncToken(e.target.value)}
                  placeholder="mm_tok_..."
                  required
                />
              </label>
              <p style={{ margin: 0, fontSize: 12, color: "#64748b", lineHeight: 1.5 }}>
                Paste any active device token generated in <strong>Connect &amp; Sync</strong> to open your synced workspace directly.
              </p>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={busy}
                style={{ justifyContent: "center", padding: "10px 14px", marginTop: 4 }}
              >
                {busy ? "Verifying token..." : "Unlock Workspace"} <ArrowRight size={14} />
              </button>
            </form>
          )}
        </div>
      </main>
    </div>
  );
}
