import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, fmt, Question } from "../api";
import { Rich, useT } from "../i18n";

const SHOWCASE = "bank-q13";

/** Bars that grow to the recorded median tokens of one many-customer question when scrolled into view. */
function Race({ q }: { q: Question | null }) {
  const t = useT();
  const ref = useRef<HTMLDivElement>(null);
  const [p, setP] = useState(0);
  const D = q?.recorded.direct_median_tokens ?? 0;
  const S = q?.recorded.tapstate_median_tokens ?? 0;
  useEffect(() => {
    if (!q || !ref.current) return;
    let raf = 0;
    const io = new IntersectionObserver((e) => {
      if (!e[0].isIntersecting) return;
      io.disconnect();
      const t0 = performance.now();
      const step = (t: number) => {
        const v = Math.min(1, (t - t0) / 4000);
        setP(v);
        if (v < 1) raf = requestAnimationFrame(step);
      };
      raf = requestAnimationFrame(step);
    });
    io.observe(ref.current);
    return () => {
      io.disconnect();
      cancelAnimationFrame(raf);
    };
  }, [q]);
  if (!q || !D || !S) return null;
  const d = D * p;
  const s = Math.min(S, D * p);
  return (
    <section className="panel sec" ref={ref}>
      <h2>{t("One question, recorded: \"{q}\"", { q: t(q.text) })}</h2>
      <p className="sub">
        {t("Median tokens of {n} recorded runs with Claude Opus 5.5, both agents reading the same bank. Bars grow as each agent's context fills.", { n: q.recorded.runs ?? 0 })}
      </p>
      <div className="lane">
        <span className="lbl" style={{ color: "var(--direct)" }}>{t("Direct sources")}</span>
        <div className="track"><div className="fill" style={{ width: `${(d / D) * 100}%`, background: "var(--direct)" }} /></div>
        <span className="v">{fmt(d)}</span>
      </div>
      <div className="lane">
        <span className="lbl" style={{ color: "var(--state)" }}>{t("Tapstate")}</span>
        <div className="track"><div className="fill" style={{ width: `${(s / D) * 100}%`, background: "var(--state)" }} /></div>
        <span className="v">{fmt(s)}</span>
      </div>
      <div className="ratio">{p >= 1 && <Rich s={t("<b>{r}x</b> fewer tokens for Tapstate on this question.", { r: (D / S).toFixed(1) })} />}</div>
    </section>
  );
}

function Diagram() {
  const t = useT();
  return (
    <svg viewBox="0 0 960 250" role="img" aria-label={t("Six source systems feed both agents: one reads them directly, the other reads Tapstate's consolidated copy")} style={{ width: "100%", height: "auto" }}>
      <defs>
        <marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 0L10 5L0 10z" fill="var(--quiet)" />
        </marker>
      </defs>
      <rect x="340" y="10" width="280" height="230" rx="10" fill="none" stroke="var(--line)" strokeWidth="1.25" />
      <text x="480" y="34" textAnchor="middle" fontSize="13" fontWeight="600" fill="var(--quiet)">{t("Six source systems")}</text>
      {[["Core banking", 360, 50], ["Cards", 485, 50], ["Lending", 360, 110], ["Payments", 485, 110], ["CRM", 360, 170], ["Insurance", 485, 170]].map(
        ([name, x, y]) => (
          <g key={name as string}>
            <rect x={x as number} y={y as number} width="115" height="44" rx="8" fill="var(--panel)" stroke="var(--line)" />
            <text x={(x as number) + 57} y={(y as number) + 27} textAnchor="middle" fontSize="13" fill="var(--ink)">{t(name as string)}</text>
          </g>
        ),
      )}
      <rect x="20" y="95" width="250" height="64" rx="10" fill="var(--panel)" stroke="var(--direct)" strokeWidth="2" />
      <text x="145" y="122" textAnchor="middle" fontSize="15" fontWeight="700" fill="var(--direct)">{t("Direct sources agent")}</text>
      <text x="145" y="142" textAnchor="middle" fontSize="12.5" fill="var(--quiet)">{t("queries all six, matches keys itself")}</text>
      <path d="M272 127H336" stroke="var(--direct)" strokeWidth="1.5" markerEnd="url(#a)" />
      <rect x="690" y="40" width="250" height="64" rx="10" fill="var(--panel)" stroke="var(--state)" strokeWidth="2" />
      <text x="815" y="67" textAnchor="middle" fontSize="15" fontWeight="700" fill="var(--state)">{t("Tapstate copy")}</text>
      <text x="815" y="87" textAnchor="middle" fontSize="12.5" fill="var(--quiet)">{t("one record per customer, kept current")}</text>
      <path d="M622 72H686" stroke="var(--quiet)" strokeWidth="1.5" markerEnd="url(#a)" />
      <text x="654" y="64" textAnchor="middle" fontSize="11.5" fill="var(--quiet)">CDC</text>
      <rect x="690" y="150" width="250" height="64" rx="10" fill="var(--panel)" stroke="var(--state)" strokeWidth="2" />
      <text x="815" y="177" textAnchor="middle" fontSize="15" fontWeight="700" fill="var(--state)">{t("Tapstate agent")}</text>
      <text x="815" y="197" textAnchor="middle" fontSize="12.5" fill="var(--quiet)">{t("queries one collection")}</text>
      <path d="M815 148V108" stroke="var(--state)" strokeWidth="1.5" markerEnd="url(#a)" />
    </svg>
  );
}

export default function Home() {
  const t = useT();
  const [q, setQ] = useState<Question | null>(null);
  useEffect(() => {
    api.questions().then((r) => setQ(r.questions.find((x) => x.id === SHOWCASE) ?? null)).catch(() => {});
  }, []);
  return (
    <main className="narrow">
      <section className="hero">
        <h1>{t("AI agents rebuild your business state on every question. What does that cost?")}</h1>
        <p className="lead">
          {t("A bank's customer is spread across six systems: core banking, cards, lending, payments, CRM and insurance. To answer one question, an agent has to find the right tables, match each system's customer keys, and pull rows into its context. OSBench runs the same question through two agents, one reading those systems directly and one reading a single consolidated copy, and shows you the difference live.")}
        </p>
        <Link className="cta" to="/demo#tour">{t("Try it")}</Link>
        <Link className="cta2" to="/methods">{t("How we measure →")}</Link>
      </section>

      <Race q={q} />

      <section className="sec">
        <h2>{t("What's being compared")}</h2>
        <Diagram />
        <p className="quiet" style={{ fontSize: 13.5, margin: "6px 0 0" }}>
          {t("Same model, same prompt, same tools. The only difference is the data each agent can reach. Both read the same snapshot of the bank, so their answers can be compared directly.")}
        </p>
        <Link className="datacard" to="/data">
          <b>{t("See the data")}</b>
          <span>{t("The tables, key formats and sample rows of all six systems, and the Tapstate document.")}</span>
          <span className="go">{t("Browse the bank's data →")}</span>
        </Link>
      </section>

      <section className="sec">
        <h2>{t("What to expect (medians of 1,080 recorded runs)")}</h2>
        <div className="cards3">
          <div className="card"><div className="k">{t("One system")}</div><div className="big">{t("about 1x")}</div>
            <p>{t("Nothing to join, so both agents do the same work. Consolidation doesn't help here.")}</p></div>
          <div className="card"><div className="k">{t("One customer, several systems")}</div><div className="big">1.5–2.3x</div>
            <p>{t("The direct agent maps keys across systems, but only for one customer, so the gap is modest.")}</p></div>
          <div className="card"><div className="k">{t("Many customers")}</div><div className="big">1.8–6.4x</div>
            <p>{t("The direct agent pulls whole tables from several systems and joins them in its context.")}</p></div>
        </div>
      </section>

      <section className="sec">
        <h2>{t("How the demo works")}</h2>
        <div className="howto">
          <div>{t("Ask a question, or tap a suggestion. Each one says which systems it needs and why it is easy or hard.")}</div>
          <div>{t("Watch both agents work: every query, how many rows came back, and a running token count.")}</div>
          <div>{t("Read the verdict: correct or not, tokens, time, the ratio, and who wins by rules stated on the page.")}</div>
        </div>
      </section>

      <p className="foot">
        {t("Open source under Apache 2.0")} · <a href="https://github.com/tapstate/osbench">github.com/tapstate/osbench</a> ·{" "}
        {t("Built by the Tapstate team. Results are published whether or not they favour consolidation.")}
      </p>
    </main>
  );
}
