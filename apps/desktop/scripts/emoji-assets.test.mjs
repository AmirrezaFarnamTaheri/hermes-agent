import fs from 'node:fs'
import { createRequire } from 'node:module'

import { expect, test } from 'vitest'

import { emojiAsset, emojiShortcodes } from './emoji-assets.mjs'

test('bundled shortcodes preserve all searchable aliases without unused variant keys', () => {
  const require = createRequire(import.meta.url)
  const data = fs.readFileSync(require.resolve('emojibase-data/en/data.json'))
  const input = fs.readFileSync(require.resolve('emojibase-data/en/shortcodes/emojibase.json'))
  const output = emojiShortcodes(data, input)
  const codes = JSON.parse(input)
  const bundled = JSON.parse(output)
  for (const { hexcode } of JSON.parse(data)) {
    expect(bundled[hexcode]).toStrictEqual(codes[hexcode])
  }
  expect(output.byteLength).toBeLessThan(input.byteLength)
})

test('offline emoji data preserves consumer-required fields and drops bloat', () => {
  const require = createRequire(import.meta.url)
  const input = fs.readFileSync(require.resolve('emojibase-data/en/data.json'))
  const output = emojiAsset('en/data.json', input)
  const original = JSON.parse(input)
  const parsed = JSON.parse(output)

  expect(parsed).toHaveLength(original.length)
  for (const [index, item] of parsed.entries()) {
    const expected = { ...original[index] }
    delete expected.text
    delete expected.type
    delete expected.order
    if (expected.skins) {
      expected.skins = expected.skins.map(({ emoji, tone }) => ({ emoji, tone }))
    }
    expect(item).toStrictEqual(expected)
    expect(typeof item.emoji).toBe('string')
    expect(typeof item.hexcode).toBe('string')
    expect(typeof item.label).toBe('string')
    if (item.tags !== undefined) {
      expect(Array.isArray(item.tags)).toBe(true)
    }
    if (item.group !== undefined) {
      expect(typeof item.group).toBe('number')
    }
    if (item.subgroup !== undefined) {
      expect(typeof item.subgroup).toBe('number')
    }
    if (item.version !== undefined) {
      expect(typeof item.version).toBe('number')
    }
    expect(item).not.toHaveProperty('text')
    expect(item).not.toHaveProperty('type')
    expect(item).not.toHaveProperty('order')
    if (item.skins) {
      for (const skin of item.skins) {
        expect(Object.keys(skin).sort()).toEqual(['emoji', 'tone'])
      }
    }
  }
  expect(output.byteLength).toBeLessThan(input.byteLength)
  expect(emojiAsset('en/messages.json', input)).toBe(input)
})
