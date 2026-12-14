import { mergeTranslations, type TranslationOverride } from '@hermes/shared/i18n'

import { en } from './en'
import type { Translations } from './types'

export type TranslationOverrides = TranslationOverride<Translations>

// Locale modules load synchronously for offline use. Avoid merging every nested
// catalog at startup. A section retains the same identity after its first read.
export function defineLocale(overrides: TranslationOverrides): Translations {
  const catalog = { ...en }

  for (const key of Object.keys(overrides) as (keyof Translations)[]) {
    Object.defineProperty(catalog, key, {
      configurable: true,
      enumerable: true,
      get() {
        const value = mergeTranslations<unknown>(en[key], overrides[key])
        Object.defineProperty(catalog, key, { configurable: true, enumerable: true, writable: true, value })

        return value
      }
    })
  }

  return catalog
}
