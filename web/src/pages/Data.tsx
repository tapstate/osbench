import { useEffect, useMemo, useState } from "react";
import { api, Catalog, CatalogSystem, CatalogTable, fmt } from "../api";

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
  if (t.error) return <div className="notice">This table could not be read: {t.error}</div>;
  const keys = new Set(sys.keys);
  return (
    <>
      <p className="dmini">
        {t.name} · {fmt(t.rows)} rows
        {t.featured_total != null && <> · {fmt(t.featured_total)} for the featured customer</>}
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
        <p className="sub" style={{ marginTop: 10 }}>The featured customer has no rows here, so these rows belong to other customers.</p>
      )}
    </>
  );
}

function SystemView({ sys }: { sys: CatalogSystem }) {
  const [sel, setSel] = useState(sys.tables[0]?.name);
  useEffect(() => setSel(sys.tables[0]?.name), [sys.id]);
  const t = sys.tables.find((x) => x.name === sel) ?? sys.tables[0];
  return (
    <>
      <div className="dsyshead">
        <h2>{sys.label}</h2>
        <span className="eng">{sys.engine}</span>
        {sys.about && <span className="quiet">{sys.about}</span>}
      </div>
      {sys.error && <div className="notice">This system could not be read: {sys.error}</div>}
      {!sys.error && (
        <div className="dsysgrid">
          <div className="dtlist" role="tablist" aria-label={`${sys.label} tables`}>
            {sys.tables.map((x) => (
              <button key={x.name} type="button" role="tab" className="dtbl" aria-selected={x.name === t?.name} onClick={() => setSel(x.name)}>
                {x.name} <small>{x.error ? "error" : fmt(x.rows)}</small>
              </button>
            ))}
          </div>
          <div style={{ minWidth: 0 }}>{t && <TableView sys={sys} t={t} />}</div>
        </div>
      )}
      <div className="dlegend">
        <span><span className="sw key" />key column</span>
        <span><span className="sw her" />one of the featured customer's rows</span>
      </div>
    </>
  );
}

function Json({ v, ind = 0 }: { v: unknown; ind?: number }): JSX.Element {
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
  const st = cat.state!;
  const tables = cat.systems.reduce((n, s) => n + s.tables.length, 0);
  return (
    <>
      <div className="dstatehead">
        <div className="dsyshead">
          <h2>{st.label}</h2>
          {st.engine && <span className="eng">{st.engine}</span>}
          {st.rows != null && <span className="quiet">{fmt(st.rows)} documents, one per customer</span>}
        </div>
        {st.about && <p className="sub">{st.about} Here is the featured customer's document, with each list cut to its first item.</p>}
      </div>
      {st.error && <div className="notice">The Tapstate view could not be read: {st.error}</div>}
      <div className="dcmp">
        <div className="box">
          <div className="dmini">To see all of one customer, the direct agent reads</div>
          <b>{tables}</b> <span className="quiet">tables across {cat.systems.length} systems, each with its own key format</span>
        </div>
        <div className="box">
          <div className="dmini">The Tapstate agent reads</div>
          <b>1</b> <span className="quiet">document, found by its customer_id or the customer's name</span>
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
  const [cat, setCat] = useState<Catalog | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<string | null>(readTab());

  useEffect(() => {
    api.data().then(setCat, (e) => setErr((e as Error).message));
  }, []);

  const tabs = useMemo(() => {
    if (!cat) return [];
    const t = cat.systems.map((s) => ({ id: s.id, label: s.label, engine: s.engine, state: false }));
    if (cat.state) t.push({ id: STATE_TAB, label: cat.state.label, engine: cat.state.engine ?? "", state: true });
    return t;
  }, [cat]);
  const cur = tabs.find((t) => t.id === tab)?.id ?? tabs[0]?.id;
  const sys = cat?.systems.find((s) => s.id === cur);
  const who = cat?.featured?.name ? `${cat.featured.name} (${cat.featured.customer_id})` : cat?.featured?.customer_id;

  return (
    <main className="narrow datapage">
      <section>
        <h1 className="dh1">The bank behind the demo</h1>
        <p className="lead">
          The direct agent reads six source systems. Each one is walled off in its own database schema with its own login, so a
          query can't join across them, and each writes the customer key its own way. The Tapstate agent reads one document
          per customer, built from the same six systems.
        </p>
      </section>

      {err && <div className="notice">The data could not be loaded: {err}</div>}
      {!cat && !err && <div className="panel quiet">Reading the six systems…</div>}

      {cat && cat.keys.length > 0 && (
        <section className="panel">
          <h2>One customer, six spellings</h2>
          <p className="sub">
            To answer a question about one customer, the direct agent first has to work out how each system names that customer.
            These are real keys from the data{who ? <>, for {who}</> : null}.
          </p>
          <div className="dscroll">
            <table className="dkeys">
              <thead>
                <tr><th>System</th><th>Where the customer is</th><th>How it is written</th><th>Example</th></tr>
              </thead>
              <tbody>
                {cat.keys.map((k) => (
                  <tr key={k.system} className={k.state ? "st" : ""}>
                    <td><b>{k.system}</b></td>
                    <td className="mono">{k.where}</td>
                    <td>{k.how}</td>
                    <td>
                      <span className="keyv mono">{k.example}</span>
                      {k.note && <small className="quiet"> {k.note}</small>}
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
          <h2>Look inside each system</h2>
          <p className="sub">
            Pick a system, then a table, to see its columns and a few sample rows. Key columns are highlighted. A bar on the left
            of a row marks one of {cat.featured?.name ? `${cat.featured.name.split(" ")[0]}'s` : "the featured customer's"} rows.
          </p>
          <div className="dtabs" role="tablist">
            {tabs.map((t) => (
              <button key={t.id} type="button" role="tab" className={"dtab" + (t.state ? " state" : "")} aria-selected={t.id === cur}
                onClick={() => { setTab(t.id); saveTab(t.id); }}>
                {t.label} {t.engine && <small>{t.engine}</small>}
              </button>
            ))}
          </div>
          {cur === STATE_TAB && cat.state ? <StateView cat={cat} /> : sys ? <SystemView sys={sys} /> : null}
        </section>
      )}

      <p className="foot quiet">
        The data is synthetic: an invented Indian retail bank. E-mail addresses and phone numbers are hidden on this page. The
        rows are read live, with the same read-only logins the agents use.
      </p>
    </main>
  );
}
