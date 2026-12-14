import { expect, test } from 'vitest'
import { staticFiles } from './renderer-footprint.mjs'

test('counts shared assets once and leaves dynamically imported chunks out', () => {
  const files = staticFiles({
    'index.html': { file: 'main.js', imports: ['a', 'b'], dynamicImports: ['lazy'] },
    a: { file: 'a.js', imports: ['b'], css: ['shared.css'] },
    b: { file: 'b.js', imports: ['a'], css: ['shared.css'], assets: ['font.woff'] },
    lazy: { file: 'lazy.js' },
  })
  expect([...files].sort()).toEqual(['a.js', 'b.js', 'font.woff', 'index.html', 'main.js', 'shared.css'])
  expect(() => staticFiles({ 'index.html': { file: 'main.js', imports: ['missing'] } })).toThrow(/missing/)
})
