import fs from 'node:fs'
import { createRequire } from 'node:module'

import { expect, test } from 'vitest'

import { emojiAsset } from './emoji-assets.mjs'

test('offline emoji data preserves all picker variants and composer fields', () => {
  const require = createRequire(import.meta.url)
  const input = fs.readFileSync(require.resolve('emojibase-data/en/data.json'))
  const output = emojiAsset('en/data.json', input)
  const expected = JSON.parse(input)

  for (const item of expected) {
    delete item.text
    delete item.type
    delete item.order

    if (item.skins) {
      item.skins = item.skins.map(skin => ({ tone: skin.tone, emoji: skin.emoji }))
    }
  }

  expect(JSON.parse(output)).toEqual(expected)
  expect(output.byteLength).toBeLessThan(input.byteLength)
  expect(emojiAsset('en/messages.json', input)).toBe(input)
})
