import { useStore } from '@nanostores/react'
import { atom } from 'nanostores'
import { useEffect, useState } from 'react'

import { getUsageAnalytics, type ProfileScope, profileScopeKey } from '@/hermes'

// Per-tool call counts come from a 365-day message scan — heavy, and purely
// cosmetic (Toolsets usage badges). Cache the result module-wide with a TTL so
// bouncing between tabs/pages doesn't re-run the scan every time. Keyed by
// the Capabilities scope profile: analytics are profile-scoped, so a scope or
// app-profile switch must not show the previous profile's counts.
const TOOL_CALLS_TTL_MS = 10 * 60 * 1000
const toolCallsCache = new Map<string, { at: number; value: Record<string, number> }>()

// Bumped once a forced pull has landed in the cache, so badges already on
// screen pick the fresh counts up instead of sitting out the TTL.
const $toolCallsRefreshed = atom(0)

function freshToolCalls(scopeKey: string): null | Record<string, number> {
  const cached = toolCallsCache.get(scopeKey)

  return cached && Date.now() - cached.at < TOOL_CALLS_TTL_MS ? cached.value : null
}

async function loadToolCalls(
  scopeKey: string,
  scopeProfile: ProfileScope,
  force = false
): Promise<Record<string, number>> {
  const cached = force ? null : freshToolCalls(scopeKey)

  if (cached) {
    return cached
  }

  const analytics = await getUsageAnalytics(365, scopeProfile)

  if (!Array.isArray(analytics.tools)) {
    throw new Error('Tool usage unavailable')
  }
  const value = Object.fromEntries(analytics.tools.map(e => [e.tool, e.count]))

  toolCallsCache.set(scopeKey, { at: Date.now(), value })

  return value
}

/** The page refresh's analytics leg (`useRefreshHotkey`): the one time the TTL
 *  is bypassed — but only if the badges have been on screen at least once;
 *  otherwise let the lazy load pick the counts up when Toolsets is first
 *  shown. */
export async function refreshToolCalls(profile: ProfileScope): Promise<void> {
  if (toolCallsCache.size === 0) {
    return
  }

  await loadToolCalls(profileScopeKey(profile), profile, true).catch(() => undefined)
  $toolCallsRefreshed.set($toolCallsRefreshed.get() + 1)
}

/**
 * tool name -> call count over the analytics window. `null` = still loading
 * (badges show skeletons); `{}` = loaded empty, undefined = unavailable.
 *
 * Mounting the Toolsets tab is what asks for the scan, so Skills and MCP never
 * pay for it and it can't starve the MCP tab's config load. A scope change
 * remounts the tab, so a slow load from the previous scope can never land on
 * the new one's badges.
 */
export function useToolCalls(profile: ProfileScope, enabled = true): undefined | null | Record<string, number> {
  const refreshed = useStore($toolCallsRefreshed)
  const scopeKey = profileScopeKey(profile)
  // A revisit within the TTL paints its counts (and the order they rank) in the first frame.
  const [reading, setReading] = useState<{ scope: string; calls?: Record<string, number> | null }>(
    () => ({ scope: scopeKey, calls: freshToolCalls(scopeKey) })
  )

  useEffect(() => {
    if (!enabled) {return}
    let cancelled = false

    loadToolCalls(scopeKey, profile)
      .then(value => !cancelled && setReading({ scope: scopeKey, calls: value }))
      .catch(() => !cancelled && setReading({ scope: scopeKey }))

    return () => void (cancelled = true)
  }, [enabled, profile, refreshed, scopeKey])

  return reading.scope === scopeKey ? reading.calls : null
}
