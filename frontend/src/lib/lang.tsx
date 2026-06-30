import React, { createContext, useContext, useEffect, useState, useCallback } from "react";
import { I18nManager } from "react-native";
import { storage } from "@/src/utils/storage";
import { tr } from "@/src/lib/i18n";
import type { Lang } from "@/src/lib/api";

interface LangCtx {
  lang: Lang;
  setLang: (l: Lang) => Promise<void>;
  t: (key: string) => string;
  isRTL: boolean;
}

const Ctx = createContext<LangCtx | null>(null);
const KEY = "chronicle.lang";

export function LangProvider({ children }: { children: React.ReactNode }) {
  const [lang, setLangState] = useState<Lang>("en");

  useEffect(() => {
    (async () => {
      const stored = await storage.getItem<string>(KEY, "en");
      if (stored && ["en", "ar", "fr", "es", "pt"].includes(stored)) {
        setLangState(stored as Lang);
      }
    })();
  }, []);

  const setLang = useCallback(async (l: Lang) => {
    await storage.setItem(KEY, l);
    setLangState(l);
    // RTL handling without reload (best-effort; some platforms require reload)
    try {
      I18nManager.allowRTL(l === "ar");
      I18nManager.forceRTL(l === "ar");
    } catch {}
  }, []);

  const t = useCallback((key: string) => tr(key, lang), [lang]);
  const isRTL = lang === "ar";

  return (
    <Ctx.Provider value={{ lang, setLang, t, isRTL }}>{children}</Ctx.Provider>
  );
}

export function useLang() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useLang must be used within LangProvider");
  return v;
}
