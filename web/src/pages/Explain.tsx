import { useEffect, useState } from "react";
import { api, Catalog, fmt, RunEvent, sysLabel } from "../api";
import { Rich, T, translate, useT } from "../i18n";
import { Json } from "./Data";

// The explanations under a verdict: why the gap (from the run's own events), the same customer both
// ways (the data page's key formats and Tapstate document), and how Tapstate does it.

export type ExStep = { kind: "turn"; turn: number; tokens: number; text: string } | { kind: "tool"; ev: RunEvent };
export type ExArm = { key: string; name: string; color: string; tint: string; steps: ExStep[]; tokens: number; turns: number };

export type Hot = { turn: number; tokens: number; cause: string };

export type Stats = {
  systems: string[];
  queries: number;
  chars: number;
  python: number;
  turns: number;
  tokens: number;
  avgTurn: number;
  hot: Hot | null;
};

const BIG_READ = 5000;

/** What an agent did, from its steps: the systems it read, what it pulled into context, and its costliest turn. */
export function stats(a: ExArm, t: T = (en, v) => translate("en", en, v)): Stats {
  const systems: string[] = [];
  let queries = 0, chars = 0, python = 0;
  let best: { turn: number; tokens: number; idx: number } | null = null;
  let join: { turn: number; tokens: number; idx: number; n: number } | null = null;
  let cur: { turn: number; tokens: number; idx: number } | null = null;
  const turnTokens: number[] = [];
  a.steps.forEach((s, i) => {
    if (s.kind === "turn") {
      turnTokens.push(s.tokens);
      cur = { turn: s.turn, tokens: s.tokens, idx: i };
      if (!best || s.tokens > best.tokens) best = cur;
      return;
    }
    // A Python step after reading two or more systems is the agent joining them in its own context;
    // of those, the turn with the most tokens is the step to point at.
    const c = cur as { turn: number; tokens: number; idx: number } | null;
    if (s.ev.tool === "execute_python" && systems.length >= 2 && c && (!join || c.tokens > join.tokens))
      join = { ...c, n: systems.length };
    const ev = s.ev;
    if (ev.tool === "return_answer") return;
    chars += (ev.context_chars as number) ?? 0;
    if (ev.tool === "execute_python") python += 1;
    else {
      queries += 1;
      const sys = ev.system as string | undefined;
      if (sys && ev.ok && !systems.includes(sys)) systems.push(sys);
    }
  });
  let hot: Hot | null = null;
  const j = join as { turn: number; tokens: number; idx: number; n: number } | null;
  const b = best as { turn: number; tokens: number; idx: number } | null;
  if (j) hot = { turn: j.turn, tokens: j.tokens, cause: t("matching customers across {n} systems by hand", { n: j.n }) };
  else if (b && a.turns > 1) {
    // The tools this turn called (they follow it) and the systems read up to then explain its cost.
    const own: RunEvent[] = [];
    for (let j = b.idx + 1; j < a.steps.length && a.steps[j].kind === "tool"; j++) own.push((a.steps[j] as { ev: RunEvent }).ev);
    const before = new Set<string>();
    let bigRead = 0;
    a.steps.slice(0, b.idx).forEach((s) => {
      if (s.kind !== "tool") return;
      const sys = s.ev.system as string | undefined;
      if (s.ev.tool === "query_db" && sys && s.ev.ok) before.add(sys);
      bigRead = Math.max(bigRead, (s.ev.context_chars as number) ?? 0);
    });
    let cause: string;
    if (bigRead >= BIG_READ) cause = t("re-reading a large result ({n} characters) on every turn", { n: fmt(bigRead) });
    else if (before.size >= 2) cause = t("holding rows from {n} systems in its context", { n: before.size });
    else cause = t("re-reading everything read so far");
    hot = { turn: b.turn, tokens: b.tokens, cause };
  }
  const avgTurn = turnTokens.length ? Math.round(turnTokens.reduce((x, y) => x + y, 0) / turnTokens.length) : 0;
  return { systems, queries, chars, python, turns: a.turns, tokens: a.tokens, avgTurn, hot };
}

// English plurals: the "one" and "many" forms are separate strings so each language words them its own way.
const plural = (t: T, n: number, one: string, many: string) => t(n === 1 ? one : many, { n: fmt(n) });

function sentence(s: Stats, t: T): string {
  if (!s.queries && !s.python) return t("It did not query any system.");
  const where = s.systems.length
    ? t("{n} ({list})", { n: plural(t, s.systems.length, "{n} system", "{n} systems"), list: s.systems.map((x) => t(sysLabel(x))).join(t(", ")) })
    : t("no system");
  const vars = { q: plural(t, s.queries, "{n} query", "{n} queries"), where, c: plural(t, s.chars, "{n} character", "{n} characters") };
  if (!s.python) return t("It ran {q} on {where} and pulled {c} into its context.", vars);
  return t(s.python === 1
    ? "It ran {q} on {where} and pulled {c} into its context, then ran Python once to combine what it read."
    : "It ran {q} on {where} and pulled {c} into its context, then ran Python {p} times to combine what it read.", { ...vars, p: s.python });
}

export function WhyGap({ arms, onShow }: { arms: ExArm[]; onShow: (arm: string) => void }) {
  const t = useT();
  const all = arms.map((a) => ({ a, s: stats(a, t) }));
  const heavy = all.reduce((x, y) => (y.s.tokens > x.s.tokens ? y : x), all[0]);
  const max = Math.max(1, ...all.map(({ s }) => Math.max(s.hot?.tokens ?? 0, s.avgTurn)));
  const oneSystem = all.every(({ s }) => s.systems.length <= 1);
  return (
    <section className="gapcard" id="why-gap" style={{ ["--c" as string]: heavy.a.color }}>
      <h2>{t("Why the gap?")}</h2>
      <div className={"gapgrid" + (all.length === 3 ? " three" : "")}>
        {all.map(({ a, s }) => (
          <div className="gapside" key={a.key} style={{ background: a.tint }}>
            <h3><span className="capdot" style={{ background: a.color }} />{t(a.name)}</h3>
            <div className="gapfacts">
              <div>{t("Systems read")}<b>{s.systems.length}</b></div>
              <div>{t("Queries")}<b>{s.queries}</b></div>
              <div>{t("Into context")}<b>{short(s.chars)}</b></div>
              <div>{t("Python runs")}<b>{s.python}</b></div>
            </div>
            <p>{sentence(s, t)}</p>
          </div>
        ))}
      </div>
      <div className="gapbars" aria-label={t("Tokens per turn")}>
        {all.flatMap(({ a, s }) => {
          const rows = [];
          if (s.hot) rows.push(
            <div className="gbar" key={a.key + "h"}>
              <span>{t("{a}, turn {n}", { a: t(a.name), n: s.hot.turn })}</span>
              <div className="gtrack"><div className="gfill" style={{ width: `${(100 * s.hot.tokens) / max}%`, background: a.color }} /></div>
              <span>{t("{n} tokens", { n: fmt(s.hot.tokens) })}</span>
            </div>);
          rows.push(
            <div className="gbar" key={a.key + "a"}>
              <span>{t(s.hot ? "{a}, average turn" : "{a}, per turn", { a: t(a.name) })}</span>
              <div className="gtrack"><div className="gfill soft" style={{ width: `${(100 * s.avgTurn) / max}%`, background: a.color }} /></div>
              <span>{t("{n} avg", { n: fmt(s.avgTurn) })}</span>
            </div>);
          return rows;
        })}
      </div>
      {heavy.s.hot && !oneSystem && (
        <div className="gapcause">
          <Rich s={t("<b>The costliest step:</b> turn {n} of the {a} agent, {tok} tokens, {cause}.", { n: heavy.s.hot.turn, a: t(heavy.a.name), tok: fmt(heavy.s.hot.tokens), cause: heavy.s.hot.cause })} />{" "}
          <button type="button" className="linkbtn" onClick={() => onShow(heavy.a.key)}>{t("Show it below ↓")}</button>
        </div>
      )}
      <div className="gapnote">
        {oneSystem
          ? t("This question needs only one system, so every agent does about the same work. Expect a tie here.")
          : t("Every row an agent reads stays in its context and is read again on each later turn, so a big read early on costs tokens on every turn after it.")}
      </div>
    </section>
  );
}

const short = (n: number) => (n >= 10000 ? `${Math.round(n / 1000)}k` : fmt(n));

export function SameCustomer() {
  const t = useT();
  const [cat, setCat] = useState<Catalog | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.data().then(setCat, (e) => setErr((e as Error).message));
  }, []);
  if (err) return <div className="notice">{t("The example could not be loaded: {e}", { e: err })}</div>;
  if (!cat) return <div className="quiet">{t("Loading the example customer…")}</div>;
  const who = cat.featured?.name ?? cat.featured?.customer_id;
  const keys = cat.keys.filter((k) => !k.state);
  if (!keys.length && !cat.state?.document) return <div className="quiet">{t("This bank has no example customer to show.")}</div>;
  return (
    <>
      <p className="sub">
        {who ? t("An example customer, {who}.", { who }) : t("An example customer.")}{" "}
        <Rich s={t("On the left are the pieces the direct agent has to find and match, each system with its own key. On the right is the one document the Tapstate agent reads. <a0>More on the data page</a0>.")} links={["/data"]} />
      </p>
      <div className="samegrid">
        <div className="frags">
          {keys.map((k) => (
            <div className="frag" key={k.system}>
              <b>{t(k.system)}<small>{k.where}</small></b>
              <span className="mono">{k.example}{k.note ? <small className="quiet"> ({t(k.note)})</small> : null}</span>
            </div>
          ))}
        </div>
        {cat.state?.document ? (
          <pre className="ddoc samedoc"><Json v={cat.state.document} /></pre>
        ) : (
          <div className="quiet">{cat.state?.error ? t("The Tapstate document could not be read: {e}.", { e: cat.state.error }) : t("The Tapstate document could not be read.")}</div>
        )}
      </div>
    </>
  );
}

export function HowTapstate() {
  const t = useT();
  return (
    <>
      <svg className="howsvg" viewBox="0 0 900 190" role="img"
        aria-label={t("Six source systems feed their changes into Tapstate, which resolves the keys and keeps one document per customer that the agent queries")}>
        {["Core banking", "Cards", "Lending", "Payments", "CRM", "Insurance"].map((s, i) => (
          <g key={s}>
            <rect className="hbd" x="10" y={10 + i * 30} width="150" height="24" rx="6" />
            <text x="22" y={27 + i * 30}>{t(s)}</text>
          </g>
        ))}
        <path className="harrow" d="M160 22 C 220 22, 220 97, 260 97 M160 52 C 220 52, 220 97, 260 97 M160 82 L260 97 M160 112 L260 97 M160 142 C 220 142, 220 97, 260 97 M160 172 C 220 172, 220 97, 260 97" />
        <rect className="hbn" x="260" y="62" width="170" height="70" rx="10" />
        <text x="276" y="90">{t("Capture changes")}</text><text className="hsub" x="276" y="110">{t("each write, as it happens")}</text>
        <path className="harrow" d="M430 97 L480 97" />
        <rect className="hbn" x="480" y="62" width="170" height="70" rx="10" />
        <text x="496" y="90">{t("Resolve keys")}</text><text className="hsub" x="496" y="110">{t("six spellings, one customer")}</text>
        <path className="harrow" d="M650 97 L700 97" />
        <rect className="hbs" x="700" y="62" width="190" height="70" rx="10" />
        <text x="716" y="90">{t("Keep it query-ready")}</text><text className="hsub" x="716" y="110">{t("one document per customer")}</text>
        <circle className="hpulse" r="5" cx="160" cy="97">
          <animate attributeName="cx" values="160;260;430;480;650;700;890" keyTimes="0;.2;.4;.5;.7;.8;1" dur="3.2s" repeatCount="indefinite" />
        </circle>
      </svg>
      <div className="howsteps">
        <div><b>{t("Capture changes")}</b>{t("Every insert and update in the six systems is read from their change logs, so nothing waits for a nightly copy.")}</div>
        <div><b>{t("Resolve keys")}</b>{t("CUST_…, CUST-…, a lower-case suffix and an account number are recognised as the same customer once, not by every agent on every question.")}</div>
        <div><b>{t("Keep it query-ready")}</b>{t("Each customer is one document with their accounts, cards, loans, mandates and policies, so a question is one query.")}</div>
      </div>
      <div className="howwhen">
        <div><b>{t("Where it helps")}</b>{t("Questions that need several systems or many customers at once, and questions about what changed today.")}</div>
        <div><b>{t("Where it doesn't")}</b>{t("Questions answered from one system: both agents do the same work, so expect a tie. Both agents use the same model, so a question the model gets wrong stays wrong.")}</div>
      </div>
    </>
  );
}
