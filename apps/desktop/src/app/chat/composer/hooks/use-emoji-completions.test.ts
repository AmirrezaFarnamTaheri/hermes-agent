import { afterEach, expect, test, vi } from 'vitest'

import { useEmojiCompletions } from './use-emoji-completions'

vi.mock('react', () => ({ useCallback: (fn: unknown) => fn }))
vi.mock('./use-live-completion-adapter', () => ({ useLiveCompletionAdapter: (options: unknown) => options }))

afterEach(() => {
  vi.unstubAllGlobals()
})

test('recovers after a failed load and prefers prefix matches over a full set of loose hits', async () => {
  const data = Array.from({ length: 10 }, (_, i) => ({ emoji: String(i), hexcode: String(i), label: 'a match' }))
  const codes = Object.fromEntries(data.map((item, i) => [item.hexcode, i === 9 ? 'match' : 'other']))
  const fetch = vi.fn()
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(Response.json(codes))
    .mockResolvedValueOnce(Response.json(data))
    .mockResolvedValueOnce(Response.json(codes))
  vi.stubGlobal('fetch', fetch)
  const { fetcher } = useEmojiCompletions() as unknown as {
    fetcher: (query: string) => Promise<{ items: { text: string }[] }>
  }

  await expect(fetcher('match')).rejects.toThrow('offline')
  const result = await fetcher('match')
  expect(result.items.map(item => item.text)).toEqual(['9', '0', '1', '2', '3', '4', '5', '6'])
  await fetcher('ma')
  expect(fetch).toHaveBeenCalledTimes(4)
})
