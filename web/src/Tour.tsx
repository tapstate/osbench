import { useEffect, useState } from "react";
import { useT } from "./i18n";

export type TourStep = { target: string; title: string; text: string };

const SEEN = "osb-tour";

function seen(): boolean {
  try {
    return localStorage.getItem(SEEN) === "done";
  } catch {
    return false;
  }
}

/** A short guided tour: highlights one element at a time with a tip under it. Runs once per browser,
 *  again from the header's "Guided tour", or with #tour in the address. */
export default function Tour({ steps, restart }: { steps: TourStep[]; restart: number }) {
  const t = useT();
  const [i, setI] = useState<number>(-1);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  useEffect(() => {
    if (restart > 0 || location.hash === "#tour" || !seen()) {
      const id = setTimeout(() => setI(0), 400);
      return () => clearTimeout(id);
    }
  }, [restart]);

  useEffect(() => {
    document.querySelectorAll(".hl").forEach((e) => e.classList.remove("hl"));
    if (i < 0 || i >= steps.length) {
      setPos(null);
      return;
    }
    const el = document.getElementById(steps[i].target);
    if (!el) {
      setI(i + 1);
      return;
    }
    el.classList.add("hl");
    el.scrollIntoView({ block: "center" });
    const place = () => {
      const r = el.getBoundingClientRect();
      setPos({
        top: window.scrollY + r.bottom + 10,
        left: Math.max(12, Math.min(window.scrollX + r.left, window.innerWidth - 320)),
      });
    };
    place();
    const id = setTimeout(place, 350); // after scrolling settles
    return () => clearTimeout(id);
  }, [i, steps]);

  const end = () => {
    setI(steps.length);
    try {
      localStorage.setItem(SEEN, "done");
    } catch {
      /* storage blocked: the tour shows again next time */
    }
  };

  if (i < 0 || i >= steps.length || !pos) return null;
  const s = steps[i];
  const last = i === steps.length - 1;
  return (
    <div className="tip" style={{ top: pos.top, left: pos.left }} role="dialog" aria-label={t(s.title)}>
      <div className="n">{t("{i} of {n}", { i: i + 1, n: steps.length })}</div>
      <b>{t(s.title)}</b>
      <div>{t(s.text)}</div>
      <button type="button" onClick={() => (last ? end() : setI(i + 1))}>{last ? t("Got it") : t("Next")}</button>
      {!last && <button type="button" className="skip" onClick={end}>{t("Skip tour")}</button>}
    </div>
  );
}
