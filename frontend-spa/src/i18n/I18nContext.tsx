import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { byteUnits, tables } from "./strings";
import type { Lang, Translate } from "./strings";

// Language state, shared storage key with the legacy app ("vu-lang" in
// localStorage) so the choice carries over between /dashboard and /app.
// Default: stored value, else Arabic when the browser language starts with
// "ar", else English — the legacy rule.

const LANG_STORAGE = "vu-lang";

function initialLang(): Lang {
  try {
    const stored = localStorage.getItem(LANG_STORAGE);
    if (stored === "en" || stored === "ar") return stored;
  } catch {
    // fall through to the browser language
  }
  return /^ar/i.test(navigator.language) ? "ar" : "en";
}

interface I18nValue {
  lang: Lang;
  t: Translate;
  toggleLang: () => void;
  fmtBytes: (n: number) => string;
}

const I18nContext = createContext<I18nValue | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLang] = useState<Lang>(initialLang);

  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
    try {
      localStorage.setItem(LANG_STORAGE, lang);
    } catch {
      // storage unavailable: language just won't persist
    }
  }, [lang]);

  const t = useCallback<Translate>(
    (key, vars) =>
      tables[lang][key].replace(/\{(\w+)\}/g, (_m, name: string) => vars?.[name] ?? ""),
    [lang],
  );

  const toggleLang = useCallback(() => {
    setLang((v) => (v === "ar" ? "en" : "ar"));
  }, []);

  const fmtBytes = useCallback(
    (n: number) => {
      const units = byteUnits[lang];
      let value = n;
      let i = 0;
      while (value >= 1024 && i < units.length - 1) {
        value /= 1024;
        i++;
      }
      const num = i === 0 ? String(Math.round(value)) : value.toFixed(value >= 100 ? 0 : 1);
      return `${num} ${units[i] ?? ""}`;
    },
    [lang],
  );

  const value = useMemo<I18nValue>(
    () => ({ lang, t, toggleLang, fmtBytes }),
    [lang, t, toggleLang, fmtBytes],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nValue {
  const ctx = useContext(I18nContext);
  if (!ctx) throw new Error("useI18n outside I18nProvider");
  return ctx;
}
