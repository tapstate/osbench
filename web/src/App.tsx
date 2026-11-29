import { useEffect, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { api, fmt, Status } from "./api";
import Home from "./pages/Home";
import Demo from "./pages/Demo";
import Data from "./pages/Data";
import Methods from "./pages/Methods";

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
  const f = status?.freshness;
  if (!f) return null;
  if (!f.live)
    return (
      <div className="fresh" id="t-fresh">
        <span><span className="dot off" />Source changes paused</span>
      </div>
    );
  const last = f.last_write ? new Date(f.last_write).toLocaleTimeString([], { hour12: false }) : "–";
  return (
    <div className="fresh" id="t-fresh" title="A generator writes business events into the six source systems all day.">
      <span><span className="dot" />Sources changing live</span>
      <span>Last source write <b>{last}</b></span>
      {f.lag_s != null && <span>Tapstate behind sources by <b>{f.lag_s.toFixed(1)} s</b></span>}
      {f.events_today != null && <span>Events today <b>{fmt(f.events_today)}</b></span>}
    </div>
  );
}

export default function App() {
  const [status, refresh] = useStatus();
  const loc = useLocation();
  const [tourKey, setTourKey] = useState(0);
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [loc.pathname]);
  return (
    <>
      <header className="top">
        <NavLink to="/" className="brand">
          OSBench <span>Same question, two agents, different data</span>
        </NavLink>
        <nav className="nav" aria-label="Main">
          <NavLink to="/" end>Home</NavLink>
          <NavLink to="/demo">Demo</NavLink>
          <NavLink to="/data">The data</NavLink>
          <NavLink to="/methods">Methods</NavLink>
          {loc.pathname === "/demo" && (
            <button type="button" onClick={() => setTourKey((k) => k + 1)}>Guided tour</button>
          )}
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
    </>
  );
}
