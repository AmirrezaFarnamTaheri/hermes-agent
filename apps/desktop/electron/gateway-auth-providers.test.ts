import { describe, expect, it, vi } from 'vitest'

import { createGatewayAuthProvidersLookup } from './gateway-auth-providers'

describe('createGatewayAuthProvidersLookup', () => {
  it('caches within TTL, expires after TTL, and supports explicit clear()', async () => {
    let clock = 1_000
    const fetchJson = vi.fn().mockResolvedValue({
      providers: [{ name: 'local', supports_password: true }],
    })
    const lookup = createGatewayAuthProvidersLookup(fetchJson, { ttlMs: 500, now: () => clock })

    const first = await lookup('http://127.0.0.1:8080')
    expect(first).toEqual([{ name: 'local', supportsPassword: true }])
    expect(fetchJson).toHaveBeenCalledTimes(1)

    clock = 1_200
    await lookup('http://127.0.0.1:8080')
    expect(fetchJson).toHaveBeenCalledTimes(1)

    clock = 1_500
    await lookup('http://127.0.0.1:8080')
    expect(fetchJson).toHaveBeenCalledTimes(2)

    lookup.clear('http://127.0.0.1:8080')
    await lookup('http://127.0.0.1:8080')
    expect(fetchJson).toHaveBeenCalledTimes(3)
  })

  it('scopes cache keys by normalized auth headers and clears per baseUrl', async () => {
    const fetchJson = vi.fn(async (_url: string, headers: Record<string, string>) => ({
      providers: [{ name: headers.Authorization || 'anon', supports_password: false }],
    }))
    const lookup = createGatewayAuthProvidersLookup(fetchJson)

    const a = await lookup('http://127.0.0.1:8080', { Authorization: 'Bearer tok-a' })
    const b = await lookup('http://127.0.0.1:8080', { Authorization: 'Bearer tok-b' })
    expect(a).toEqual([{ name: 'Bearer tok-a', supportsPassword: false }])
    expect(b).toEqual([{ name: 'Bearer tok-b', supportsPassword: false }])
    expect(fetchJson).toHaveBeenCalledTimes(2)

    lookup.clear('http://127.0.0.1:8080')
    await lookup('http://127.0.0.1:8080', { Authorization: 'Bearer tok-a' })
    expect(fetchJson).toHaveBeenCalledTimes(3)
  })

  it('coalesces concurrent in-flight lookups and enforces LRU cap', async () => {
    let resolveFetch!: (val: unknown) => void
    const fetchJson = vi.fn(
      () =>
        new Promise((resolve) => {
          resolveFetch = resolve
        }),
    )
    const lookup = createGatewayAuthProvidersLookup(fetchJson, { maxEntries: 2 })

    const p1 = lookup('http://127.0.0.1:8080')
    const p2 = lookup('http://127.0.0.1:8080')
    expect(fetchJson).toHaveBeenCalledTimes(1)
    resolveFetch({ providers: [{ name: 'oauth', supports_password: false }] })
    await expect(Promise.all([p1, p2])).resolves.toEqual([
      [{ name: 'oauth', supportsPassword: false }],
      [{ name: 'oauth', supportsPassword: false }],
    ])

    const seqFetch = vi.fn().mockResolvedValue({ providers: [] })
    const bounded = createGatewayAuthProvidersLookup(seqFetch, { maxEntries: 2 })
    await bounded('http://host-1')
    await bounded('http://host-2')
    await bounded('http://host-3')
    await bounded('http://host-1')
    expect(seqFetch).toHaveBeenCalledTimes(4)
  })

  it('fences cleared in-flight fetches so stale completions do not populate cache or clobber new requests', async () => {
    const resolvers: Array<(val: unknown) => void> = []
    const fetchJson = vi.fn(
      () =>
        new Promise((resolve) => {
          resolvers.push(resolve)
        }),
    )
    const lookup = createGatewayAuthProvidersLookup(fetchJson)

    const stalePromise = lookup('http://127.0.0.1:8080')
    expect(fetchJson).toHaveBeenCalledTimes(1)

    lookup.clear('http://127.0.0.1:8080')

    const freshPromise = lookup('http://127.0.0.1:8080')
    expect(fetchJson).toHaveBeenCalledTimes(2)

    // Complete fresh request first, then late stale request — stale must not overwrite cache or fresh inflight state.
    resolvers[1]({ providers: [{ name: 'fresh', supports_password: true }] })
    await expect(freshPromise).resolves.toEqual([{ name: 'fresh', supportsPassword: true }])

    resolvers[0]({ providers: [{ name: 'stale', supports_password: false }] })
    await expect(stalePromise).resolves.toEqual([{ name: 'stale', supportsPassword: false }])

    await expect(lookup('http://127.0.0.1:8080')).resolves.toEqual([{ name: 'fresh', supportsPassword: true }])
    expect(fetchJson).toHaveBeenCalledTimes(2)

    // Full clear() also fences in-flight requests from writing late results into the cache.
    const pendingBeforeFullClear = lookup('http://127.0.0.1:9090')
    expect(fetchJson).toHaveBeenCalledTimes(3)
    lookup.clear()
    resolvers[2]({ providers: [{ name: 'invalidated-by-full-clear', supports_password: false }] })
    await expect(pendingBeforeFullClear).resolves.toEqual([
      { name: 'invalidated-by-full-clear', supportsPassword: false },
    ])
    const p4 = lookup('http://127.0.0.1:9090')
    expect(fetchJson).toHaveBeenCalledTimes(4)
    resolvers[3]({ providers: [] })
    await p4
  })

  it('distinguishes delimiter-ambiguous header values while sharing case-folded header keys', async () => {
    const fetchJson = vi.fn(async (_url: string, headers: Record<string, string>) => ({
      providers: [{ name: JSON.stringify(headers), supports_password: false }],
    }))
    const lookup = createGatewayAuthProvidersLookup(fetchJson)

    const delim1 = await lookup('http://127.0.0.1:8080', { 'X-A': '1\nx-b=2' })
    const delim2 = await lookup('http://127.0.0.1:8080', { 'X-A': '1', 'X-B': '2' })
    expect(delim1).not.toEqual(delim2)
    expect(fetchJson).toHaveBeenCalledTimes(2)

    await lookup('http://127.0.0.1:8080', { Authorization: 'Bearer tok' })
    await lookup('http://127.0.0.1:8080', { authorization: 'Bearer tok' })
    expect(fetchJson).toHaveBeenCalledTimes(3)
  })
})
