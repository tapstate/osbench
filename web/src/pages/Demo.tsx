import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  ArmKey,
  ArmResult,
  fmt,
  follow,
  GROUP_LABELS,
  Model,
  Question,
  Refusal,
  ReplaySummary,
  RunEvent,
  Status,
  sysLabel,
  Verdict,
} from "../api";
import Tour, { TourStep } from "../Tour";

/* ---------- picking a question ---------- */

const STOP = new Set(
  "the a an of and or in on to for with what how many is are their them which who customer customers each all any give".split(" "),
);
const words = (t: string) => t.toLowerCase().replace(/[^a-z0-9_ ]/g, " ").split(/\s+/).filter((w) => w && !STOP.has(w));

/** Live runs use prepared questions only, so typed text is matched to the closest one. */
function closest(text: string, qs: Question[]): Question | null {
  const w = new Set(words(text));
  let best = 0;
  let pick: Question | null = null;
  for (const q of qs) {
    const qw = words(q.text + " " + q.systems.join(" "));
    const score = qw.filter((x) => w.has(x)).length / Math.max(1, qw.length);
    if (score > best) {
      best = score;
      pick = q;
    }
  }
  return best > 0.12 ? pick : null;
}

/* ---------- following a run ---------- */

type Step =
  | { kind: "say"; text: string }
  | { kind: "tool"; ev: RunEvent };

type ArmState = { steps: Step[]; tokens: number; turns: number; queries: number; result: ArmResult | null };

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
  arms: Record<ArmKey, ArmState>;
  verdict: (Verdict & { arms?: Record<ArmKey, ArmResult> }) | null;
  error: string | null;
};

const emptyArm = (): ArmState => ({ steps: [], tokens: 0, turns: 0, queries: 0, result: null });

function apply(run: RunState, e: RunEvent): RunState {
  const r = { ...run };
  if (e.type === "queued") r.queued = (e.position as number) ?? null;
  if (e.type === "started") {
    r.started = true;
    r.queued = null;
    r.startedAt = Date.now();
    r.comparable = e.comparable as boolean;
    r.backend = (e.backend as string) || r.backend;
    if (e.mode === "replay") {
      r.recordedAt = e.recorded_at as string;
      r.modelLabel = (e.recorded_model_label as string) || r.modelLabel;
    }
  }
  if (e.arm) {
    const a = { ...r.arms[e.arm], steps: [...r.arms[e.arm].steps] };
    if (e.type === "turn") {
      a.turns = e.turn as number;
      a.tokens = (e.tokens as { total: number }).total;
      const text = ((e.text as string) || "").trim();
      if (text) a.steps.push({ kind: "say", text });
    } else if (e.type === "tool") {
      a.steps.push({ kind: "tool", ev: e });
      if (e.tool !== "return_answer") a.queries += 1;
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

/* ---------- pieces ---------- */

const ARM_INFO: Record<ArmKey, { name: string; desc: string; color: string; tint: string }> = {
  direct: {
    name: "Direct sources",
    desc: "Six databases: Postgres, SQLite, DuckDB, MongoDB, each with its own key format",
    color: "var(--direct)",
    tint: "var(--direct-tint)",
  },
  tapstate: {
    name: "Tapstate",
    desc: "One MongoDB collection, one document per customer, kept current from the six sources",
    color: "var(--state)",
    tint: "var(--state-tint)",
  },
};

function toolTitle(ev: RunEvent) {
  const sys = <b>{sysLabel(ev.system as string)}</b>;
  const rows = ev.rows as number | undefined;
  const rowText = rows == null ? "" : ` · ${fmt(rows)} ${rows === 1 ? "row" : "rows"}`;
  switch (ev.tool) {
    case "return_answer":
      return <>Submitted its answer</>;
    case "execute_python":
      return <>Ran <b>Python</b> on stored results</>;
    case "list_db":
      return <>Listed tables in {sys}{rows != null ? ` · ${fmt(rows)}` : ""}</>;
    default:
      return <>Queried {sys}{rowText}</>;
  }
}

function ToolStep({ ev }: { ev: RunEvent }) {
  const chars = (ev.context_chars as number) ?? 0;
  const width = Math.max(3, Math.min(100, chars / 100));
  return (
    <details className={"tool" + (ev.ok ? "" : " err")} open={ev.tool !== "return_answer"}>
      <summary>
        <span>{toolTitle(ev)}</span>
        {ev.tool !== "return_answer" && <span title="Characters added to the agent's context">+{fmt(chars)} chars</span>}
      </summary>
      {ev.input != null && <pre>{String(ev.input)}</pre>}
      {!ev.ok && ev.error != null && <div className="errtext">{String(ev.error)}</div>}
      {ev.tool !== "return_answer" && <div className="bar" style={{ width: `${width}%` }} />}
    </details>
  );
}

const STOP_TEXT: Record<string, string> = {
  answered: "submitted",
  no_answer: "stopped without submitting",
  max_turns: "hit the 20-turn limit",
  token_limit: "hit the token limit",
  timeout: "ran out of time",
  error: "stopped on an error",
};

function Column({ arm, state, run, now, tourId }: { arm: ArmKey; state: ArmState; run: RunState | null; now: number; tourId?: string }) {
  const info = ARM_INFO[arm];
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [state.steps.length, state.result]);
  const secs = state.result ? state.result.elapsed_s : run?.started ? Math.max(0, (now - run.startedAt) / 1000) : 0;
  const working = run && run.started && !state.result && !run.error;
  return (
    <div className="col" style={{ ["--c" as string]: info.color, ["--tint" as string]: info.tint }} id={tourId}>
      <div className="colhead">
        <div className="name">{info.name}</div>
        <div className="desc">{info.desc}</div>
        <div className="counters" id={arm === "direct" ? "t-tokens" : undefined}>
          <div>Tokens<b>{fmt(state.tokens)}</b></div>
          <div>Turns<b>{state.turns}</b></div>
          <div>Queries<b>{state.queries}</b></div>
          <div>Time<b>{secs.toFixed(1)} s</b></div>
        </div>
      </div>
      <div className="steps" ref={box} aria-live="polite">
        {!run && <div className="empty">Ask a question above</div>}
        {run && <div className="bubble-u">{run.question.text}</div>}
        {run && run.queued != null && !run.started && <div className="think">Waiting for a free slot (position {run.queued})…</div>}
        {state.steps.map((s, i) =>
          s.kind === "say" ? (
            <div className="say" key={i}>{s.text.length > 500 ? s.text.slice(0, 500) + "…" : s.text}</div>
          ) : (
            <ToolStep ev={s.ev} key={i} />
          ),
        )}
        {working && <div className="think">Thinking…</div>}
        {state.result && (
          <div className="answer">
            <div className="who">{info.name} agent</div>
            {state.result.answer ? (
              <span>{state.result.answer.length > 700 ? state.result.answer.slice(0, 700) + "…" : state.result.answer}</span>
            ) : (
              <span className="quiet">No answer.</span>
            )}
            <div className="meta">
              {state.result.answer && !state.result.submitted
                ? `Taken from its final message; it ${STOP_TEXT[state.result.stop] ?? state.result.stop}.`
                : `It ${STOP_TEXT[state.result.stop] ?? state.result.stop}.`}
              {state.result.error && state.result.stop !== "answered" ? ` ${state.result.error}` : ""}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function ratioText(a: number, b: number) {
  if (!a || !b) return "";
  return `${(a / b).toFixed(1)}x`;
}

function VerdictCard({ run }: { run: RunState }) {
  const v = run.verdict!;
  const d = v.arms?.direct ?? run.arms.direct.result!;
  const t = v.arms?.tapstate ?? run.arms.tapstate.result!;
  const title =
    v.winner === "tapstate" ? "Tapstate wins" : v.winner === "direct" ? "Direct sources win" : v.winner === "tie" ? "Tie" : "No winner";
  const yes = (a: ArmResult) =>
    a.correct ? <span className="ok">Yes</span> : <span className="no">{a.answer ? "No" : "No answer"}</span>;
  const win = (k: ArmKey) => (v.winner === k ? "win" : "");
  const rows: [string, React.ReactNode, React.ReactNode, string][] = [
    ["Correct", yes(d), yes(t), ""],
    ["Tokens", fmt(d.tokens.total), fmt(t.tokens.total), v.token_ratio ? `${v.token_ratio}x` : ""],
    ["Time", `${d.elapsed_s.toFixed(1)} s`, `${t.elapsed_s.toFixed(1)} s`, v.latency_ratio ? `${v.latency_ratio}x` : ""],
    ["Turns", d.turns, t.turns, ratioText(d.turns, t.turns)],
    ["Tool calls", d.tool_calls, t.tool_calls, ratioText(d.tool_calls, t.tool_calls)],
  ];
  return (
    <section className="verdict" id="verdict">
      <h2>
        {title}
        {run.mode === "replay" && <span className="tag">Recorded {run.recordedAt?.slice(0, 10)}</span>}
        {!run.comparable && <span className="tag">Development backend: tokens not comparable with Bedrock</span>}
      </h2>
      <div className="why">{v.why}</div>
      <div className="tablewrap">
        <table>
          <thead>
            <tr><th></th><th>Direct sources</th><th>Tapstate</th><th className="num">Ratio (direct ÷ Tapstate)</th></tr>
          </thead>
          <tbody>
            {rows.map(([k, a, b, r]) => (
              <tr key={k}>
                <td>{k}</td>
                <td className={k === "Tokens" ? win("direct") : ""}>{a}</td>
                <td className={k === "Tokens" ? win("tapstate") : ""}>{b}</td>
                <td className="num">{r}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="ctx">Expected answer: {v.expected}. {v.rule}</div>
      {v.context && <div className="ctx">Model: {run.modelLabel}. {v.context}</div>}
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

const backendText = (b?: string) =>
  !b ? "" : b === "bedrock" ? " on AWS Bedrock" : b === "claude-code" ? " through Claude Code, for development" : ` on the ${b} backend`;

/* ---------- the page ---------- */

const REASON: Record<string, string> = {
  live_off: "Live runs are switched off right now.",
  budget: "Today's budget for live runs is used up; it resets at 00:00 UTC.",
  visitor_limit: "You've used today's live runs; they reset at 00:00 UTC.",
};

const TOUR: TourStep[] = [
  { target: "t-picker", title: "Ask a question", text: "Type as you would to any chat assistant, or tap a suggestion. Live runs use prepared questions so every answer can be checked; typed text is matched to the closest one." },
  { target: "t-direct", title: "Two agents, same model", text: "Both columns run the same model, prompt and tools. The left one reads the six source systems; the right one reads Tapstate's single, pre-joined copy." },
  { target: "t-tokens", title: "Why tokens climb", text: "Every row an agent reads lands in its context and is re-read on every later turn. Pulling whole tables from several systems is what makes the left counter climb." },
  { target: "t-fresh", title: "Live data", text: "The sources change all day. This shows how far Tapstate is behind them, so you can see its answers are current." },
  { target: "t-send", title: "Then the verdict", text: "Send it. When both finish, a correct answer beats a wrong one; if both are right, the one using 1.2x fewer tokens or better wins, otherwise it's a tie." },
];

export default function Demo({ status, refreshStatus, tourKey }: { status: Status | null; refreshStatus: () => void; tourKey: number }) {
  const [questions, setQuestions] = useState<Question[]>([]);
  const [models, setModels] = useState<Model[]>([]);
  const [model, setModel] = useState("");
  const [replays, setReplays] = useState<ReplaySummary[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [ask, setAsk] = useState("");
  const [mode, setMode] = useState<"live" | "replay">("live");
  const [modeTouched, setModeTouched] = useState(false);
  const [run, setRun] = useState<RunState | null>(null);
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
        if (first) {
          setSel(first.id);
          setAsk(first.text);
        }
      })
      .catch(() => setLoadError("The demo server isn't reachable right now. Please try again in a minute."));
    return () => stop.current?.();
  }, []);

  // Live when it's available, otherwise the recordings; the visitor's own choice wins once made.
  useEffect(() => {
    if (status && !modeTouched) setMode(status.live ? "live" : "replay");
  }, [status, modeTouched]);

  const running = !!run && !run.verdict && !run.error;
  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(id);
  }, [running]);

  const q = questions.find((x) => x.id === sel) ?? null;
  const qReplays = useMemo(() => replays.filter((r) => r.question_id === sel), [replays, sel]);
  const replayFor = qReplays.find((r) => r.model === model) ?? qReplays[0];
  const typedMatch = useMemo(() => {
    const t = ask.trim();
    if (!t || questions.some((x) => x.text === t)) return undefined;
    return closest(t, questions);
  }, [ask, questions]);
  const modelLabel = models.find((m) => m.id === model)?.label ?? model;
  const liveOk = !!status?.live;

  const pick = (id: string) => {
    const x = questions.find((y) => y.id === id);
    if (!x) return;
    setSel(id);
    setAsk(x.text);
    setNotice(null);
  };

  const begin = async (as: "live" | "replay") => {
    if (!q) return;
    setNotice(null);
    stop.current?.();
    try {
      const res = await api.start({
        question_id: q.id,
        model,
        mode: as,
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
        arms: { direct: emptyArm(), tapstate: emptyArm() },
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

  const send = () => {
    if (typedMatch === null) {
      setNotice({ text: "Live runs use prepared questions so answers can be checked. Pick one of the suggestions below." });
      return;
    }
    if (typedMatch) pick(typedMatch.id);
    begin(mode);
  };

  const canSend =
    !!q && !running && (mode === "replay" ? !!replayFor : liveOk && (!bot.needed || !!bot.token)) && typedMatch !== null;

  const grouped = ["one_system", "one_customer", "many_customers"];
  const chips = [...questions].sort((a, b) => grouped.indexOf(a.group) - grouped.indexOf(b.group));

  return (
    <main>
      <section className="chat" id="t-picker">
        <div className="hello">Ask the bank's agents a question</div>
        <div className="hellosub">
          Both agents get your question at the same moment. One reads the six source systems, one reads Tapstate.
        </div>
        {loadError && <div className="notice">{loadError}</div>}
        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            if (canSend) send();
          }}
        >
          <textarea
            rows={2}
            value={ask}
            aria-label="Your question"
            placeholder="Ask about the bank's customers, accounts, cards, loans…"
            onChange={(e) => setAsk(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                if (canSend) send();
              }
            }}
          />
          <div className="cbar">
            <select
              className="modelpick"
              aria-label="Model"
              title="Both agents use the model you pick"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              disabled={running}
            >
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
            <span className="mode" role="radiogroup" aria-label="Run mode">
              <label className={liveOk ? "" : "dis"} title={liveOk ? "Run both agents now" : REASON[status?.reason ?? ""] ?? ""}>
                <input
                  type="radio"
                  name="mode"
                  checked={mode === "live"}
                  disabled={!liveOk}
                  onChange={() => {
                    setMode("live");
                    setModeTouched(true);
                  }}
                />
                Live
              </label>
              <label title="Play a recorded run of this question">
                <input
                  type="radio"
                  name="mode"
                  checked={mode === "replay"}
                  onChange={() => {
                    setMode("replay");
                    setModeTouched(true);
                  }}
                />
                Instant replay
              </label>
            </span>
            <span className="budget">
              {status && (
                <>
                  ${status.budget.left_usd.toFixed(2)} of ${status.budget.daily_usd.toFixed(0)} left today ·{" "}
                  {status.visitor.runs_left} of {status.visitor.per_day} live runs left
                </>
              )}
            </span>
            <button className="send" id="t-send" type="submit" disabled={!canSend} title="Send to both agents" aria-label="Send">
              ↑
            </button>
          </div>
          {bot.needed && mode === "live" && <div className="ts" ref={bot.ref} />}
        </form>
        {typedMatch && (
          <div className="match">
            Live runs use prepared questions so answers can be checked. Closest match: <b>{typedMatch.text}</b>{" "}
            <button type="button" onClick={() => pick(typedMatch.id)}>Use this</button>
          </div>
        )}
        {typedMatch === null && (
          <div className="match">Live runs use prepared questions so answers can be checked. Pick one of the suggestions below.</div>
        )}
        {mode === "live" && status && !liveOk && (
          <div className="notice">{REASON[status.reason ?? ""] ?? "Live runs are not available."} Recorded runs are still available.</div>
        )}
        {mode === "replay" && q && !replayFor && <div className="notice">There's no recording of this question yet.</div>}
        {mode === "replay" && replayFor && (
          <div className="match">
            Replays a run recorded on {replayFor.recorded_at.slice(0, 10)} with <b>{replayFor.model_label}</b>, step by step as it
            happened.
          </div>
        )}
        {notice && (
          <div className="notice">
            {notice.text}{" "}
            {notice.replay && (
              <button type="button" className="chip" onClick={() => begin("replay")}>Watch the recording instead</button>
            )}
          </div>
        )}
        <div className="chips">
          {chips.map((x) => (
            <button type="button" key={x.id} className={"chip" + (x.id === sel ? " sel" : "")} onClick={() => pick(x.id)} disabled={running}>
              <span className="k">{GROUP_LABELS[x.group]?.short ?? x.group}</span>
              {x.text.length > 110 ? x.text.slice(0, 108) + "…" : x.text}
            </button>
          ))}
        </div>
        {q && (
          <div className="whyline">
            <b>Why this one?</b> {q.why} Systems: {q.systems.map(sysLabel).join(", ")}.
          </div>
        )}
      </section>

      <section className="cols">
        <Column arm="direct" state={run?.arms.direct ?? emptyArm()} run={run} now={now} tourId="t-direct" />
        <Column arm="tapstate" state={run?.arms.tapstate ?? emptyArm()} run={run} now={now} />
      </section>
      <p className="samemodel">
        Same model ({run?.modelLabel ?? modelLabel}
        {backendText(run?.backend ?? status?.backend)}), same prompt and
        tools. Only the data differs.
      </p>

      {run?.error && <div className="notice">The run stopped: {run.error}</div>}
      {run?.verdict && <VerdictCard run={run} />}
      <Tour steps={TOUR} restart={tourKey} />
    </main>
  );
}
