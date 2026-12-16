// From apps/desktop after building: node scripts/desktop-resources.mjs [--install PATH] [--spawn]
import { lstatSync, readdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'
import { footprint } from './renderer-footprint.mjs'

export function installSize(root) {
  if (!root) return { status: 'unavailable', reason: 'no-install-root' }
  if (!lstatSync(root).isDirectory()) throw new Error('Expected an unpacked application directory')
  let bytes = 0
  let files = 0
  const dirs = [root]
  while (dirs.length) {
    const dir = dirs.pop()
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name)
      if (entry.isDirectory()) dirs.push(path)
      else if (entry.isFile()) {
        bytes += lstatSync(path).size
        files++
      }
    }
  }
  if (!files) throw new Error('No installed files found')
  return { status: 'measured', bytes, files }
}

async function snapshot(cdp) {
  const { metrics } = await cdp.send('Performance.getMetrics')
  const values = Object.fromEntries(metrics.map(({ name, value }) => [name, value]))
  for (const key of ['Timestamp', 'TaskDuration', 'JSHeapUsedSize']) {
    if (!Number.isFinite(values[key]) || values[key] < 0) throw new Error('Missing renderer metric: ' + key)
  }
  return values
}

async function readiness(cdp) {
  return cdp.eval(`({
    composer: !!document.querySelector('[data-slot="composer-rich-input"]'),
    connected: window.__PERF_DRIVE__?.connected?.() ?? null
  })`)
}

export async function sampleIdle({ cdp, teardown }, wait = sleep) {
  try {
    await cdp.send('Performance.enable')
    let start = await readiness(cdp)
    // A cold local gateway can outlast the initial renderer settle. Ordinary
    // builds have no probe (null), so waiting cannot qualify those builds.
    if (start.connected === false) {
      for (let attempt = 0; attempt < 90 && start.connected === false; attempt++) {
        await wait(2000)
        start = await readiness(cdp)
      }
      if (start.connected) {
        await wait(15000)
        start = await readiness(cdp)
      }
    }
    const before = await snapshot(cdp)
    await wait(10000)
    const after = await snapshot(cdp)
    const end = await readiness(cdp)
    const seconds = after.Timestamp - before.Timestamp
    const busy = after.TaskDuration - before.TaskDuration
    if (seconds <= 0 || busy < 0) throw new Error('Renderer counters reset during sampling')
    return {
      status: start.composer && end.composer && start.connected && end.connected ? 'measured' : 'unverified',
      start,
      end,
      elapsedMs: seconds * 1000,
      taskMs: busy * 1000,
      taskPercent: busy / seconds * 100,
      heapStartBytes: before.JSHeapUsedSize,
      heapEndBytes: after.JSHeapUsedSize
    }
  } finally {
    await teardown()
  }
}

async function measure(run) {
  try {
    return await run()
  } catch (error) {
    process.exitCode = 1
    console.error(error.message)
    return { status: 'unavailable', reason: 'measurement-failed' }
  }
}

async function idle(spawn) {
  if (!spawn) return { status: 'unavailable', reason: 'spawn-not-requested' }
  const { startIsolatedInstance } = await import('./perf/lib/launch.mjs')
  return sampleIdle(await startIsolatedInstance({ prod: true, seedConfig: false, passive: true, settleMs: 15000 }))
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { values } = parseArgs({ options: { install: { type: 'string' }, spawn: { type: 'boolean' } } })
  const report = {
    platform: process.platform, arch: process.arch, node: process.version,
    bundle: footprint(resolve('dist')),
    install: await measure(() => installSize(values.install)),
    rendererIdle: await measure(() => idle(values.spawn))
  }
  console.log(JSON.stringify(report))
}
