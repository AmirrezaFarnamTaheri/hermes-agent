import { AccountPanel, type AccountRequest, type AccountResponse } from '@hermes/shared/account-panel'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

afterEach(cleanup)

it('distinguishes matching names and saves more than two executor accounts by ID', async () => {
  const base = inventory(false).accounts![0]!
  const accounts = ['alpha1', 'bravo2', 'charl3', 'delta4'].map(id => ({ ...base, id }))
  const result = { accounts, strategies: { random: 'Random' },
    routing: { 'openai-codex': { provider: { ids: [], strategy: 'random' } } } }
  const request = vi.fn(async (_body: AccountRequest) => result)
  render(<AccountPanel request={request} />)
  fireEvent.click(await screen.findByText('Rotation and load balancing'))
  fireEvent.change(screen.getByLabelText('Apply to'), { target: { value: 'executor' } })
  for (const id of ['bravo2', 'charl3', 'delta4']) {
    fireEvent.click(screen.getByRole('checkbox', { name: new RegExp(id) }))
  }
  fireEvent.click(screen.getByText('Save routing'))
  expect(request).toHaveBeenLastCalledWith(expect.objectContaining({
    action: 'routing', role: 'executor', ids: ['bravo2', 'charl3', 'delta4']
  }))
  await screen.findByText(/Routing saved/)
})

function inventory(preferred: boolean): AccountResponse {
  return {
    accounts: [{
      active: preferred, can_undo: preferred, checked_at: 1700000000, cooldown_until: null,
      expires_at: null, id: 'target', label: 'Research', model_cooldowns: {}, plan: 'Pro',
      preferred, preferred_id: preferred ? 'target' : null, provider: 'openai-codex',
      stale: true, state: 'ready', performance: { ewma_ttft_ms: 324.6, ewma_tps: 23.41 },
      windows: [{ label: 'Weekly', reset_at: null, scope: 'account', used_percent: 36 }]
    }]
  }
}

it('confirms preferences against the last observed value and reads back after undo', async () => {
  let preferred = false
  const request = vi.fn(async (body: AccountRequest) => {
    if (body.action === 'list') {
      return inventory(preferred)
    }
    preferred = body.action === 'switch'
    return { verified: true, message: 'Saved locally' }
  })
  render(<AccountPanel request={request} />)
  expect(await screen.findByText('36% used')).toBeTruthy()
  expect(screen.getByText(/First token 325 ms · 23.4 tokens/)).toBeTruthy()
  expect(screen.getByText(/Stale reading/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Prefer Research' }))
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('Confirm'))
  await screen.findByText('Undo preference')
  expect(request).toHaveBeenCalledWith({ action: 'switch', account_id: 'target', expected_id: null, provider: 'openai-codex' })
  fireEvent.click(screen.getByText('Undo preference'))
  fireEvent.click(screen.getByText('Confirm'))
  await waitFor(() => expect(screen.getByText('Prefer account')).toBeTruthy())
  expect(request).toHaveBeenCalledWith({ action: 'undo', expected_id: 'target', provider: 'openai-codex' })
})

it('allows clearing a preference independently of undo and restores focus on Escape', async () => {
  const request = vi.fn(async (body: AccountRequest) =>
    body.action === 'list' ? inventory(true) : { verified: true })
  render(<AccountPanel request={request} />)
  const clear = await screen.findByText('Clear preference')
  fireEvent.click(clear)
  const cancel = screen.getByText('Cancel')
  expect(cancel.ownerDocument.activeElement).toBe(cancel)
  fireEvent.keyDown(cancel, { key: 'Escape' })
  expect(clear.ownerDocument.activeElement).toBe(clear)
  expect(request).toHaveBeenCalledTimes(1)
  fireEvent.click(clear)
  fireEvent.click(screen.getByText('Confirm'))
  await waitFor(() => expect(request).toHaveBeenCalledWith({
    action: 'clear', provider: 'openai-codex', expected_id: 'target'
  }))
})

it('offers undo after clearing and confirms against automatic routing', async () => {
  const cleared = inventory(false)
  cleared.accounts![0]!.can_undo = true
  const request = vi.fn(async (body: AccountRequest) =>
    body.action === 'list' ? cleared : { verified: true })
  render(<AccountPanel request={request} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Undo preference for Research' }))
  fireEvent.click(screen.getByText('Confirm'))
  await waitFor(() => expect(request).toHaveBeenCalledWith({
    action: 'undo', provider: 'openai-codex', expected_id: null
  }))
})

it('drops pending confirmation on profile change and hides stale data on failed reads', async () => {
  const request = vi.fn(async () => inventory(false))
  const other = vi.fn(async () => { throw new Error('private data') })
  const { rerender } = render(<AccountPanel key="a" request={request} />)
  fireEvent.click(await screen.findByText('Prefer account'))
  rerender(<AccountPanel key="b" request={other} />)
  await screen.findByText(/could not be confirmed/)
  expect(screen.queryByText('Confirm')).toBeNull()
  expect(screen.queryByText('Research')).toBeNull()
  expect(screen.queryByText('private data')).toBeNull()
  expect(request).toHaveBeenCalledTimes(1)
})

it('uses advertised strategies and scopes a saved selection to the planner', async () => {
  const result = { ...inventory(false), strategies: { least_inflight: 'Lowest load' },
    routing: { 'openai-codex': { provider: { ids: [], strategy: 'least_inflight' } } } }
  const request = vi.fn(async (_body: AccountRequest) => result)
  render(<AccountPanel request={request} />)
  fireEvent.click(await screen.findByText(/Rotation and load balancing/))
  fireEvent.change(screen.getByLabelText('Apply to'), { target: { value: 'planner' } })
  fireEvent.change(screen.getByLabelText('Strategy'), { target: { value: 'least_inflight' } })
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByText('Save routing'))
  expect(request).toHaveBeenLastCalledWith({ action: 'routing', provider: 'openai-codex',
    ids: ['target'], role: 'planner', strategy: 'least_inflight', expected_policy: null })
  await screen.findByText(/Routing saved/)
})

it('surfaces broken routes before expansion and repairs only the missing selection', async () => {
  const planner = { ids: ['removed', 'target'], strategy: 'fill_first' }
  const result = { ...inventory(false), strategies: { fill_first: 'First available' },
    routing: { 'openai-codex': { planner } } }
  const request = vi.fn(async (_body: AccountRequest) => result)
  render(<AccountPanel request={request} />)
  expect((await screen.findByRole('alert')).textContent).toContain('Planner')
  fireEvent.click(screen.getByText('Rotation and load balancing'))
  fireEvent.click(screen.getByText('Remove unavailable accounts'))
  fireEvent.click(screen.getByText('Save routing'))
  expect(request).toHaveBeenLastCalledWith({ action: 'routing', provider: 'openai-codex',
    role: 'planner', strategy: 'fill_first', ids: ['target'], expected_policy: planner })
})

it('allows clearing a vanished preference against its last observed identity', async () => {
  const result = inventory(false)
  result.accounts![0]!.preferred_id = 'removed'
  const request = vi.fn(async (body: AccountRequest) => body.action === 'list' ? result : { verified: true })
  render(<AccountPanel request={request} />)
  await screen.findByText(/preferred account is missing/)
  fireEvent.click(screen.getByText('Clear preference'))
  fireEvent.click(screen.getByText('Confirm'))
  await waitFor(() => expect(request).toHaveBeenCalledWith({
    action: 'clear', provider: 'openai-codex', expected_id: 'removed'
  }))
})

it('keeps a provider edit scoped to the provider when a planner account disappears', async () => {
  const result = { ...inventory(false), strategies: { fill_first: 'First available', random: 'Random' },
    routing: { 'openai-codex': { provider: { ids: [], strategy: 'fill_first' },
      planner: { ids: ['target'], strategy: '' } } } }
  const request = vi.fn(async (body: AccountRequest) =>
    body.action === 'refresh' ? { ...result, accounts: [] } : result)
  render(<AccountPanel request={request} />)
  fireEvent.click(await screen.findByText('Rotation and load balancing'))
  fireEvent.change(screen.getByLabelText('Strategy'), { target: { value: 'random' } })
  fireEvent.click(screen.getByText('Refresh usage'))
  await screen.findByRole('alert')
  fireEvent.click(screen.getByText('Save routing'))
  expect(request).toHaveBeenLastCalledWith(expect.objectContaining({ action: 'routing', role: 'provider', strategy: 'random' }))
})

it('keeps unsaved limits after an error and groups the controls with their provider', async () => {
  const request = async (body: AccountRequest) => {
    if (body.action === 'limits') {throw new Error('offline')}
    const result = inventory(false)
    return { ...result, strategies: { fill_first: "First available" }, accounts: result.accounts?.map(row => ({ ...row, weight: 1 })) }
  }
  render(<AccountPanel request={request} />)
  await screen.findByText('ChatGPT and Codex')
  fireEvent.click(screen.getByText('Weight and limits'))
  const weight = screen.getByLabelText('Weight') as HTMLInputElement
  fireEvent.change(weight, { target: { value: '4' } })
  fireEvent.click(screen.getByText('Save limits'))
  await screen.findByText(/could not be confirmed/)
  expect(screen.getByLabelText('Weight')).toBe(weight)
  expect(weight.value).toBe('4')
})
