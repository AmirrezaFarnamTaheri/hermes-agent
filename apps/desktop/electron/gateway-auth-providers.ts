export type GatewayAuthProvider = {
  name: string
  supportsPassword: boolean
}

export type GatewayAuthProvidersLookup = ((
  baseUrl: string,
  headers?: Record<string, string>,
) => Promise<GatewayAuthProvider[]>) & {
  clear: (baseUrl?: string) => void
}

export type GatewayAuthProvidersOptions = {
  ttlMs?: number
  maxEntries?: number
  now?: () => number
}

export const GATEWAY_AUTH_PROVIDERS_CACHE_MAX = 64
export const GATEWAY_AUTH_PROVIDERS_TTL_MS = 60_000

function cacheKeyFor(baseUrl: string, headers: Record<string, string>): string {
  const entries = Object.entries(headers)
  if (entries.length === 0) {
    return baseUrl
  }
  entries.sort(([a], [b]) => a.localeCompare(b))
  // FNV-1a 32-bit digest over sorted header pairs avoids storing raw credentials in cache keys.
  let hash = 0x811c9dc5
  for (const [key, val] of entries) {
    const piece = `${key.toLowerCase()}=${val}\n`
    for (let i = 0; i < piece.length; i += 1) {
      hash ^= piece.charCodeAt(i)
      hash = Math.imul(hash, 0x01000193)
    }
  }
  return `${baseUrl}\0${(hash >>> 0).toString(16)}`
}

export function createGatewayAuthProvidersLookup(
  fetchProvidersJson: (url: string, headers: Record<string, string>) => Promise<any>,
  options: GatewayAuthProvidersOptions = {},
): GatewayAuthProvidersLookup {
  const ttlMs = options.ttlMs ?? GATEWAY_AUTH_PROVIDERS_TTL_MS
  const maxEntries = options.maxEntries ?? GATEWAY_AUTH_PROVIDERS_CACHE_MAX
  const now = options.now ?? Date.now
  const cache = new Map<string, { providers: GatewayAuthProvider[]; expiresAt: number }>()
  type InflightEntry = { promise: Promise<GatewayAuthProvider[]>; invalidated: boolean }
  const inflight = new Map<string, InflightEntry>()

  const gatewayAuthProviders = async function gatewayAuthProviders(
    baseUrl: string,
    headers: Record<string, string> = {},
  ): Promise<GatewayAuthProvider[]> {
    const key = cacheKeyFor(baseUrl, headers)
    const curNow = now()
    const cached = cache.get(key)
    if (cached && cached.expiresAt > curNow) {
      cache.delete(key)
      cache.set(key, cached)
      return cached.providers
    }
    if (cached) {
      cache.delete(key)
    }

    const pending = inflight.get(key)
    if (pending) {
      return pending.promise
    }

    const state: InflightEntry = { promise: Promise.resolve([]), invalidated: false }
    const request = (async (): Promise<GatewayAuthProvider[]> => {
      let providers: GatewayAuthProvider[] = []
      try {
        const body = await fetchProvidersJson(`${baseUrl}/api/auth/providers`, headers)
        if (Array.isArray(body?.providers)) {
          providers = body.providers
            .filter((p: any) => p && typeof p === 'object')
            .map((p: any) => ({ name: String(p.name || ''), supportsPassword: Boolean(p.supports_password) }))
            .filter((p: GatewayAuthProvider) => p.name)
        }
        if (!state.invalidated) {
          cache.delete(key)
          cache.set(key, { providers, expiresAt: now() + ttlMs })
          while (cache.size > maxEntries) {
            const oldest = cache.keys().next().value
            if (oldest === undefined) {
              break
            }
            cache.delete(oldest)
          }
        }
      } catch {
        // Optional metadata — an unreadable list keeps the strict guard.
      } finally {
        if (inflight.get(key) === state) {
          inflight.delete(key)
        }
      }
      return providers
    })()

    state.promise = request
    inflight.set(key, state)
    return request
  } as GatewayAuthProvidersLookup

  gatewayAuthProviders.clear = (baseUrl?: string) => {
    if (baseUrl === undefined) {
      cache.clear()
      for (const entry of inflight.values()) {
        entry.invalidated = true
      }
      inflight.clear()
      return
    }
    const prefix = `${baseUrl}\0`
    for (const key of Array.from(cache.keys())) {
      if (key === baseUrl || key.startsWith(prefix)) {
        cache.delete(key)
      }
    }
    for (const [key, entry] of Array.from(inflight.entries())) {
      if (key === baseUrl || key.startsWith(prefix)) {
        entry.invalidated = true
        inflight.delete(key)
      }
    }
  }

  return gatewayAuthProviders
}
