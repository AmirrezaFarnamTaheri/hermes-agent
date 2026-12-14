export type GatewayAuthProvider = {
  name: string
  supportsPassword: boolean
}

const GATEWAY_AUTH_PROVIDERS_CACHE_MAX = 64

export function createGatewayAuthProvidersLookup(
  fetchProvidersJson: (url: string, headers: Record<string, string>) => Promise<any>,
) {
  const cache = new Map<string, GatewayAuthProvider[]>()

  return async function gatewayAuthProviders(
    baseUrl: string,
    headers: Record<string, string> = {},
  ): Promise<GatewayAuthProvider[]> {
    const cached = cache.get(baseUrl)

    if (cached) {
      cache.delete(baseUrl)
      cache.set(baseUrl, cached)

      return cached
    }

    let providers: GatewayAuthProvider[] = []

    try {
      const body = await fetchProvidersJson(`${baseUrl}/api/auth/providers`, headers)

      if (Array.isArray(body?.providers)) {
        providers = body.providers
          .filter((p: any) => p && typeof p === 'object')
          .map((p: any) => ({ name: String(p.name || ''), supportsPassword: Boolean(p.supports_password) }))
          .filter((p: GatewayAuthProvider) => p.name)
      }

      cache.delete(baseUrl)
      cache.set(baseUrl, providers)

      while (cache.size > GATEWAY_AUTH_PROVIDERS_CACHE_MAX) {
        const oldest = cache.keys().next().value

        if (oldest === undefined) {
          break
        }

        cache.delete(oldest)
      }
    } catch {
      // Optional metadata — an unreadable list keeps the strict guard.
    }

    return providers
  }
}
