import { useEffect, useMemo, useState } from "react";
import { api, Catalog, CatalogSystem, CatalogTable, fmt } from "../api";
import { useT } from "../i18n";

// The data page: how each source system writes the customer key, then each system's tables with
// their columns, row counts and a few sample rows, and the consolidated Tapstate document.

const STATE_TAB = "__state";

function readTab(): string | null {
  try {
    return localStorage.getItem("osb-data-tab");
  } catch {
    return null;
  }
}

function saveTab(id: string) {
  try {
    localStorage.setItem("osb-data-tab", id);
  } catch {
    /* private window: the page works without it */
  }
}

const show = (v: unknown) =>
  v === null || v === undefined ? "null" : typeof v === "number" ? (Number.isInteger(v) ? String(v) : v.toFixed(2)) : typeof v === "object" ? JSON.stringify(v) : String(v);

function TableView({ sys, t }: { sys: CatalogSystem; t: CatalogTable }) {
  const tr = useT();
  if (t.error) return <div className="notice">{tr("This table could not be read: {e}", { e: t.error })}</div>;
  const keys = new Set(sys.keys);
  return (
    <>
      <p className="dmini">
        {t.name} · {tr("{n} rows", { n: fmt(t.rows) })}
        {t.featured_total != null && <> · {tr("{n} for the featured customer", { n: fmt(t.featured_total) })}</>}
      </p>
      <div className="dcols">
        {t.columns.map((c) => (
          <span key={c.name} className={"dcol" + (keys.has(c.name) ? " k" : "")}>
            {c.name}
            <i>{c.type}</i>
          </span>
        ))}
      </div>
      <div className="dscroll">
        <table className="drows">
          <thead>
            <tr>{t.columns.map((c) => <th key={c.name}>{c.name}</th>)}</tr>
          </thead>
          <tbody>
            {t.sample.map((r, i) => (
              <tr key={i} className={t.featured_rows != null && i < t.featured_rows ? "her" : ""}>
                {t.columns.map((c) => (
                  <td key={c.name} className={(r[c.name] == null ? "null " : "") + (keys.has(c.name) ? "k" : "")}>
                    {show(r[c.name])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {t.featured_total === 0 && (
        <p className="sub" style={{ marginTop: 10 }}>{tr("The featured customer has no rows here, so these rows belong to other customers.")}</p>
      )}
    </>
  );
}

function SystemView({ sys }: { sys: CatalogSystem }) {
  const tr = useT();
  const [sel, setSel] = useState(sys.tables[0]?.name);
  useEffect(() => setSel(sys.tables[0]?.name), [sys.id]);
  const t = sys.tables.find((x) => x.name === sel) ?? sys.tables[0];
  return (
    <>
      <div className="dsyshead">
        <h2>{tr(sys.label)}</h2>
        <span className="eng">{sys.engine}</span>
        {sys.about && <span className="quiet">{tr(sys.about)}</span>}
      </div>
      {sys.error && <div className="notice">{tr("This system could not be read: {e}", { e: sys.error })}</div>}
      {!sys.error && (
        <div className="dsysgrid">
          <div className="dtlist" role="tablist" aria-label={tr("{s} tables", { s: tr(sys.label) })}>
            {sys.tables.map((x) => (
              <button key={x.name} type="button" role="tab" className="dtbl" aria-selected={x.name === t?.name} onClick={() => setSel(x.name)}>
                {x.name} <small>{x.error ? tr("error") : fmt(x.rows)}</small>
              </button>
            ))}
          </div>
          <div style={{ minWidth: 0 }}>{t && <TableView sys={sys} t={t} />}</div>
        </div>
      )}
      <div className="dlegend">
        <span><span className="sw key" />{tr("key column")}</span>
        <span><span className="sw her" />{tr("one of the featured customer's rows")}</span>
      </div>
    </>
  );
}

export function Json({ v, ind = 0 }: { v: unknown; ind?: number }): JSX.Element {
  const pad = "  ".repeat(ind + 1), end = "  ".repeat(ind);
  if (v === null || v === undefined) return <span className="c">null</span>;
  if (Array.isArray(v)) {
    if (!v.length) return <>[]</>;
    return (
      <>
        {"[\n"}
        {v.map((x, i) => (
          <span key={i}>
            {pad}
            {typeof x === "string" && x.startsWith("… ") ? <span className="c">{x}</span> : <Json v={x} ind={ind + 1} />}
            {i < v.length - 1 ? ",\n" : "\n"}
          </span>
        ))}
        {end + "]"}
      </>
    );
  }
  if (typeof v === "object") {
    const e = Object.entries(v as Record<string, unknown>);
    return (
      <>
        {"{\n"}
        {e.map(([k, x], i) => (
          <span key={k}>
            {pad}
            <span className="k">{k}</span>: <Json v={x} ind={ind + 1} />
            {i < e.length - 1 ? ",\n" : "\n"}
          </span>
        ))}
        {end + "}"}
      </>
    );
  }
  if (typeof v === "number" || typeof v === "boolean") return <span className="n">{String(v)}</span>;
  return <span className="s">"{String(v)}"</span>;
}

function StateView({ cat }: { cat: Catalog }) {
  const tr = useT();
  const st = cat.state!;
  const tables = cat.systems.reduce((n, s) => n + s.tables.length, 0);
  return (
    <>
      <div className="dstatehead">
        <div className="dsyshead">
          <h2>{tr(st.label)}</h2>
          {st.engine && <span className="eng">{st.engine}</span>}
          {st.rows != null && <span className="quiet">{tr("{n} documents, one per customer", { n: fmt(st.rows) })}</span>}
        </div>
        {st.about && <p className="sub">{tr(st.about)} {tr("Here is the featured customer's document, with each list cut to its first item.")}</p>}
      </div>
      {st.error && <div className="notice">{tr("The Tapstate view could not be read: {e}", { e: st.error })}</div>}
      <div className="dcmp">
        <div className="box">
          <div className="dmini">{tr("To see all of one customer, the direct agent reads")}</div>
          <b>{tables}</b> <span className="quiet">{tr("tables across {n} systems, each with its own key format", { n: cat.systems.length })}</span>
        </div>
        <div className="box">
          <div className="dmini">{tr("The Tapstate agent reads")}</div>
          <b>1</b> <span className="quiet">{tr("document, found by its customer_id or the customer's name")}</span>
        </div>
      </div>
      {st.document && (
        <pre className="ddoc">
          <Json v={st.document} />
        </pre>
      )}
    </>
  );
}

export default function Data() {
  const t = useT();
  const [cat, setCat] = useState<Catalog | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<string | null>(readTab());

  useEffect(() => {
    api.data().then(setCat, (e) => setErr((e as Error).message));
  }, []);

  const tabs = useMemo(() => {
    if (!cat) return [];
    const out = cat.systems.map((s) => ({ id: s.id, label: s.label, engine: s.engine, state: false }));
    if (cat.state) out.push({ id: STATE_TAB, label: cat.state.label, engine: cat.state.engine ?? "", state: true });
    return out;
  }, [cat]);
  const cur = tabs.find((x) => x.id === tab)?.id ?? tabs[0]?.id;
  const sys = cat?.systems.find((s) => s.id === cur);
  const who = cat?.featured?.name ? `${cat.featured.name} (${cat.featured.customer_id})` : cat?.featured?.customer_id;

  return (
    <main className="narrow datapage">
      <section>
        <h1 className="dh1">{t("The bank behind the demo")}</h1>
        <p className="lead">
          {t("The direct agent reads six source systems. Each one is walled off in its own database schema with its own login, so a query can't join across them, and each writes the customer key its own way. The Tapstate agent reads one document per customer, built from the same six systems.")}
        </p>
      </section>

      {err && <div className="notice">{t("The data could not be loaded: {e}", { e: err })}</div>}
      {!cat && !err && <div className="panel quiet">{t("Reading the six systems…")}</div>}

      {cat && cat.keys.length > 0 && (
        <section className="panel">
          <h2>{t("One customer, six spellings")}</h2>
          <p className="sub">
            {t("To answer a question about one customer, the direct agent first has to work out how each system names that customer.")}{" "}
            {who ? t("These are real keys from the data, for {who}.", { who }) : t("These are real keys from the data.")}
          </p>
          <div className="dscroll">
            <table className="dkeys">
              <thead>
                <tr><th>{t("System")}</th><th>{t("Where the customer is")}</th><th>{t("How it is written")}</th><th>{t("Example")}</th></tr>
              </thead>
              <tbody>
                {cat.keys.map((k) => (
                  <tr key={k.system} className={k.state ? "st" : ""}>
                    <td><b>{t(k.system)}</b></td>
                    <td className="mono">{k.where}</td>
                    <td>{t(k.how)}</td>
                    <td>
                      <span className="keyv mono">{k.example}</span>
                      {k.note && <small className="quiet"> {t(k.note)}</small>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {cat && (
        <section className="panel">
          <h2>{t("Look inside each system")}</h2>
          <p className="sub">
            {t("Pick a system, then a table, to see its columns and a few sample rows. Key columns are highlighted.")}{" "}
            {cat.featured?.name ? t("A bar on the left of a row marks one of {who}'s rows.", { who: cat.featured.name }) : t("A bar on the left of a row marks one of the featured customer's rows.")}
          </p>
          <div className="dtabs" role="tablist">
            {tabs.map((x) => (
              <button key={x.id} type="button" role="tab" className={"dtab" + (x.state ? " state" : "")} aria-selected={x.id === cur}
                onClick={() => { setTab(x.id); saveTab(x.id); }}>
                {t(x.label)} {x.engine && <small>{x.engine}</small>}
              </button>
            ))}
          </div>
          {cur === STATE_TAB && cat.state ? <StateView cat={cat} /> : sys ? <SystemView sys={sys} /> : null}
        </section>
      )}

      <p className="foot quiet">
        {t("The data is synthetic: an invented Singapore retail bank. E-mail addresses and phone numbers are hidden on this page. The rows are read live, with the same read-only logins the agents use.")}
      </p>
    </main>
  );
}
