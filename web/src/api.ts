// Types and calls for the Run API (server/osbench/api.py).

export type Recorded = {
  model?: string;
  runs?: number;
  batch?: string;
  direct_median_tokens?: number;
  tapstate_median_tokens?: number;
};

export type Question = {
  id: string;
  group: "one_system" | "one_customer" | "many_customers" | string;
  systems: string[];
  text: string;
  title?: string; // plain-English wording for the list; `text` is what the agents are asked
  why: string;
  recorded: Recorded;
  live?: boolean;        // the expected answer is computed from the live sources when a run starts
  freshness?: boolean;   // about today's changes, which a nightly copy does not have
};

export type Model = { id: string; label: string; provider: string; tool_use: string; note: string; private?: boolean };

export type Freshness = {
  live: boolean;
  updated_at: number;
  last_write?: string;
  lag_s?: number;
  events_today?: number;
  warehouse_loaded_at?: string | null;
};

export type Status = {
  live: boolean;
  reason: string | null;
  budget: { daily_usd: number; spent_usd: number; left_usd: number };
  visitor: { runs_left: number; per_day: number; running: boolean };
  queue: { waiting: number; max: number };
  turnstile_site_key: string | null;
  freshness: Freshness | null;
  backend: string;
  comparable: boolean;
  replays: number;
  custom?: { enabled: boolean; max_chars: number; min_chars: number };
  /** The e-mail gate: after `after` questions a visitor verifies an address to keep going. */
  gate?: { enabled: boolean; after: number; verify: boolean; used: number; verified: boolean; required: boolean };
};

export type ReplaySummary = {
  id: string;
  question_id: string;
  model: string;
  model_label: string;
  recorded_at: string;
  winner: string | null;
  token_ratio: number | null;
  tokens: Record<string, number>;
  arms?: ArmKey[];
};

export type ArmKey = "direct" | "tapstate" | "warehouse";
/** The agents of one run, in page order: two, or three on the freshness questions. */
export type Pair = ArmKey[];
export const FRESHNESS_AGENTS: Pair = ["direct", "warehouse", "tapstate"];
export const DEFAULT_PAIR: Pair = ["direct", "tapstate"];
export const samePair = (a?: string[] | null, b?: string[] | null) =>
  (a ?? DEFAULT_PAIR).join(",") === (b ?? DEFAULT_PAIR).join(",");

export type Tokens = { input: number; output: number; cache_read: number; cache_write: number; total: number };

export type ArmResult = {
  answer: string | null;
  submitted: boolean;
  stop: string;
  turns: number;
  tool_calls: number;
  tokens: Tokens;
  elapsed_s: number;
  error: string | null;
  correct?: boolean | null;    // null: a visitor's own question, which is not checked
  stale?: boolean;
};

export type Verdict = {
  winner: ArmKey | "tie" | null;
  checked?: boolean;           // false for a visitor's own question: no expected answer, no winner
  agreement?: { status: "agree" | "differ" | "unknown"; note: string } | null;
  pair?: Pair;
  tied?: ArmKey[] | null;
  ratios?: Record<string, { tokens: number | null; latency: number | null }>;
  live?: { moved: boolean; values: number; at_load: string | null; error: string | null };
  why: string;
  token_ratio: number | null;
  latency_ratio: number | null;
  expected: string;
  context: string | null;
  comparable: boolean;
  rule: string;
};

export type CatalogTable = {
  name: string;
  rows: number;
  columns: { name: string; type: string }[];
  sample: Record<string, unknown>[];
  featured_rows: number | null;
  featured_total: number | null;
  error?: string;
};

export type CatalogSystem = { id: string; label: string; engine: string; about: string; keys: string[]; tables: CatalogTable[]; error?: string };

export type Catalog = {
  domain: string;
  built_at: string;
  featured: { name?: string; customer_id?: string } | null;
  systems: CatalogSystem[];
  keys: { system: string; where: string; how: string; example: string; note?: string; state?: boolean }[];
  state?: { label: string; engine?: string; collection?: string; about?: string; rows?: number; document?: unknown; error?: string };
};

export type RunEvent = { seq: number; t: number; type: string; arm?: ArmKey; [k: string]: unknown };

export class Refusal extends Error {
  constructor(public code: string, message: string, public replay: boolean) {
    super(message);
  }
}

// The owner's key for the private model (OSB_ADMIN_TOKEN on the server): opened once as ?admin=<key>,
// then kept in this browser and sent with each request. Without it the private model is not offered.
const ADMIN_KEY = "osb-admin";
function adminKey(): string {
  try {
    const url = new URL(window.location.href);
    const k = url.searchParams.get("admin");
    if (k !== null) {
      if (k) localStorage.setItem(ADMIN_KEY, k);
      else localStorage.removeItem(ADMIN_KEY);      // ?admin= with no value forgets it
      url.searchParams.delete("admin");
      window.history.replaceState(null, "", url.toString());
    }
    return localStorage.getItem(ADMIN_KEY) ?? "";
  } catch {
    return "";
  }
}
const ADMIN = adminKey();
const auth = (h: Record<string, string> = {}): Record<string, string> => (ADMIN ? { ...h, "x-osb-admin": ADMIN } : h);

async function get<T>(path: string): Promise<T> {
  const r = await fetch(path, { headers: auth() });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

export const api = {
  questions: () => get<{ domain: string; questions: Question[] }>("/api/questions"),
  models: () => get<{ backend: string; comparable: boolean; default: string; models: Model[] }>("/api/models"),
  status: (model?: string) => get<Status>("/api/status" + (model ? `?model=${encodeURIComponent(model)}` : "")),
  replays: () => get<{ replays: ReplaySummary[] }>("/api/replays"),
  data: () => get<Catalog>("/api/data"),
  async start(body: { question_id: string; model: string; mode: "live" | "replay"; arms?: Pair; turnstile_token?: string; text?: string; lang?: string }) {
    const r = await fetch("/api/runs", {
      method: "POST",
      headers: auth({ "content-type": "application/json" }),
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (data.code) throw new Refusal(data.code, data.message, !!data.replay);
      throw new Error(typeof data.detail === "string" ? data.detail : `The run could not start (${r.status}).`);
    }
    return data as { id: string; mode: "live" | "replay" };
  },
};

const EVENT_TYPES = ["queued", "started", "turn", "tool", "done", "verdict", "error"];

/** Follows a run's events. The browser reconnects on its own; events already seen are skipped. */
export function follow(runId: string, onEvent: (e: RunEvent) => void): () => void {
  let last = -1;
  let closed = false;
  const src = new EventSource(`/api/runs/${runId}/events`);
  const handle = (m: MessageEvent) => {
    const e = JSON.parse(m.data) as RunEvent;
    if (e.seq <= last) return;
    last = e.seq;
    onEvent(e);
    if (e.type === "verdict" || e.type === "error") close();
  };
  const close = () => {
    if (closed) return;
    closed = true;
    src.close();
  };
  EVENT_TYPES.forEach((t) => src.addEventListener(t, handle as EventListener));
  return close;
}

export const SYSTEM_LABELS: Record<string, string> = {
  core_banking: "Core banking",
  cards: "Cards",
  lending: "Lending",
  payments: "Payments",
  crm: "CRM",
  insurance: "Insurance",
  bank_state: "Tapstate",
  bank_warehouse: "Warehouse",
  python: "Python",
};

export const sysLabel = (s: string | null | undefined) => (s ? SYSTEM_LABELS[s] ?? s : "");

export const GROUP_LABELS: Record<string, { short: string; long: string }> = {
  one_system: { short: "1 system", long: "One system (control)" },
  one_customer: { short: "1 customer", long: "One customer, several systems" },
  many_customers: { short: "many", long: "Many customers" },
  freshness: { short: "today", long: "Today's changes (freshness)" },
};

export const fmt = (n: number | null | undefined) => (n == null ? "–" : Math.round(n).toLocaleString("en-US"));
