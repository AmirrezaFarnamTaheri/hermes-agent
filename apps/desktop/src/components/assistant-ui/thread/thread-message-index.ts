// Shared position lookups over `s.thread.messages`, built once per array.
//
// Every mounted message row re-runs its `useAuiState` selectors on each thread
// notify — one per streamed chunk. A selector that scans the transcript to find
// its own row therefore costs mounted-rows x transcript-length per chunk, which
// is how streaming into a long chat got slower with every settled turn
// (#126486). The runtime publishes one messages array per notify, so keying on
// its identity lets every row in that notify share a single O(n) pass.

type Row = { readonly id: string; readonly role: string }

interface ThreadIndex {
  positions: Map<string, number>
  userOrdinals: Map<string, number>
  latestUserId: string | null
}

const cache = new WeakMap<readonly Row[], ThreadIndex>()

function threadIndex(messages: readonly Row[]): ThreadIndex {
  const cached = cache.get(messages)

  if (cached) {
    return cached
  }

  const positions = new Map<string, number>()
  const userOrdinals = new Map<string, number>()
  let latestUserId: string | null = null

  for (let i = 0; i < messages.length; i++) {
    const { id, role } = messages[i]
    positions.set(id, i)

    if (role === 'user') {
      latestUserId = id
      if (!userOrdinals.has(id)) {
        userOrdinals.set(id, userOrdinals.size)
      }
    }
  }

  const index = { positions, userOrdinals, latestUserId }
  cache.set(messages, index)

  return index
}

/** Index of the LAST row with `id`, or -1. */
export function threadMessageIndex(messages: readonly Row[], id: string): number {
  return threadIndex(messages).positions.get(id) ?? -1
}

/** Position of `id` among the user rows (first occurrence), or null. */
export function threadUserOrdinal(messages: readonly Row[], id: string): null | number {
  return threadIndex(messages).userOrdinals.get(id) ?? null
}

export function latestThreadUserId(messages: readonly Row[]): string | null {
  return threadIndex(messages).latestUserId
}
