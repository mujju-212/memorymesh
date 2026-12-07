/** Lightweight Supabase GoTrue + Sync Token session helper (zero external SDK bloat). */

export interface CloudSession {
  access_token: string;
  email?: string | null;
  via: "supabase" | "sync_token";
}

const STORAGE_KEY = "mm_cloud_session_v1";
let memorySession: CloudSession | null = null;

export function parseOAuthHashIfPresent(): CloudSession | null {
  if (typeof window === "undefined") return null;
  const hash = window.location.hash || "";
  if (!hash.includes("access_token=")) return null;
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const tok = params.get("access_token");
  if (!tok) return null;
  const session: CloudSession = { access_token: tok, email: null, via: "supabase" };
  saveSession(session);
  window.location.hash = "#explorer";
  return session;
}

export function getSession(): CloudSession | null {
  if (memorySession?.access_token) return memorySession;
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as CloudSession;
    if (parsed && parsed.access_token) {
      memorySession = parsed;
      return parsed;
    }
    return null;
  } catch {
    return memorySession;
  }
}

export function getAuthToken(): string | null {
  return getSession()?.access_token ?? null;
}

export function saveSession(session: CloudSession): void {
  memorySession = session;
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
  } catch {
    // fallback to in-memory session when localStorage is restricted
  }
}

export function clearSession(): void {
  memorySession = null;
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // ignore
  }
}

export async function signInWithPassword(
  supabaseUrl: string,
  anonKey: string,
  email: string,
  password: string
): Promise<CloudSession> {
  const res = await fetch(`${supabaseUrl.replace(/\/$/, "")}/auth/v1/token?grant_type=password`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      apikey: anonKey,
    },
    body: JSON.stringify({ email, password }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.access_token) {
    throw new Error(data.error_description || data.msg || data.error || `Sign-in failed (HTTP ${res.status})`);
  }
  const session: CloudSession = {
    access_token: String(data.access_token),
    email: data.user?.email || email,
    via: "supabase",
  };
  saveSession(session);
  return session;
}

export async function signUpWithPassword(
  supabaseUrl: string,
  anonKey: string,
  email: string,
  password: string
): Promise<{ session: CloudSession | null; message: string }> {
  const res = await fetch(`${supabaseUrl.replace(/\/$/, "")}/auth/v1/signup`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      apikey: anonKey,
    },
    body: JSON.stringify({ email, password }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.msg || data.error_description || data.error || `Sign-up failed (HTTP ${res.status})`);
  }
  if (data.access_token) {
    const session: CloudSession = {
      access_token: String(data.access_token),
      email: data.user?.email || email,
      via: "supabase",
    };
    saveSession(session);
    return { session, message: "Account created and signed in." };
  }
  return { session: null, message: "Check your email to confirm your account, then sign in." };
}

export function buildOAuthUrl(supabaseUrl: string, provider: "github" | "google"): string {
  const origin =
    typeof window !== "undefined" && window.location.origin && window.location.origin !== "null"
      ? window.location.origin
      : "";
  const redirectTo = encodeURIComponent(`${origin}/#explorer`);
  return `${supabaseUrl.replace(/\/$/, "")}/auth/v1/authorize?provider=${provider}&redirect_to=${redirectTo}`;
}
