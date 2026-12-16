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
    eval: vi.fn(async () => ({ connected: true, composer: true })),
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
    status: 'measured', elapsedMs: 12000, taskMs: 3000, taskPercent: 25, heapStartBytes: 200, heapEndBytes: 180
  })
  expect(wait).toHaveBeenCalledWith(10000)
  expect(app.teardown).toHaveBeenCalledOnce()
})

test('missing renderer counters cannot be reported as zero', async () => {
  const app = connection([{}])
  await expect(sampleIdle(app, vi.fn())).rejects.toThrow(/Missing renderer metric/)
  expect(app.teardown).toHaveBeenCalledOnce()
})

test.each([
  [false, true, 'measured', [2000, 15000, 10000]],
  [null, null, 'unverified', [10000]],
  [false, false, 'unverified', [...Array(90).fill(2000), 10000]]
])('bounds gateway warmup for probe %s → %s', async (initial, connected, status, waits) => {
  const app = connection([
    { Timestamp: 1, TaskDuration: 0, JSHeapUsedSize: 200 },
    { Timestamp: 11, TaskDuration: 1, JSHeapUsedSize: 180 }
  ])
  app.cdp.eval.mockResolvedValueOnce({ composer: true, connected: initial })
  app.cdp.eval.mockResolvedValue({ composer: true, connected })
  const wait = vi.fn()
  expect(await sampleIdle(app, wait)).toMatchObject({ status, elapsedMs: 10000 })
  expect(wait.mock.calls.flat()).toEqual(waits)
  expect(app.teardown).toHaveBeenCalledOnce()
})

test('disconnected windows retain observations without qualifying as idle', async () => {
  const app = connection([
    { Timestamp: 1, TaskDuration: 0, JSHeapUsedSize: 200 },
    { Timestamp: 11, TaskDuration: 1, JSHeapUsedSize: 180 }
  ])
  app.cdp.eval.mockResolvedValueOnce({ composer: true, connected: true })
  app.cdp.eval.mockResolvedValueOnce({ composer: true, connected: false })
  expect(await sampleIdle(app, vi.fn())).toMatchObject({ status: 'unverified', taskPercent: 10 })
  expect(app.teardown).toHaveBeenCalledOnce()
})
