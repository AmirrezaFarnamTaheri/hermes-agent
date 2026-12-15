// Measure the built renderer offline. Static dependency bytes exclude lazy imports.
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

export function staticFiles(manifest) {
  const visited = new Set()
  const files = new Set()
  function visit(key) {
    if (visited.has(key)) return
    visited.add(key)
    const chunk = manifest[key]
    if (!chunk?.file) throw new Error(`Missing renderer chunk ${key}`)
    files.add(chunk.file)
    for (const asset of [...(chunk.css ?? []), ...(chunk.assets ?? [])]) files.add(asset)
    for (const dependency of chunk.imports ?? []) visit(dependency)
  }
  visit('index.html')
  files.add('index.html')
  return files
}

export function footprint(root) {
  const manifest = JSON.parse(readFileSync(join(root, 'renderer-manifest.json'), 'utf8'))
  const files = staticFiles(manifest)
  let staticBytes = 0
  let totalBytes = 0
  function walk(dir, prefix) {
    for (const item of readdirSync(dir, { withFileTypes: true })) {
      const file = join(dir, item.name)
      const key = prefix + item.name
      if (item.isDirectory()) walk(file, key + '/')
      else if (item.isFile()) {
        const size = statSync(file).size
        totalBytes += size
        if (files.delete(key)) staticBytes += size
      }
    }
  }
  walk(root, '')
  if (files.size) throw new Error(`Missing renderer assets: ${[...files].join(', ')}`)
  return { staticBytes, totalBytes }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  console.log(JSON.stringify(footprint(resolve(process.argv[2] ?? 'dist'))))
}
