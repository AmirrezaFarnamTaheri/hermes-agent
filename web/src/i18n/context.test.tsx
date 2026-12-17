// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { I18nProvider, LOCALE_META, useI18n } from "./context";
import type { Locale } from "./types";

afterEach(() => {
  vi.unstubAllGlobals();
  document.documentElement.removeAttribute("dir");
  document.documentElement.removeAttribute("lang");
});

it("loads only the selected locale, preserves direction and ignores superseded selections", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const saved = new Map([["hermes-locale", "ar"]]);
  vi.stubGlobal("localStorage", { getItem: saved.get.bind(saved), setItem: saved.set.bind(saved) });
  const container = document.createElement("div");
  const root = createRoot(container);
  let select: (locale: Locale) => void;
  const rendered: Locale[] = [];
  function Current() {
    const { locale, setLocale, t } = useI18n();
    rendered.push(locale);
    select = setLocale;
    return <span>{locale} {t.common.save}</span>;
  }
  try {
    await act(async () => root.render(<I18nProvider><Current /></I18nProvider>));
    await act(async () => vi.dynamicImportSettled());
    expect(container.textContent).toBe("ar حفظ");
    expect(rendered).toEqual(["en", "ar"]);
    expect(document.documentElement.dir).toBe("rtl");
    for (const locale of Object.keys(LOCALE_META) as Locale[]) {
      await act(async () => select(locale));
      await act(async () => vi.dynamicImportSettled());
      expect(document.documentElement.lang).toBe(locale);
      expect(saved.get("hermes-locale")).toBe(locale);
    }
    expect(rendered).toEqual(["en", "ar", ...Object.keys(LOCALE_META)]);
    await act(async () => select("zh-hant"));
    await act(async () => select("en"));
    await act(async () => vi.dynamicImportSettled());
    expect(container.textContent).toBe("en Save");
    expect(document.documentElement.dir).toBe("ltr");
  } finally {
    await act(async () => root.unmount());
  }
});
