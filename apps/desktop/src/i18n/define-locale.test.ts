import { expect, it } from 'vitest'

import { defineLocale } from './define-locale'
import { en } from './en'

it('materializes a translated section once, only on access, retaining English fallback', () => {
  let reads = 0
  const locale = defineLocale({
    get common() {
      reads += 1
      return { save: 'Zapisz' }
    }
  })

  expect(Object.keys(locale)).toContain('common')
  expect(reads).toBe(0)
  expect(locale.common.save).toBe('Zapisz')
  expect(locale.common.cancel).toBe(en.common.cancel)
  expect(locale.common).toBe(locale.common)
  expect(reads).toBe(1)
})
