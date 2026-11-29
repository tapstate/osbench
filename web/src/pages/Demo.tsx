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
  answered: "submitted its answer",
  no_answer: "stopped without submitting",
  max_turns: "hit the 20-turn limit",
  token_limit: "hit the token limit",
  timeout: "ran out of time",
  error: "stopped on an error",
  throttled: "was throttled by Bedrock",
};

function activity(state: ArmState): string {
  const last = [...state.steps].reverse().find((s) => s.kind === "tool") as { kind: "tool"; ev: RunEvent } | undefined;
  if (!last) return "Thinking";
  const ev = last.ev;
  if (ev.tool === "execute_python") return "Running Python on its results";
  if (ev.tool === "list_db") return `Looking at ${sysLabel(ev.system as string)}'s tables`;
  return `Querying ${sysLabel(ev.system as string)}`;
}

/** A chat window: the question, a working indicator, then the agent's answer. */
function ChatWindow({ arm, state, run, tourId }: { arm: ArmKey; state: ArmState; run: RunState | null; tourId?: string }) {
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
          <div className="captitle">{info.caption}</div>
          <div className="capdesc">{info.desc}</div>
        </div>
      </div>
      <div className="chatbody" ref={box} aria-live="polite">
        {!run && <div className="chatempty">Pick a question and send it to both agents.</div>}
        {run && (
          <div className="msg user">
            <div className="ububble">{run.question.text}</div>
          </div>
        )}
        {run && run.queued != null && !run.started && (
          <div className="msg bot"><span className="avatar">{info.initial}</span><div className="btext quiet">Waiting for a free slot (position {run.queued})…</div></div>
        )}
        {working && (
          <div className="msg bot">
            <span className="avatar">{info.initial}</span>
            <div className="btext quiet">
              {activity(state)}<span className="dots"><i /><i /><i /></span>
              <div className="sub">{state.queries} {state.queries === 1 ? "step" : "steps"} so far · {fmt(state.tokens)} tokens</div>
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
                <div className="quiet">I couldn't find an answer.</div>
              )}
              {res.error && (res.stop === "throttled" || res.stop === "error") && (
                <div className="errtext">{res.stop === "throttled" ? res.error : `Error: ${res.error.slice(0, 300)}`}</div>
              )}
              <div className="sub">
                {res.answer && !res.submitted ? "Taken from its final message; it " : "It "}
                {STOP_TEXT[res.stop] ?? res.stop} · {fmt(res.tokens.total)} tokens · {res.elapsed_s.toFixed(1)} s
              </div>
            </div>
          </div>
        )}
      </div>
      <div className="fakeinput" aria-hidden="true">
        <span>Message the agent</span>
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
  const rows = ev.rows as number | undefined;
  const chars = (ev.context_chars as number) ?? 0;
  const total = (ev.result_chars as number) ?? chars;
  let title: React.ReactNode;
  if (ev.tool === "return_answer") title = <>Submitted its answer</>;
  else if (ev.tool === "execute_python") title = <>Ran <b>Python</b></>;
  else if (ev.tool === "list_db") title = <>Listed tables in <b>{sysLabel(ev.system as string)}</b></>;
  else title = <>Queried <b>{sysLabel(ev.system as string)}</b></>;
  const sample = ev.sample as { columns: string[]; rows: unknown[][] } | undefined;
  return (
    <div className={"tooldetail" + (ev.ok ? "" : " err")}>
      <div className="tdhead">
        <span>{title}</span>
        {ev.tool !== "return_answer" && (
          <span className="tdsize">
            {rows != null && ev.tool === "query_db" && <>{fmt(rows)} {rows === 1 ? "row" : "rows"} · </>}
            +{fmt(chars)} chars to context{total > chars ? ` (of ${fmt(total)})` : ""}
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
  const info = ARM_INFO[arm];
  // Once the run has its verdict, the costliest turn is marked with what made it costly.
  const hot = mark && run?.verdict && state.result ? stats(exArm(arm, state)).hot : null;
  let inHot = false;
  const secs = state.result ? state.result.elapsed_s : run?.started ? Math.max(0, (now - run.startedAt) / 1000) : 0;
  return (
    <div className="detail" style={{ ["--c" as string]: info.color }}>
      <div className="dhead">
        <div className="dtitle">What the agent did</div>
        <div className="counters" id={tourCounters}>
          <div>Tokens<b>{fmt(state.tokens)}</b></div>
          <div>Turns<b>{state.turns}</b></div>
          <div>Queries<b>{state.queries}</b></div>
          <div>Rows read<b>{fmt(state.rows)}</b></div>
          <div>Time<b>{secs.toFixed(1)} s</b></div>
        </div>
      </div>
      <div className="dsteps">
        {!state.steps.length && <div className="chatempty">Each turn, query and result appears here.</div>}
        {state.steps.map((s, i) => {
          if (s.kind === "turn") inHot = !!hot && s.turn === hot.turn;
          return s.kind === "turn" ? (
            <div className={"turn" + (inHot ? " hot" : "")} key={i} id={inHot ? `hot-${arm}` : undefined}>
              {inHot && <div className="hottag">Costliest step · {hot!.cause}</div>}
              <div className="turnhead"><span>Turn {s.turn}</span><span>{fmt(s.tokens)} tokens</span></div>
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
  const v = run.verdict!;
  const checked = v.checked !== false;
  const keys = run.pair;
  const ka = keys[0], kb = keys[keys.length - 1];
  const res = keys.map((k) => v.arms?.[k] ?? run.arms[k]!.result!);
  const two = keys.length === 2;
  const tieText = v.tied && v.tied.length < keys.length ? `Tie: ${v.tied.map((k) => ARM_INFO[k].name).join(" and ")}` : "Tie";
  const title = !checked ? "Answer not checked" :
    v.winner === "tie" ? tieText : v.winner ? `${ARM_INFO[v.winner].name} ${v.winner === "direct" ? "win" : "wins"}` : "No winner";
  const yes = (a: ArmResult) =>
    !checked ? <span className="quiet">{a.answer ? "Not checked" : "No answer"}</span>
      : a.correct ? <span className="ok">Yes</span>
      : a.stale ? <span className="no stale" title="Right as of the nightly load, not now">Stale</span>
      : <span className="no">{a.answer ? "No" : "No answer"}</span>;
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
    rows.splice(2, 0, [`Tokens ÷ ${ARM_INFO[kb].short}`, keys.map((k) => {
      const x = v.ratios?.[k]?.tokens;
      return x == null ? "" : `${x}x`;
    }), ""]);
  return (
    <section className="verdict" id="verdict">
      <h2>
        {title}
        <span className={"tag" + (checked ? "" : " own")}>{checked ? "Prepared question, answer checked" : "Your own question"}</span>
        {run.mode === "replay" && <span className="tag">Recorded {run.recordedAt?.slice(0, 10)}</span>}
        {!run.comparable && <span className="tag">Development backend: tokens not comparable with Bedrock</span>}
      </h2>
      <div className="why">{v.why}</div>
      <div className="tablewrap">
        <table>
          <thead>
            <tr>
              <th></th>
              {keys.map((k) => <th key={k}>{ARM_INFO[k].name}</th>)}
              {two && <th className="num">Ratio ({ARM_INFO[ka].short} ÷ {ARM_INFO[kb].short})</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, cells, r]) => (
              <tr key={label}>
                <td>{label}</td>
                {cells.map((c, i) => <td key={keys[i]} className={label === "Tokens" ? win(keys[i]) : ""}>{c}</td>)}
                {two && <td className="num">{r}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {checked ? (
        <div className="ctx">
          Expected answer: {v.expected}
          {v.live ? <> (computed from the live sources during the run{v.live.at_load ? <>; as of the nightly load it was {v.live.at_load}</> : null})</> : null}. {v.rule}
        </div>
      ) : (
        <div className="ctx">{v.rule}</div>
      )}
      {v.context && <div className="ctx">Model: {run.modelLabel}. {v.context}</div>}
      <div className="vlinks">
        <button type="button" className="linkbtn" onClick={() => onLink("why")}>Why the gap?</button>
        <button type="button" className="linkbtn" onClick={() => onLink("same")}>See the same customer both ways</button>
        <button type="button" className="linkbtn" onClick={() => onLink("how")}>How Tapstate does this</button>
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

const backendText = (b?: string) =>
  !b ? "" : b === "bedrock" ? "on AWS Bedrock" : b === "claude-code" ? "through Claude Code, for development" : `on the ${b} backend`;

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
// The load time as the site's clock wrote it (Singapore time), not converted to the visitor's zone.
const siteTime = (iso: string) => `${iso.slice(0, 10)} ${iso.slice(11, 16)} SGT`;

export default function Demo({ status, refreshStatus, tourKey }: { status: Status | null; refreshStatus: () => void; tourKey: number }) {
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
  const liveOk = !!status?.live;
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
        backend: status?.backend ?? "",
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
      if (err instanceof Refusal) setNotice({ text: err.message, replay: err.replay });
      else setNotice({ text: (err as Error).message });
      if (as === "live") bot.reset();
      refreshStatus();
    }
  };

  // The agent that used the most tokens has its costliest turn marked.
  const heavy = run?.verdict
    ? run.pair.reduce<ArmKey | null>((h, k) => (!h || (run.arms[k]?.result?.tokens.total ?? 0) > (run.arms[h]?.result?.tokens.total ?? 0) ? k : h), null)
    : null;
  const canSend = !!q && !running && (effMode === "replay" ? !!replayFor : liveOk && (!bot.needed || !!bot.token));

  return (
    <main className="demo nosidebar">

      <div className="mainpane">
        <section className="askbar" id="t-picker">
          <div className="askhead">
            <h1 className="hello">Ask the bank's agents a question</h1>
            <div className="setwrap" ref={setRef}>
              <button type="button" className="setbtn" id="t-side" aria-haspopup="dialog" aria-expanded={showSet}
                onClick={() => setShowSet((v) => !v)} title="Run settings">
                <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path fill="currentColor" d="M19.4 13a7.6 7.6 0 0 0 0-2l2-1.6-2-3.4-2.4 1a7.3 7.3 0 0 0-1.7-1L15 3.5h-4l-.3 2.5a7.3 7.3 0 0 0-1.7 1l-2.4-1-2 3.4 2 1.6a7.6 7.6 0 0 0 0 2l-2 1.6 2 3.4 2.4-1a7.3 7.3 0 0 0 1.7 1l.3 2.5h4l.3-2.5a7.3 7.3 0 0 0 1.7-1l2.4 1 2-3.4-2-1.6ZM12 15.5A3.5 3.5 0 1 1 12 8.5a3.5 3.5 0 0 1 0 7Z" /></svg>
                <span className="setsum">{modelLabel} · {mode === "live" ? "Live" : "Replay"}{status ? ` · $${status.budget.left_usd.toFixed(2)} left` : ""}</span>
              </button>
              {showSet && (
                <div className="setpop" role="dialog" aria-label="Run settings">
                  <div className="sidebox">
                    <label className="slabel" htmlFor="model">Model (both agents)</label>
                    <select id="model" className="modelpick" value={model} onChange={(e) => setModel(e.target.value)} disabled={running}>
                      {["good", "weak"].map((k) => {
                        const ms = models.filter((m) => m.tool_use === k);
                        if (!ms.length) return null;
                        return (
                          <optgroup key={k} label={k === "good" ? "Good at tool use" : "Weaker at tool use (may not finish)"}>
                            {ms.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                          </optgroup>
                        );
                      })}
                    </select>
                    {modelNote && <div className="snote">{modelNote}</div>}
                  </div>
                  <div className="sidebox">
                    <label className="slabel" htmlFor="pair">Agents to compare</label>
                    <select id="pair" className="modelpick" value={pairKey(pair)} disabled={running}
                      onChange={(e) => { setPair(PAIRS.find((p) => pairKey(p.pair) === e.target.value)!.pair); setPairTouched(true); }}>
                      {PAIRS.map((p) => <option key={pairKey(p.pair)} value={pairKey(p.pair)}>{p.label}</option>)}
                    </select>
                    <div className="snote">{PAIRS.find((p) => pairKey(p.pair) === pairKey(pair))?.note}</div>
                  </div>
                  <div className="sidebox">
                    <div className="slabel">Run mode</div>
                    <div className="moderow" role="radiogroup" aria-label="Run mode">
                      <label className={liveOk ? "" : "dis"} title={liveOk ? "Run both agents now" : REASON[status?.reason ?? ""] ?? ""}>
                        <input type="radio" name="mode" checked={mode === "live"} disabled={!liveOk}
                          onChange={() => { setMode("live"); setModeTouched(true); }} />
                        Live
                      </label>
                      {hasReplays && (
                        <label title="Play a recorded run of this question">
                          <input type="radio" name="mode" checked={mode === "replay"}
                            onChange={() => { setMode("replay"); setModeTouched(true); }} />
                          Instant replay
                        </label>
                      )}
                    </div>
                    {mode === "live" && status && !liveOk && (
                      <div className="snote">
                        {REASON[status.reason ?? ""] ?? "Live runs are not available."}{" "}
                        {hasReplays ? "Replays still work." : "There are no recordings yet."}
                      </div>
                    )}
                    {mode === "replay" && replayFor && <div className="snote">Plays a run recorded on {replayFor.recorded_at.slice(0, 10)} with {replayFor.model_label}.</div>}
                    {mode === "replay" && q && !replayFor && <div className="snote">No recording of this question yet.</div>}
                  </div>
                  {status && (
                    <div className="sidebox">
                      <div className="slabel">Today</div>
                      <div className="snote">
                        ${status.budget.left_usd.toFixed(2)} of ${status.budget.daily_usd.toFixed(0)} live budget left<br />
                        {status.visitor.runs_left} of {status.visitor.per_day} live runs left for you
                      </div>
                    </div>
                  )}
                  <button type="button" className="setdone" onClick={() => setShowSet(false)}>Done</button>
                </div>
              )}
            </div>
          </div>
          {loadError && <div className="notice">{loadError}</div>}
          <form
            className="askrow"
            onSubmit={(e) => {
              e.preventDefault();
              if (canSend) begin(effMode);
            }}
          >
            <select className="qpick" aria-label="Question" value={sel} disabled={running}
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
                  <optgroup key={g} label={GROUP_LABELS[g]?.long ?? g}>
                    {qs.map((x) => <option key={x.id} value={x.id}>{pickerText(x.text)}</option>)}
                  </optgroup>
                );
              })}
              {customOn && (
                <optgroup label="Your own question (not checked)">
                  <option value={CUSTOM}>Write your own question…</option>
                </optgroup>
              )}
            </select>
            <button className="sendbtn" id="t-send" type="submit" disabled={!canSend}>
              {effMode === "replay" ? "Play recorded run" : "Send to Chat Agent"}
            </button>
          </form>
          {isCustom && (
            <div className="ownq">
              <textarea aria-label="Your question" rows={3} maxLength={ownMax + 50} value={own} disabled={running}
                placeholder="For example: Which branch has the most customers with a frozen card?"
                onChange={(e) => { setOwn(e.target.value); setNotice(null); }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (canSend) begin("live"); }
                }} />
              <div className="ownmeta">
                <span>
                  <b>Not checked.</b> Your own question has no expected answer, so no agent wins: the verdict compares
                  tokens, time and turns, and says whether the answers agree. Ask about the bank's data; the agents can
                  only read it.
                </span>
                <span className={ownText.length > ownMax ? "over" : "quiet"}>{ownText.length}/{ownMax}</span>
              </div>
            </div>
          )}
          {bot.needed && effMode === "live" && <div className="ts" ref={bot.ref} />}
          {q && !isCustom && (
            <div className="whyline">
              <b>Why this one?</b> {q.why} Systems it needs: {q.systems.map(sysLabel).join(", ")}.
            </div>
          )}
          {notice && (
            <div className="notice">
              {notice.text}{" "}
              {notice.replay
                ? <button type="button" className="linkbtn" onClick={() => begin("replay")}>Watch the recording instead</button>
                : !isCustom && <span className="quiet">There is no recording of this question yet.</span>}
            </div>
          )}
        </section>

        {three && (
          <div className="agenttabs" role="tablist" aria-label="Agents">
            {shown.map((k, i) => (
              <button key={k} type="button" role="tab" aria-selected={i === tab} className={i === tab ? "on" : ""}
                style={{ ["--c" as string]: ARM_INFO[k].color }} onClick={() => setTab(i)}>
                <span className="capdot" />{TAB_NAME[k]}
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
            Same model ({run?.modelLabel ?? modelLabel} {backendText(run?.backend ?? status?.backend)}), same prompt and tools. Only the data differs.
          </div>
          {!status?.freshness?.live && (
            <div className="snote">
              The sources are not changing right now, so every agent reads the same data, and the nightly warehouse matches the
              others.
            </div>
          )}
          {status?.freshness?.live && (
            <div className="snote">
              All agents read the same live data. The sources change all day; the warehouse was last loaded
              {status.freshness.warehouse_loaded_at ? ` at ${siteTime(status.freshness.warehouse_loaded_at)}` : " at 00:00"}.
              Expected answers are computed from the sources while the run happens.
            </div>
          )}
        </div>
        {run?.error && <div className="notice">The run stopped: {run.error}</div>}
        {run?.verdict && <VerdictCard run={run} onLink={link} />}
        {run?.verdict && <WhyGap arms={run.pair.filter((k) => run.arms[k]).map((k) => exArm(k, run.arms[k]!))} onShow={showHot} />}
        {run?.verdict && (
          <>
            <details className="explain" id="same-customer" open={sameOpen} onToggle={(e) => setSameOpen((e.target as HTMLDetailsElement).open)}>
              <summary>The same customer, both ways</summary>
              {sameOpen && <SameCustomer />}
            </details>
            <details className="explain" id="how-tapstate" open={howOpen} onToggle={(e) => setHowOpen((e.target as HTMLDetailsElement).open)}>
              <summary>How Tapstate does this</summary>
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
    </main>
  );
}
