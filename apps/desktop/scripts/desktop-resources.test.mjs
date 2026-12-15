import { expect, test, vi } from 'vitest'
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { installSize, sampleIdle } from './desktop-resources.mjs'

test('distinguishes missing installs from measured logical bytes', () => {
  expect(installSize().status).toBe('unavailable')
  const root = mkdtempSync(join(tmpdir(), 'hermes-app-size-'))
  try {
    expect(() => installSize(root)).toThrow(/No installed/)
    mkdirSync(join(root, 'resources'))
    writeFileSync(join(root, 'resources', 'app.asar'), 'app')
    writeFileSync(join(root, 'launcher'), 'exe')
    expect(installSize(root)).toEqual({ status: 'measured', files: 2, bytes: 6 })
  } finally {
    rmSync(root, { recursive: true })
  }
})

function connection(points) {
  const teardown = vi.fn()
  const cdp = {
    async send(method) {
      if (method === 'Performance.enable') return {}
      return { metrics: Object.entries(points.shift()).map(([name, value]) => ({ name, value })) }
    }
  }
  return { cdp, teardown }
}

test('uses measured interval for idle ratio and tears down the isolated app', async () => {
  const app = connection([
    { Timestamp: 5, TaskDuration: 1, JSHeapUsedSize: 200 },
    { Timestamp: 17, TaskDuration: 4, JSHeapUsedSize: 180 }
  ])
  const wait = vi.fn()
  expect(await sampleIdle(app, wait)).toMatchObject({
    elapsedMs: 12000, taskMs: 3000, taskPercent: 25, heapStartBytes: 200, heapEndBytes: 180
  })
  expect(wait).toHaveBeenCalledWith(10000)
  expect(app.teardown).toHaveBeenCalledOnce()
})

test('missing renderer counters cannot be reported as zero', async () => {
  const app = connection([{}])
  await expect(sampleIdle(app, vi.fn())).rejects.toThrow(/Missing renderer metric/)
  expect(app.teardown).toHaveBeenCalledOnce()
})
