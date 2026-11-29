import { createContext, ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import ja from "./locales/ja.json";
import zh from "./locales/zh.json";

// The page language. Strings are written in English in the code and looked up by that English text in
// locales/<lang>.json; a string with no entry is shown in English. "{name}" in a string is filled in from
// the vars passed to t(). Data values, SQL, keys and the agents' own output are never translated.

export type Lang = "en" | "ja" | "zh";
export const LANGS: { id: Lang; label: string; html: string }[] = [
  { id: "en", label: "English", html: "en" },
  { id: "ja", label: "日本語", html: "ja" },
  { id: "zh", label: "简体中文", html: "zh-Hans" },
];
const DICTS: Record<Lang, Record<string, string>> = { en: {}, ja, zh };
const KEY = "osb-lang";

function initial(): Lang {
  const fromUrl = new URLSearchParams(window.location.search).get("lang");
  if (fromUrl && fromUrl in DICTS) return fromUrl as Lang;
  try {
    const saved = localStorage.getItem(KEY);
    if (saved && saved in DICTS) return saved as Lang;
  } catch {
    /* private window: fall through */
  }
  const nav = (navigator.language || "").toLowerCase();
  if (nav.startsWith("ja")) return "ja";
  if (nav.startsWith("zh")) return "zh";
  return "en";
}

export type T = (en: string, vars?: Record<string, string | number>) => string;

export function translate(lang: Lang, en: string, vars?: Record<string, string | number>): string {
  let s = DICTS[lang][en] ?? en;
  if (vars) for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(String(v));
  return s;
}

const Ctx = createContext<{ lang: Lang; setLang: (l: Lang) => void; t: T }>({
  lang: "en",
  setLang: () => {},
  t: (en, vars) => translate("en", en, vars),
});

export function LangProvider({ children }: { children: ReactNode }) {
  const [lang, set] = useState<Lang>(initial);
  const setLang = useCallback((l: Lang) => {
    set(l);
    try {
      localStorage.setItem(KEY, l);
    } catch {
      /* not saved: the choice lasts for this visit */
    }
  }, []);
  useEffect(() => {
    document.documentElement.lang = LANGS.find((x) => x.id === lang)?.html ?? "en";
  }, [lang]);
  const t = useCallback<T>((en, vars) => translate(lang, en, vars), [lang]);
  const value = useMemo(() => ({ lang, setLang, t }), [lang, setLang, t]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export const useLang = () => useContext(Ctx);
export const useT = () => useContext(Ctx).t;

export function LangPicker() {
  const { lang, setLang, t } = useLang();
  return (
    <select className="langpick" aria-label={t("Language")} value={lang} onChange={(e) => setLang(e.target.value as Lang)}>
      {LANGS.map((l) => <option key={l.id} value={l.id}>{l.label}</option>)}
    </select>
  );
}

/** A translated string with light markup: <b>…</b>, <code>…</code>, and <a0>…</a0>, <a1>…</a1> for the given links. */
export function Rich({ s, links = [] }: { s: string; links?: string[] }) {
  const parts: ReactNode[] = [];
  const re = /<(b|code|a\d)>(.*?)<\/\1>/g;
  let last = 0, m: RegExpExecArray | null, i = 0;
  while ((m = re.exec(s))) {
    if (m.index > last) parts.push(s.slice(last, m.index));
    const [, tag, inner] = m;
    if (tag === "b") parts.push(<b key={i++}>{inner}</b>);
    else if (tag === "code") parts.push(<code key={i++}>{inner}</code>);
    else parts.push(<a key={i++} href={links[Number(tag.slice(1))]}>{inner}</a>);
    last = re.lastIndex;
  }
  if (last < s.length) parts.push(s.slice(last));
  return <>{parts}</>;
}
