import { expect, test } from 'vitest'
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { footprint, staticFiles } from './renderer-footprint.mjs'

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

test('measures real nested static assets, excludes lazy bytes, and rejects missing files', () => {
  const root = mkdtempSync(join(tmpdir(), 'renderer-footprint-'))
  try {
    mkdirSync(join(root, 'assets', 'nested'), { recursive: true })
    const manifest = JSON.stringify({
      'index.html': { file: 'assets/main.js', imports: ['shared'], dynamicImports: ['lazy'] },
      shared: { file: 'assets/nested/shared.js', css: ['assets/nested/shared.css'] },
      lazy: { file: 'assets/lazy.js' },
    })
    writeFileSync(join(root, 'renderer-manifest.json'), manifest)
    writeFileSync(join(root, 'index.html'), 'html')
    writeFileSync(join(root, 'assets/main.js'), 'main')
    writeFileSync(join(root, 'assets/nested/shared.js'), 'shared')
    writeFileSync(join(root, 'assets/nested/shared.css'), 'css')
    writeFileSync(join(root, 'assets/lazy.js'), 'lazy chunk')
    expect(footprint(root)).toEqual({
      staticBytes: 4 + 4 + 6 + 3,
      totalBytes: Buffer.byteLength(manifest) + 4 + 4 + 6 + 3 + 10,
    })
    rmSync(join(root, 'assets/nested/shared.css'))
    expect(() => footprint(root)).toThrow(/Missing renderer assets: assets\/nested\/shared\.css/)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
