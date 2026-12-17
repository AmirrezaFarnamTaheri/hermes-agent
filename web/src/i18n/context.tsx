import { applyDocumentLocale, LOCALE_ENDONYMS } from "@hermes/shared/i18n";
import { createContext, useCallback, useContext, useState, useEffect, type ReactNode } from "react";
import type { Locale, Translations } from "./types";
import { en } from "./en";

const loaders: Record<Exclude<Locale, "en">, () => Promise<Translations>> = {
  zh: () => import("./zh").then(m => m.zh),
  "zh-hant": () => import("./zh-hant").then(m => m.zhHant),
  ja: () => import("./ja").then(m => m.ja),
  de: () => import("./de").then(m => m.de),
  es: () => import("./es").then(m => m.es),
  fr: () => import("./fr").then(m => m.fr),
  tr: () => import("./tr").then(m => m.tr),
  uk: () => import("./uk").then(m => m.uk),
  af: () => import("./af").then(m => m.af),
  ko: () => import("./ko").then(m => m.ko),
  it: () => import("./it").then(m => m.it),
  ga: () => import("./ga").then(m => m.ga),
  pt: () => import("./pt").then(m => m.pt),
  ru: () => import("./ru").then(m => m.ru),
  hu: () => import("./hu").then(m => m.hu),
  ar: () => import("./ar").then(m => m.ar),
};

const SUPPORTED_LOCALES: Locale[] = ["en", ...Object.keys(loaders) as Locale[]];

// Display metadata for the language picker — endonyms from @hermes/shared so the
// desktop and web pickers can never disagree on a language's native name.
export const LOCALE_META: Record<Locale, { name: string }> = Object.fromEntries(
  SUPPORTED_LOCALES.map((id) => [id, { name: LOCALE_ENDONYMS[id] }]),
) as Record<Locale, { name: string }>;

const STORAGE_KEY = "hermes-locale";

function isLocale(value: string): value is Locale {
  return (SUPPORTED_LOCALES as string[]).includes(value);
}

function getInitialLocale(): Locale {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored && isLocale(stored)) return stored;
  } catch {
    // SSR or privacy mode
  }
  return "en";
}

interface I18nContextValue {
  locale: Locale;
  setLocale: (l: Locale) => void;
  t: Translations;
}

const I18nContext = createContext<I18nContextValue>({
  locale: "en",
  setLocale: () => {},
  t: en,
});

export function I18nProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState(() => ({ locale: getInitialLocale(), persist: false }));
  const setLocale = useCallback((locale: Locale) => setRequest({ locale, persist: true }), []);
  const [active, setActive] = useState<I18nContextValue>({ locale: "en", t: en, setLocale });

  useEffect(() => {
    let cancelled = false;
    const { locale, persist } = request;
    function activate(t: Translations) {
      if (cancelled) return;
      applyDocumentLocale(locale);
      setActive(current => current.locale === locale ? current : { locale, t, setLocale });
      if (!persist) return;
      try {
        localStorage.setItem(STORAGE_KEY, locale);
      } catch {
        // Locale selection still works in privacy mode.
      }
    }
    if (locale === "en") {
      activate(en);
    } else {
      void loaders[locale]().then(activate, () => {
        // Keep the current translation and saved preference if the chunk is offline.
        if (!cancelled && !persist) applyDocumentLocale("en");
      });
    }
    return () => { cancelled = true; };
  }, [request, setLocale]);

  return (
    <I18nContext.Provider value={active}>
      {children}
    </I18nContext.Provider>
  );
}

export function useI18n() {
  return useContext(I18nContext);
}
