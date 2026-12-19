import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it } from 'vitest'

import type { HermesApiRequest } from '@/global'
import { queryClient } from '@/lib/query-client'
import type { ToolsetInfo } from '@/types/hermes'

import { AgentToolsets } from './agent-toolsets'

const toolset: ToolsetInfo = {
  name: 'web',
  label: 'Web Search',
  description: 'Search the web and read pages',
  enabled: true,
  configured: true,
  tools: ['web_search', 'web_extract']
}

beforeEach(() => {
  queryClient.clear()
  window.hermesDesktop = {
    ...window.hermesDesktop,
    // The toolset's own settings panel loads its provider matrix; an empty one is enough here.
    api: async (_request: HermesApiRequest) => ({})
  } as typeof window.hermesDesktop
})

afterEach(cleanup)

it('an expanded toolset row shows its name, description and each tool once', async () => {
  render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <AgentToolsets onQueryChange={() => {}} profile="work" query="" toolsets={[toolset]} />
      </QueryClientProvider>
    </MemoryRouter>
  )

  fireEvent.click(screen.getByRole('button', { expanded: false, name: /^Web Search:/ }))
  await screen.findByRole('button', { expanded: true, name: /^Web Search:/ })

  for (const text of ['Web Search', 'Search the web and read pages', 'web_search', 'web_extract']) {
    expect(screen.getAllByText(text)).toHaveLength(1)
  }
})

it('distinguishes an unavailable scan from a recorded empty window', async () => {
  const view = (profile: string) => (
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <AgentToolsets key={profile} onQueryChange={() => {}} profile={profile} query="" toolsets={[toolset]} />
      </QueryClientProvider>
    </MemoryRouter>
  )
  const { rerender } = render(view('offline'))
  const unused = () => fireEvent.change(screen.getByLabelText('Filter toolsets'), { target: { value: 'unused' } })
  unused()
  await screen.findByText('Usage unavailable')
  expect(screen.queryByText('Web Search')).toBeNull()
  window.hermesDesktop = {
    ...window.hermesDesktop,
    api: async (_request: HermesApiRequest) => ({ tools: [] })
  } as typeof window.hermesDesktop
  rerender(view('empty'))
  unused()
  await screen.findByText('Web Search')
})
