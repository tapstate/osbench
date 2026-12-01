import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ArmKey,
  ArmResult,
  DEFAULT_PAIR,
  fmt,
  FRESHNESS_AGENTS,
  follow,
  GROUP_LABELS,
  Model,
  Pair,
  Question,
  Refusal,
  ReplaySummary,
  RunEvent,
  samePair,
  Status,
  sysLabel,
  Verdict,
} from "../api";
import Tour, { TourStep } from "../Tour";
import EmailGate from "../EmailGate";
import { Rich, T, useLang, useT } from "../i18n";
import { ExArm, HowTapstate, SameCustomer, stats, WhyGap } from "./Explain";

/* ---------- following a run ---------- */

type Step =
  | { kind: "turn"; turn: number; tokens: number; text: string }
  | { kind: "tool"; ev: RunEvent };

type ArmState = { steps: Step[]; tokens: number; turns: number; queries: number; rows: number; result: ArmResult | null };

type RunState = {
  id: string;
  mode: "live" | "replay";
  question: Question;
  modelLabel: string;
  queued: number | null;
  started: boolean;
  startedAt: number;
  recordedAt?: string;
  comparable: boolean;
  backend: string;
  pair: Pair;
  arms: Partial<Record<ArmKey, ArmState>>;
  verdict: (Verdict & { arms?: Record<ArmKey, ArmResult> }) | null;
  error: string | null;
};

const exArm = (k: ArmKey, a: ArmState): ExArm => ({
  key: k, name: ARM_INFO[k].name, color: ARM_INFO[k].color, tint: ARM_INFO[k].tint, steps: a.steps,
  tokens: a.result?.tokens.total ?? a.tokens, turns: a.result?.turns ?? a.turns,
});

const emptyArm = (): ArmState => ({ steps: [], tokens: 0, turns: 0, queries: 0, rows: 0, result: null });

function apply(run: RunState, e: RunEvent): RunState {
  const r = { ...run };
  if (e.type === "queued") r.queued = (e.position as number) ?? null;
  if (e.type === "started") {
    r.started = true;
    r.queued = null;
    r.startedAt = Date.now();
    r.comparable = e.comparable as boolean;
    r.backend = (e.backend as string) || r.backend;
    // A live question's text carries the site's clock, filled in when the run starts.
    const sq = e.question as Question | undefined;
    if (sq?.text) r.question = { ...r.question, text: sq.text };
    if (e.mode === "replay") {
      r.recordedAt = e.recorded_at as string;
      r.modelLabel = (e.recorded_model_label as string) || r.modelLabel;
    }
  }
  if (e.arm) {
    const prev = r.arms[e.arm] ?? emptyArm();
    const a = { ...prev, steps: [...prev.steps] };
    if (e.type === "turn") {
      const total = (e.tokens as { total: number }).total;
      const own = (e.turn_tokens as { total: number } | undefined)?.total ?? total - a.tokens;
      a.turns = e.turn as number;
      a.tokens = total;
      a.steps.push({ kind: "turn", turn: a.turns, tokens: own, text: ((e.text as string) || "").trim() });
    } else if (e.type === "tool") {
      a.steps.push({ kind: "tool", ev: e });
      if (e.tool !== "return_answer") a.queries += 1;
      if (typeof e.rows === "number" && e.tool === "query_db") a.rows += e.rows;
    } else if (e.type === "done") {
      a.result = e as unknown as ArmResult;
      a.tokens = a.result.tokens.total;
      a.turns = a.result.turns;
    }
    r.arms = { ...r.arms, [e.arm]: a };
  }
  if (e.type === "verdict") {
    const v = e as unknown as { verdict: Verdict; arms: Record<ArmKey, ArmResult> };
    r.verdict = { ...v.verdict, arms: v.arms };
  }
  if (e.type === "error") r.error = (e.error as string) || "The run failed.";
  return r;
}

/* ---------- the agents ---------- */

const ARM_INFO: Record<ArmKey, { caption: string; desc: string; color: string; tint: string; initial: string; name: string; short: string }> = {
  direct: {
    caption: "Agent reads source directly",
    desc: "Six live source systems, each walled off in its own schema with its own customer keys",
    color: "var(--direct)",
    tint: "var(--direct-tint)",
    initial: "S",
    name: "Direct sources",
    short: "direct",
  },
  tapstate: {
    caption: "Agent reads Tapstate, operational state layer",
    desc: "One MongoDB collection with one document per customer, kept current from the same six systems",
    color: "var(--state)",
    tint: "var(--state-tint)",
    initial: "T",
    name: "Tapstate",
    short: "Tapstate",
  },
  warehouse: {
    caption: "Agent reads a nightly warehouse",
    desc: "The same documents per customer, copied once a night at 00:00, so nothing from today",
    color: "var(--wh)",
    tint: "var(--wh-tint)",
    initial: "W",
    name: "Nightly warehouse",
    short: "warehouse",
  },
};

const PAIRS: { pair: Pair; label: string; note: string }[] = [
  { pair: FRESHNESS_AGENTS, label: "All three side by side", note: "Direct is current but costly, the warehouse cheap but a day old, Tapstate current and cheap." },
  { pair: ["direct", "tapstate"], label: "Direct sources vs Tapstate", note: "Both current. Shows what consolidation saves in tokens." },
  { pair: ["warehouse", "tapstate"], label: "Nightly warehouse vs Tapstate", note: "Both consolidated. Shows what being current is worth." },
  { pair: ["direct", "warehouse"], label: "Direct sources vs nightly warehouse", note: "Current but costly, against cheap but a day old." },
];
const pairKey = (p: Pair) => p.join(",");
const TAB_NAME: Record<ArmKey, string> = { direct: "Direct", warehouse: "Warehouse", tapstate: "Tapstate" };

const STOP_TEXT: Record<string, string> = {
  answered: "It submitted its answer",
  no_answer: "It stopped without submitting",
  max_turns: "It hit the 20-turn limit",
  token_limit: "It hit the token limit",
  timeout: "It ran out of time",
  error: "It stopped on an error",
  throttled: "It was throttled by Bedrock",
};

function activity(state: ArmState, t: T): string {
  const last = [...state.steps].reverse().find((s) => s.kind === "tool") as { kind: "tool"; ev: RunEvent } | undefined;
  if (!last) return t("Thinking");
  const ev = last.ev;
  if (ev.tool === "execute_python") return t("Running Python on its results");
  if (ev.tool === "list_db") return t("Looking at {s}'s tables", { s: t(sysLabel(ev.system as string)) });
  return t("Querying {s}", { s: t(sysLabel(ev.system as string)) });
}

/** A chat window: the question, a working indicator, then the agent's answer. */
function ChatWindow({ arm, state, run, tourId }: { arm: ArmKey; state: ArmState; run: RunState | null; tourId?: string }) {
  const t = useT();
  const info = ARM_INFO[arm];
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [state.steps.length, state.result]);
  const working = run && run.started && !state.result && !run.error;
  const res = state.result;
  return (
    <div className="chatwin" style={{ ["--c" as string]: info.color, ["--tint" as string]: info.tint }} id={tourId}>
      <div className="chatcap">
        <span className="capdot" />
        <div>
          <div className="captitle">{t(info.caption)}</div>
          <div className="capdesc">{t(info.desc)}</div>
        </div>
      </div>
      <div className="chatbody" ref={box} aria-live="polite">
        {!run && <div className="chatempty">{t("Pick a question and send it to both agents.")}</div>}
        {run && (
          <div className="msg user">
            <div className="ububble">{questionText(t, run.question.text)}</div>
          </div>
        )}
        {run && run.queued != null && !run.started && (
          <div className="msg bot"><span className="avatar">{info.initial}</span><div className="btext quiet">{t("Waiting for a free slot (position {n})…", { n: run.queued })}</div></div>
        )}
        {working && (
          <div className="msg bot">
            <span className="avatar">{info.initial}</span>
            <div className="btext quiet">
              {activity(state, t)}<span className="dots"><i /><i /><i /></span>
              <div className="sub">{t(state.queries === 1 ? "{n} step so far" : "{n} steps so far", { n: state.queries })} · {t("{n} tokens", { n: fmt(state.tokens) })}</div>
            </div>
          </div>
        )}
        {res && (
          <div className="msg bot">
            <span className="avatar">{info.initial}</span>
            <div className="btext">
              {res.answer ? (
                <div className="answertext">{res.answer.length > 900 ? res.answer.slice(0, 900) + "…" : res.answer}</div>
              ) : (
                <div className="quiet">{t("I couldn't find an answer.")}</div>
              )}
              {res.error && (res.stop === "throttled" || res.stop === "error") && (
                <div className="errtext">{res.stop === "throttled" ? res.error : `${t("Error:")} ${res.error.slice(0, 300)}`}</div>
              )}
              <div className="sub">
                {res.answer && !res.submitted ? t("Taken from its final message.") + " " : ""}
                {STOP_TEXT[res.stop] ? t(STOP_TEXT[res.stop]) : res.stop} · {t("{n} tokens", { n: fmt(res.tokens.total) })} · {res.elapsed_s.toFixed(1)} s
              </div>
            </div>
          </div>
        )}
      </div>
      <div className="fakeinput" aria-hidden="true">
        <span>{t("Message the agent")}</span>
        <span className="fakesend">↑</span>
      </div>
    </div>
  );
}

function SampleTable({ sample }: { sample: { columns: string[]; rows: unknown[][] } }) {
  return (
    <div className="sample">
      <table>
        <thead><tr>{sample.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
        <tbody>
          {sample.rows.map((r, i) => (
            <tr key={i}>{r.map((v, j) => <td key={j}>{v == null ? "" : String(v)}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ToolDetail({ ev }: { ev: RunEvent }) {
  const t = useT();
  const rows = ev.rows as number | undefined;
  const chars = (ev.context_chars as number) ?? 0;
  const total = (ev.result_chars as number) ?? chars;
  let title: React.ReactNode;
  const sys = t(sysLabel(ev.system as string));
  if (ev.tool === "return_answer") title = <>{t("Submitted its answer")}</>;
  else if (ev.tool === "execute_python") title = <Rich s={t("Ran <b>Python</b>")} />;
  else if (ev.tool === "list_db") title = <Rich s={t("Listed tables in <b>{s}</b>", { s: sys })} />;
  else title = <Rich s={t("Queried <b>{s}</b>", { s: sys })} />;
  const sample = ev.sample as { columns: string[]; rows: unknown[][] } | undefined;
  return (
    <div className={"tooldetail" + (ev.ok ? "" : " err")}>
      <div className="tdhead">
        <span>{title}</span>
        {ev.tool !== "return_answer" && (
          <span className="tdsize">
            {rows != null && ev.tool === "query_db" && <>{t(rows === 1 ? "{n} row" : "{n} rows", { n: fmt(rows) })} · </>}
            {total > chars ? t("+{n} chars to context (of {m})", { n: fmt(chars), m: fmt(total) }) : t("+{n} chars to context", { n: fmt(chars) })}
          </span>
        )}
      </div>
      {ev.input != null && <pre className="code">{String(ev.input)}</pre>}
      {!ev.ok && ev.error != null && <div className="errtext">{String(ev.error)}</div>}
      {!!ev.ok && sample && <SampleTable sample={sample} />}
      {!!ev.ok && !sample && ev.preview != null && ev.tool !== "return_answer" && <pre className="result">{String(ev.preview)}</pre>}
      {ev.tool !== "return_answer" && <div className="bar" style={{ width: `${Math.max(2, Math.min(100, chars / 100))}%` }} />}
    </div>
  );
}

/** Everything the agent did: each turn with its tokens, each query with its SQL and a sample of what came back. */
function DetailPanel({ arm, state, run, now, tourCounters, mark }: { arm: ArmKey; state: ArmState; run: RunState | null; now: number; tourCounters?: string; mark?: boolean }) {
  const t = useT();
  const info = ARM_INFO[arm];
  // Once the run has its verdict, the costliest turn is marked with what made it costly.
  const hot = mark && run?.verdict && state.result ? stats(exArm(arm, state), t).hot : null;
  let inHot = false;
  const secs = state.result ? state.result.elapsed_s : run?.started ? Math.max(0, (now - run.startedAt) / 1000) : 0;
  return (
    <div className="detail" style={{ ["--c" as string]: info.color }}>
      <div className="dhead">
        <div className="dtitle">{t("What the agent did")}</div>
        <div className="counters" id={tourCounters}>
          <div>{t("Tokens")}<b>{fmt(state.tokens)}</b></div>
          <div>{t("Turns")}<b>{state.turns}</b></div>
          <div>{t("Queries")}<b>{state.queries}</b></div>
          <div>{t("Rows read")}<b>{fmt(state.rows)}</b></div>
          <div>{t("Time")}<b>{secs.toFixed(1)} s</b></div>
        </div>
      </div>
      <div className="dsteps">
        {!state.steps.length && <div className="chatempty">{t("Each turn, query and result appears here.")}</div>}
        {state.steps.map((s, i) => {
          if (s.kind === "turn") inHot = !!hot && s.turn === hot.turn;
          return s.kind === "turn" ? (
            <div className={"turn" + (inHot ? " hot" : "")} key={i} id={inHot ? `hot-${arm}` : undefined}>
              {inHot && <div className="hottag">{t("Costliest step")} · {hot!.cause}</div>}
              <div className="turnhead"><span>{t("Turn {n}", { n: s.turn })}</span><span>{t("{n} tokens", { n: fmt(s.tokens) })}</span></div>
              {s.text && <div className="say">{s.text.length > 600 ? s.text.slice(0, 600) + "…" : s.text}</div>}
            </div>
          ) : (
            <div className={inHot ? "hotx" : undefined} key={i}><ToolDetail ev={s.ev} /></div>
          );
        })}
      </div>
    </div>
  );
}

function ratioText(a: number, b: number) {
  if (!a || !b) return "";
  return `${(a / b).toFixed(1)}x`;
}

function VerdictCard({ run, onLink }: { run: RunState; onLink: (to: "why" | "same" | "how") => void }) {
  const t = useT();
  const v = run.verdict!;
  const nm = (k: ArmKey) => t(ARM_INFO[k].name);
  const checked = v.checked !== false;
  const keys = run.pair;
  const ka = keys[0], kb = keys[keys.length - 1];
  const res = keys.map((k) => v.arms?.[k] ?? run.arms[k]!.result!);
  const two = keys.length === 2;
  const tieText = v.tied && v.tied.length < keys.length
    ? t("Tie: {a} and {b}", { a: nm(v.tied[0]), b: nm(v.tied[v.tied.length - 1]) }) : t("Tie");
  const title = !checked ? t("Answer not checked") :
    v.winner === "tie" ? tieText : v.winner === "direct" ? t("Direct sources win") : v.winner ? t("{a} wins", { a: nm(v.winner) }) : t("No winner");
  const yes = (a: ArmResult) =>
    !checked ? <span className="quiet">{a.answer ? t("Not checked") : t("No answer")}</span>
      : a.correct ? <span className="ok">{t("Yes")}</span>
      : a.stale ? <span className="no stale" title={t("Right as of the nightly load, not now")}>{t("Stale")}</span>
      : <span className="no">{a.answer ? t("No") : t("No answer")}</span>;
  const win = (k: ArmKey) => (v.winner === k || v.tied?.includes(k) ? "win" : "");
  const first = res[0], last = res[res.length - 1];
  // With two agents, one ratio column; with three, a row of each agent's tokens over the last one's.
  const rows: [string, React.ReactNode[], string][] = [
    [checked ? "Correct" : "Answer", res.map(yes), ""],
    ["Tokens", res.map((r) => fmt(r.tokens.total)), v.token_ratio ? `${v.token_ratio}x` : ""],
    ["Time", res.map((r) => `${r.elapsed_s.toFixed(1)} s`), v.latency_ratio ? `${v.latency_ratio}x` : ""],
    ["Turns", res.map((r) => r.turns), ratioText(first.turns, last.turns)],
    ["Tool calls", res.map((r) => r.tool_calls), ratioText(first.tool_calls, last.tool_calls)],
  ];
  if (!two)
    rows.splice(2, 0, [t("Tokens ÷ {b}", { b: t(ARM_INFO[kb].short) }), keys.map((k) => {
      const x = v.ratios?.[k]?.tokens;
      return x == null ? "" : `${x}x`;
    }), ""]);
  return (
    <section className="verdict" id="verdict">
      <h2>
        {title}
        <span className={"tag" + (checked ? "" : " own")}>{checked ? t("Prepared question, answer checked") : t("Your own question")}</span>
        {run.mode === "replay" && <span className="tag">{t("Recorded {d}", { d: run.recordedAt?.slice(0, 10) ?? "" })}</span>}
        {!run.comparable && <span className="tag">{t("Development backend: tokens not comparable with Bedrock")}</span>}
      </h2>
      <div className="why">{v.why}</div>
      <div className="tablewrap">
        <table>
          <thead>
            <tr>
              <th></th>
              {keys.map((k) => <th key={k}>{nm(k)}</th>)}
              {two && <th className="num">{t("Ratio ({a} ÷ {b})", { a: t(ARM_INFO[ka].short), b: t(ARM_INFO[kb].short) })}</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, cells, r]) => (
              <tr key={label}>
                <td>{t(label)}</td>
                {cells.map((c, i) => <td key={keys[i]} className={label === "Tokens" ? win(keys[i]) : ""}>{c}</td>)}
                {two && <td className="num">{r}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {checked ? (
        <div className="ctx">
          {t("Expected answer: {x}", { x: v.expected })}
          {v.live ? " " + (v.live.at_load
            ? t("(computed from the live sources during the run; as of the nightly load it was {y})", { y: v.live.at_load })
            : t("(computed from the live sources during the run)")) : ""}. {v.rule}
        </div>
      ) : (
        <div className="ctx">{v.rule}</div>
      )}
      {v.context && <div className="ctx">{t("Model: {m}.", { m: run.modelLabel })} {v.context}</div>}
      <div className="vlinks">
        <button type="button" className="linkbtn" onClick={() => onLink("why")}>{t("Why the gap?")}</button>
        <button type="button" className="linkbtn" onClick={() => onLink("same")}>{t("See the same customer both ways")}</button>
        <button type="button" className="linkbtn" onClick={() => onLink("how")}>{t("How Tapstate does this")}</button>
      </div>
    </section>
  );
}

/* ---------- bot check ---------- */

declare global {
  interface Window {
    turnstile?: { render: (el: HTMLElement, o: object) => string; reset: (id?: string) => void };
  }
}

function useTurnstile(siteKey: string | null | undefined) {
  const ref = useRef<HTMLDivElement>(null);
  const [token, setToken] = useState<string | null>(null);
  const widget = useRef<string | null>(null);
  useEffect(() => {
    if (!siteKey || !ref.current) return;
    const render = () => {
      if (!window.turnstile || !ref.current || widget.current) return;
      widget.current = window.turnstile.render(ref.current, {
        sitekey: siteKey,
        callback: (t: string) => setToken(t),
        "expired-callback": () => setToken(null),
      });
    };
    if (window.turnstile) render();
    else {
      const s = document.createElement("script");
      s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      s.async = true;
      s.onload = render;
      document.head.appendChild(s);
    }
  }, [siteKey]);
  const reset = useCallback(() => {
    setToken(null);
    if (window.turnstile && widget.current) window.turnstile.reset(widget.current);
  }, []);
  return { ref, token, reset, needed: !!siteKey };
}

/* ---------- the page ---------- */

const backendText = (t: T, b?: string) =>
  !b ? "" : b === "bedrock" ? t("on AWS Bedrock") : b === "claude-code" ? t("through Claude Code, for development") : t("on the {b} backend", { b });

const REASON: Record<string, string> = {
  live_off: "Live runs are switched off right now.",
  budget: "Today's budget for live runs is used up; it resets at 00:00 UTC.",
  visitor_limit: "You've used today's live runs; they reset at 00:00 UTC.",
};

const TOUR: TourStep[] = [
  { target: "t-picker", title: "Pick a question", text: "Choose one of the prepared questions. Each one has a known answer, so both agents can be checked. The note under the list says why it is easy or hard. You can also write your own question at the end of the list; it runs the same way but isn't checked." },
  { target: "t-direct", title: "Two agents, same model", text: "Both chat windows run the same model, prompt and tools; only the data they reach differs. By default the left one reads the six source systems and the right one reads Tapstate's operational state layer. Under Agents to compare you can swap in a nightly warehouse instead." },
  { target: "t-tokens", title: "Why tokens climb", text: "Every row an agent reads lands in its context and is re-read on every later turn. The panel lists each turn, query and result, so you can see where the tokens go." },
  { target: "t-side", title: "Settings", text: "The gear opens the run settings: the model both agents use, which agents to compare, and whether to run live or play a recorded run." },
  { target: "t-fresh", title: "Live data", text: "The sources change all day. This shows how far Tapstate is behind them, so you can see its answers are current." },
  { target: "t-send", title: "Then the verdict", text: "Send it. When the agents finish, a correct answer beats a wrong one; among the right ones, the one using 1.2x fewer tokens or better wins, otherwise it's a tie. Questions about today's changes run three agents, adding a nightly warehouse." },
];

const GROUP_ORDER = ["one_system", "one_customer", "many_customers", "freshness"];
const groupOf = (q: Question) => (q.freshness ? "freshness" : q.group);
// A live question's clock is filled in when it runs; the list shows it without.
// The picker's last entry: the visitor writes their own question, which runs live and is not checked.
const CUSTOM = "__custom";
const customQuestion = (text: string): Question => ({
  id: "custom", group: "custom", systems: [], text, why: "", recorded: {} as Question["recorded"], live: false, freshness: false,
});

const pickerText = (t: string) => t.replace(/^Current time: \{now\}\.\s*/, "").replace("{today}", "today");

/** A question as shown: translated, with a live question's clock ("Current time: …. ") kept as filled in. */
function questionText(t: T, text: string): string {
  const m = /^Current time: (.+?)\. (.*)$/s.exec(text);
  if (!m) return t(text);
  if (m[1] === "{now}") return t(pickerText(m[2]));
  return t("Current time: {now}.", { now: m[1] }) + " " + t(pickerText(m[2]));
}
// The load time as the site's clock wrote it (Singapore time), not converted to the visitor's zone.
const siteTime = (iso: string) => `${iso.slice(0, 10)} ${iso.slice(11, 16)} SGT`;

export default function Demo({ status, refreshStatus, tourKey }: { status: Status | null; refreshStatus: () => void; tourKey: number }) {
  const t = useT();
  const { lang } = useLang();
  const reason = (r?: string | null) => (REASON[r ?? ""] ? t(REASON[r ?? ""]) : "");
  const [questions, setQuestions] = useState<Question[]>([]);
  const [models, setModels] = useState<Model[]>([]);
  const [model, setModel] = useState("");
  const [replays, setReplays] = useState<ReplaySummary[]>([]);
  const [sel, setSel] = useState<string>("");
  const [own, setOwn] = useState("");
  const [sameOpen, setSameOpen] = useState(false);
  const [howOpen, setHowOpen] = useState(false);
  const scrollTo = (id: string) => setTimeout(() => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" }), 30);
  const link = (to: "why" | "same" | "how") => {
    if (to === "same") setSameOpen(true);
    if (to === "how") setHowOpen(true);
    scrollTo(to === "why" ? "why-gap" : to === "same" ? "same-customer" : "how-tapstate");
  };
  const showHot = (k: string) => {
    const i = run?.pair.indexOf(k as ArmKey) ?? -1;
    if (i >= 0) setTab(i);
    scrollTo(`hot-${k}`);
  };
  const [mode, setMode] = useState<"live" | "replay">("live");
  const [showSet, setShowSet] = useState(false);
  const setRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!showSet) return;
    const away = (e: MouseEvent) => { if (setRef.current && !setRef.current.contains(e.target as Node)) setShowSet(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setShowSet(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [showSet]);
  const [modeTouched, setModeTouched] = useState(false);
  const [run, setRun] = useState<RunState | null>(null);
  const [pair, setPair] = useState<Pair>(DEFAULT_PAIR);
  const [pairTouched, setPairTouched] = useState(false);
  const [notice, setNotice] = useState<{ text: string; replay?: boolean } | null>(null);
  const [gateFor, setGateFor] = useState<"live" | "replay" | null>(null);    // the e-mail popup, and the run it holds
  const [now, setNow] = useState(Date.now());
  const [loadError, setLoadError] = useState<string | null>(null);
  const stop = useRef<(() => void) | null>(null);
  const bot = useTurnstile(status?.turnstile_site_key);

  useEffect(() => {
    Promise.all([api.questions(), api.models(), api.replays()])
      .then(([q, m, r]) => {
        setQuestions(q.questions);
        setModels(m.models);
        setModel(m.default);
        setReplays(r.replays);
        const first = q.questions.find((x) => x.group === "many_customers") ?? q.questions[0];
        if (first) setSel(first.id);
      })
      .catch(() => setLoadError("The demo server isn't reachable right now. Please try again in a minute."));
    return () => stop.current?.();
  }, []);

  // Live when it's available, otherwise the recordings; the visitor's own choice wins once made.
  useEffect(() => {
    if (status && !modeTouched) setMode(status.live || !replays.length ? "live" : "replay");
  }, [status, modeTouched, replays]);

  const running = !!run && !run.verdict && !run.error;
  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(id);
  }, [running]);

  const isCustom = sel === CUSTOM;
  const customOn = !!status?.custom?.enabled;
  const ownText = own.replace(/\s+/g, " ").trim();
  const ownMin = status?.custom?.min_chars ?? 12, ownMax = status?.custom?.max_chars ?? 300;
  const ownOk = ownText.length >= ownMin && ownText.length <= ownMax;
  const q = isCustom ? (ownOk ? customQuestion(ownText) : null) : questions.find((x) => x.id === sel) ?? null;
  const effMode: "live" | "replay" = isCustom ? "live" : mode;
  const qReplays = useMemo(() => replays.filter((r) => r.question_id === sel && samePair(r.arms, pair)), [replays, sel, pair]);
  const shown: Pair = run?.pair ?? pair;
  const three = shown.length === 3;
  const [tab, setTab] = useState(0);       // on narrow screens, three agents become tabs
  const tabbed = (i: number) => (three && i !== tab ? " tabhide" : "");
  const replayFor = qReplays.find((r) => r.model === model) ?? qReplays[0];
  const modelLabel = models.find((m) => m.id === model)?.label ?? model;
  const modelNote = models.find((m) => m.id === model)?.note;
  // The owner's private model (Claude Code headless) runs on their own subscription: no budget or visitor limit.
  const isPrivate = !!models.find((m) => m.id === model)?.private;
  const liveOk = isPrivate || !!status?.live;
  const hasReplays = replays.length > 0;

  const begin = async (as: "live" | "replay") => {
    if (!q) return;
    setNotice(null);
    stop.current?.();
    try {
      const res = await api.start({
        question_id: isCustom ? "custom" : q.id,
        text: isCustom ? q.text : undefined,
        model,
        mode: as,
        arms: pair,
        lang,
        turnstile_token: as === "live" ? bot.token ?? undefined : undefined,
      });
      if (as === "live") bot.reset();
      let state: RunState = {
        id: res.id,
        mode: res.mode,
        question: q,
        modelLabel: as === "replay" ? replayFor?.model_label ?? modelLabel : modelLabel,
        queued: null,
        started: false,
        startedAt: Date.now(),
        comparable: true,
        backend: isPrivate ? "claude-code" : status?.backend ?? "",
        pair,
        arms: Object.fromEntries(pair.map((k) => [k, emptyArm()])),
        verdict: null,
        error: null,
      };
      setRun(state);
      stop.current = follow(res.id, (e) => {
        state = apply(state, e);
        setRun(state);
        if (e.type === "verdict" || e.type === "error") refreshStatus();
      });
    } catch (err) {
      if (err instanceof Refusal && err.code === "email_required") setGateFor(as);
      else if (err instanceof Refusal) setNotice({ text: err.message, replay: err.replay });
      else setNotice({ text: (err as Error).message });
      if (as === "live") bot.reset();
      refreshStatus();
    }
  };

  // The agent that used the most tokens has its costliest turn marked.
  const heavy = run?.verdict
    ? run.pair.reduce<ArmKey | null>((h, k) => (!h || (run.arms[k]?.result?.tokens.total ?? 0) > (run.arms[h]?.result?.tokens.total ?? 0) ? k : h), null)
    : null;
  const canSend = !!q && !running && (effMode === "replay" ? !!replayFor : liveOk && (isPrivate || !bot.needed || !!bot.token));

  return (
    <main className="demo nosidebar">

      <div className="mainpane">
        <section className="askbar" id="t-picker">
          <div className="askhead">
            <h1 className="hello">{t("Ask the bank's agents a question")}</h1>
            <div className="setwrap" ref={setRef}>
              <button type="button" className="setbtn" id="t-side" aria-haspopup="dialog" aria-expanded={showSet}
                onClick={() => setShowSet((v) => !v)} title={t("Run settings")}>
                <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M19.4 13a7.6 7.6 0 0 0 0-2l2-1.6-2-3.4-2.4 1a7.3 7.3 0 0 0-1.7-1L15 3.5h-4l-.3 2.5a7.3 7.3 0 0 0-1.7 1l-2.4-1-2 3.4 2 1.6a7.6 7.6 0 0 0 0 2l-2 1.6 2 3.4 2.4-1a7.3 7.3 0 0 0 1.7 1l.3 2.5h4l.3-2.5a7.3 7.3 0 0 0 1.7-1l2.4 1 2-3.4-2-1.6ZM12 15.5A3.5 3.5 0 1 1 12 8.5a3.5 3.5 0 0 1 0 7Z" /></svg>
                <span className="setsum">{modelLabel} · {mode === "live" ? t("Live") : t("Replay")}{status ? " · " + t("${n} left", { n: status.budget.left_usd.toFixed(2) }) : ""}</span>
              </button>
              {showSet && (
                <div className="setpop" role="dialog" aria-label={t("Run settings")}>
                  <div className="sidebox">
                    <label className="slabel" htmlFor="model">{t("Model (both agents)")}</label>
                    <select id="model" className="modelpick" value={model} onChange={(e) => setModel(e.target.value)} disabled={running}>
                      {["good", "weak"].map((k) => {
                        const ms = models.filter((m) => m.tool_use === k && !m.private);
                        if (!ms.length) return null;
                        return (
                          <optgroup key={k} label={k === "good" ? t("Good at tool use") : t("Weaker at tool use (may not finish)")}>
                            {ms.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                          </optgroup>
                        );
                      })}
                      {models.some((m) => m.private) && (
                        <optgroup label={t("Private (self-testing)")}>
                          {models.filter((m) => m.private).map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                        </optgroup>
                      )}
                    </select>
                    {modelNote && <div className="snote">{t(modelNote)}</div>}
                  </div>
                  <div className="sidebox">
                    <label className="slabel" htmlFor="pair">{t("Agents to compare")}</label>
                    <select id="pair" className="modelpick" value={pairKey(pair)} disabled={running}
                      onChange={(e) => { setPair(PAIRS.find((p) => pairKey(p.pair) === e.target.value)!.pair); setPairTouched(true); }}>
                      {PAIRS.map((p) => <option key={pairKey(p.pair)} value={pairKey(p.pair)}>{t(p.label)}</option>)}
                    </select>
                    <div className="snote">{t(PAIRS.find((p) => pairKey(p.pair) === pairKey(pair))?.note ?? "")}</div>
                  </div>
                  <div className="sidebox">
                    <div className="slabel">{t("Run mode")}</div>
                    <div className="moderow" role="radiogroup" aria-label={t("Run mode")}>
                      <label className={liveOk ? "" : "dis"} title={liveOk ? t("Run both agents now") : reason(status?.reason)}>
                        <input type="radio" name="mode" checked={mode === "live"} disabled={!liveOk}
                          onChange={() => { setMode("live"); setModeTouched(true); }} />
                        {t("Live")}
                      </label>
                      {hasReplays && (
                        <label title={t("Play a recorded run of this question")}>
                          <input type="radio" name="mode" checked={mode === "replay"}
                            onChange={() => { setMode("replay"); setModeTouched(true); }} />
                          {t("Instant replay")}
                        </label>
                      )}
                    </div>
                    {mode === "live" && status && !liveOk && (
                      <div className="snote">
                        {reason(status.reason) || t("Live runs are not available.")}{" "}
                        {hasReplays ? t("Replays still work.") : t("There are no recordings yet.")}
                      </div>
                    )}
                    {mode === "replay" && replayFor && <div className="snote">{t("Plays a run recorded on {d} with {m}.", { d: replayFor.recorded_at.slice(0, 10), m: replayFor.model_label })}</div>}
                    {mode === "replay" && q && !replayFor && <div className="snote">{t("No recording of this question yet.")}</div>}
                  </div>
                  {status && (
                    <div className="sidebox">
                      <div className="slabel">{t("Today")}</div>
                      <div className="snote">
                        {t("${a} of ${b} live budget left", { a: status.budget.left_usd.toFixed(2), b: status.budget.daily_usd.toFixed(0) })}<br />
                        {t("{a} of {b} live runs left for you", { a: status.visitor.runs_left, b: status.visitor.per_day })}
                      </div>
                    </div>
                  )}
                  <button type="button" className="setdone" onClick={() => setShowSet(false)}>{t("Done")}</button>
                </div>
              )}
            </div>
          </div>
          {loadError && <div className="notice">{t(loadError)}</div>}
          <form
            className="askrow"
            onSubmit={(e) => {
              e.preventDefault();
              if (canSend) begin(effMode);
            }}
          >
            <select className="qpick" aria-label={t("Question")} value={sel} disabled={running}
              onChange={(e) => {
                setSel(e.target.value);
                setNotice(null);
                // Questions about today's changes are about freshness: show the warehouse next to Tapstate.
                const nq = questions.find((x) => x.id === e.target.value);
                if (nq?.freshness && !pairTouched) setPair(FRESHNESS_AGENTS);
                else if (nq && !nq.freshness && !pairTouched) setPair(DEFAULT_PAIR);
              }}>
              {GROUP_ORDER.map((g) => {
                const qs = questions.filter((x) => groupOf(x) === g);
                if (!qs.length) return null;
                return (
                  <optgroup key={g} label={t(GROUP_LABELS[g]?.long ?? g)}>
                    {qs.map((x) => <option key={x.id} value={x.id}>{t(x.title ?? pickerText(x.text))}</option>)}
                  </optgroup>
                );
              })}
              {customOn && (
                <optgroup label={t("Your own question (not checked)")}>
                  <option value={CUSTOM}>{t("Write your own question…")}</option>
                </optgroup>
              )}
            </select>
            <button className="sendbtn" id="t-send" type="submit" disabled={!canSend}>
              {effMode === "replay" ? t("Play recorded run") : t("Send to Chat Agent")}
            </button>
          </form>
          {isCustom && (
            <div className="ownq">
              <textarea aria-label={t("Your question")} rows={3} maxLength={ownMax + 50} value={own} disabled={running}
                placeholder={t("For example: Which branch has the most customers with a frozen card?")}
                onChange={(e) => { setOwn(e.target.value); setNotice(null); }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (canSend) begin("live"); }
                }} />
              <div className="ownmeta">
                <span>
                  <Rich s={t("<b>Not checked.</b> Your own question has no expected answer, so no agent wins: the verdict compares tokens, time and turns, and says whether the answers agree. Ask about the bank's data; the agents can only read it.")} />
                  {lang !== "en" && " " + t("The agents work in English; a question in another language is sent to them as you wrote it.")}
                </span>
                <span className={ownText.length > ownMax ? "over" : "quiet"}>{ownText.length}/{ownMax}</span>
              </div>
            </div>
          )}
          {bot.needed && effMode === "live" && <div className="ts" ref={bot.ref} />}
          {q && !isCustom && (
            <div className="whyline">
              <b>{t("Why this one?")}</b> {t(q.why)} {t("Systems it needs: {s}.", { s: q.systems.map((x) => t(sysLabel(x))).join(t(", ")) })}
            </div>
          )}
          {notice && (
            <div className="notice">
              {notice.text}{" "}
              {notice.replay
                ? <button type="button" className="linkbtn" onClick={() => begin("replay")}>{t("Watch the recording instead")}</button>
                : !isCustom && <span className="quiet">{t("There is no recording of this question yet.")}</span>}
            </div>
          )}
        </section>

        {three && (
          <div className="agenttabs" role="tablist" aria-label={t("Agents")}>
            {shown.map((k, i) => (
              <button key={k} type="button" role="tab" aria-selected={i === tab} className={i === tab ? "on" : ""}
                style={{ ["--c" as string]: ARM_INFO[k].color }} onClick={() => setTab(i)}>
                <span className="capdot" />{t(TAB_NAME[k])}
                {run?.arms[k]?.result && <span className="tabtok">{fmt(run.arms[k]!.result!.tokens.total)}</span>}
              </button>
            ))}
          </div>
        )}
        <section className={"pair" + (three ? " three" : "")}>
          {shown.map((k, i) => (
            <div className={"col" + tabbed(i)} key={k}>
              <ChatWindow arm={k} state={run?.arms[k] ?? emptyArm()} run={run} tourId={i === 0 ? "t-direct" : undefined} />
            </div>
          ))}
        </section>

        <div className="runnote">
          <div className="snote">
            {t("Same model ({m}), same prompt and tools. Only the data differs.", { m: `${run?.modelLabel ?? modelLabel} ${backendText(t, run?.backend ?? (isPrivate ? "claude-code" : status?.backend))}`.trim() })}
          </div>
          {!status?.freshness?.live && (
            <div className="snote">
              {t("The sources are not changing right now, so every agent reads the same data, and the nightly warehouse matches the others.")}
            </div>
          )}
          {status?.freshness?.live && (
            <div className="snote">
              {t("All agents read the same live data. The sources change all day; the warehouse was last loaded at {at}. Expected answers are computed from the sources while the run happens.", { at: status.freshness.warehouse_loaded_at ? siteTime(status.freshness.warehouse_loaded_at) : "00:00" })}
            </div>
          )}
        </div>
        {run?.error && <div className="notice">{t("The run stopped: {e}", { e: run.error })}</div>}
        {run?.verdict && <VerdictCard run={run} onLink={link} />}
        {run?.verdict && <WhyGap arms={run.pair.filter((k) => run.arms[k]).map((k) => exArm(k, run.arms[k]!))} onShow={showHot} />}
        {run?.verdict && (
          <>
            <details className="explain" id="same-customer" open={sameOpen} onToggle={(e) => setSameOpen((e.target as HTMLDetailsElement).open)}>
              <summary>{t("The same customer, both ways")}</summary>
              {sameOpen && <SameCustomer />}
            </details>
            <details className="explain" id="how-tapstate" open={howOpen} onToggle={(e) => setHowOpen((e.target as HTMLDetailsElement).open)}>
              <summary>{t("How Tapstate does this")}</summary>
              <HowTapstate />
            </details>
          </>
        )}

        <section className={"pair" + (three ? " three" : "")}>
          {shown.map((k, i) => (
            <div className={"col" + tabbed(i)} key={k}>
              <DetailPanel arm={k} state={run?.arms[k] ?? emptyArm()} run={run} now={now} mark={k === heavy} tourCounters={i === 0 ? "t-tokens" : undefined} />
            </div>
          ))}
        </section>
      </div>
      <Tour steps={TOUR} restart={tourKey} />
      {gateFor && (
        <EmailGate after={status?.gate?.after ?? 3} verify={status?.gate?.verify ?? false} onClose={() => setGateFor(null)}
          onVerified={() => { const as = gateFor; setGateFor(null); refreshStatus(); begin(as); }} />
      )}
    </main>
  );
}
