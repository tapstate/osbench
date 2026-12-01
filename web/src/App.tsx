import { ReactNode, useEffect, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { api, fmt, Status } from "./api";
import Home from "./pages/Home";
import Demo from "./pages/Demo";
import Data from "./pages/Data";
import Methods from "./pages/Methods";
import { LangPicker, useT } from "./i18n";
import Cta from "./Cta";
import { TAPSTATE_CLOUD_URL } from "./links";

/** Polls /api/status so the header and the demo share one view of the budget and freshness. */
function useStatus(): [Status | null, () => void] {
  const [status, setStatus] = useState<Status | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    const load = () => api.status().then((s) => alive && setStatus(s)).catch(() => {});
    load();
    const id = setInterval(load, 10_000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [tick]);
  return [status, () => setTick((t) => t + 1)];
}

function Freshness({ status }: { status: Status | null }) {
  const t = useT();
  const f = status?.freshness;
  if (!f) return null;
  if (!f.live)
    return (
      <div className="fresh" id="t-fresh">
        <span><span className="dot off" />{t("Source changes paused")}</span>
      </div>
    );
  const last = f.last_write ? new Date(f.last_write).toLocaleTimeString([], { hour12: false }) : "–";
  const k = (s: string, v: ReactNode) => <span>{t(s)} <b>{v}</b></span>;
  return (
    <div className="fresh" id="t-fresh" title={t("A generator writes business events into the six source systems all day.")}>
      <span><span className="dot" />{t("Sources changing live")}</span>
      {k("Last source write", last)}
      {f.lag_s != null && k("Tapstate behind sources by", `${f.lag_s.toFixed(1)} s`)}
      {f.events_today != null && k("Events today", fmt(f.events_today))}
    </div>
  );
}

export default function App() {
  const [status, refresh] = useStatus();
  const loc = useLocation();
  const [tourKey, setTourKey] = useState(0);
  const t = useT();
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [loc.pathname]);
  return (
    <>
      <header className="top">
        <NavLink to="/" className="brand">
          OSBench <span>{t("Same question, two agents, different data")}</span>
        </NavLink>
        <nav className="nav" aria-label="Main">
          <NavLink to="/" end>{t("Home")}</NavLink>
          <NavLink to="/demo">{t("Demo")}</NavLink>
          <NavLink to="/data">{t("The data")}</NavLink>
          <NavLink to="/methods">{t("Methods")}</NavLink>
          {loc.pathname === "/demo" && (
            <button type="button" onClick={() => setTourKey((k) => k + 1)}>{t("Guided tour")}</button>
          )}
          <a className="navcta" href={TAPSTATE_CLOUD_URL} target="_blank" rel="noopener">{t("Tapstate Cloud")}</a>
          <LangPicker />
        </nav>
        <Freshness status={status} />
      </header>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/demo" element={<Demo status={status} refreshStatus={refresh} tourKey={tourKey} />} />
        <Route path="/data" element={<Data />} />
        <Route path="/methods" element={<Methods />} />
        <Route path="*" element={<Home />} />
      </Routes>
      <Cta />
    </>
  );
}
