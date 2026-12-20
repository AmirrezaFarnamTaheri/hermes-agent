import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'

import { getAuxiliaryModels, setModelAssignment } from '@/hermes'
import { cachedDeclaredEffortLevels } from '@/lib/model-options'
import { requestOneShot } from '@/lib/oneshot'

import { PlanDialog } from './plan-dialog'

vi.mock('@/hermes', () => ({
  profileScopeKey: String,
  getAuxiliaryModels: vi.fn(async () => ({ tasks: [{ task: 'planner', provider: 'auto', model: '' }] })),
  setModelAssignment: vi.fn()
}))
vi.mock('@/lib/model-options', () => ({ cachedDeclaredEffortLevels: vi.fn() }))
vi.mock('@/lib/oneshot', () => ({ requestOneShot: vi.fn(async () => 'Verify the change') }))
vi.mock('./model-pill', () => ({ ModelPill: () => null }))
vi.mock('./reasoning-pill', () => ({ ReasoningPill: () => null }))

it('routes planning to the selected profile and waits for review before handing off', async () => {
  const insert = vi.fn()
  const model = {
    provider: 'worker',
    model: 'fast',
    canSwitch: true,
    quickModels: [{ provider: 'other', providerName: 'Other', model: 'deep' }]
  }
  render(
    <QueryClientProvider client={new QueryClient()}>
      <PlanDialog draft="Fix the bug" model={model} onClose={vi.fn()} onInsert={insert} profile="dev" sessionId="s" />
    </QueryClientProvider>
  )
  const select = screen.getByLabelText('Planner model') as HTMLSelectElement
  await waitFor(() => expect(select.disabled).toBe(false))
  fireEvent.change(select, { target: { value: select.options[1].value } })
  fireEvent.change(screen.getByLabelText('Planner effort'), { target: { value: 'high' } })
  fireEvent.click(screen.getByLabelText(/Save as profile default/))
  vi.mocked(getAuxiliaryModels).mockResolvedValueOnce({
    tasks: [{ task: 'planner', provider: 'other', model: 'deep', reasoning_effort: 'high' }]
  } as Awaited<ReturnType<typeof getAuxiliaryModels>>)
  fireEvent.click(screen.getByText('Save planner and generate'))
  const accept = await screen.findByText('Insert plan')
  expect(setModelAssignment).toHaveBeenCalledWith(
    { scope: 'auxiliary', task: 'planner', provider: 'other', model: 'deep', reasoning_effort: 'high' },
    'dev'
  )
  expect(requestOneShot).toHaveBeenCalledWith(
    expect.objectContaining({ sessionId: 's', task: 'planner', input: 'Fix the bug' })
  )
  expect(insert).not.toHaveBeenCalled()
  const editor = screen.getByLabelText('Execution plan')
  fireEvent.change(editor, { target: { value: '' } })
  expect(screen.getByLabelText('Execution plan')).toBe(editor)
  expect((accept as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(editor, { target: { value: 'Run the regression tests' } })
  fireEvent.click(accept)
  expect(insert).toHaveBeenCalledWith(expect.stringContaining('Run the regression tests'))
})

it('does not claim a save or send a draft when the planner readback disagrees', async () => {
  vi.clearAllMocks()
  render(
    <QueryClientProvider client={new QueryClient()}>
      <PlanDialog draft="Review" model={{ provider: 'worker', model: 'fast', canSwitch: true,
        quickModels: [{ provider: 'other', providerName: 'Other', model: 'deep' }] }}
        onClose={vi.fn()} onInsert={vi.fn()} profile="dev" sessionId="s" />
    </QueryClientProvider>
  )
  const select = screen.getByLabelText('Planner model') as HTMLSelectElement
  await waitFor(() => expect(select.disabled).toBe(false))
  fireEvent.change(select, { target: { value: select.options[1].value } })
  fireEvent.click(screen.getByLabelText(/Save as profile default/))
  fireEvent.click(screen.getByText('Save planner and generate'))
  await screen.findByText(/Couldn’t generate a plan/)
  expect(screen.queryByText(/settings were saved/)).toBeNull()
  expect(requestOneShot).not.toHaveBeenCalled()
})

it('hides the old draft and disables handoff when the profile changes', () => {
  const client = new QueryClient()
  const view = (profile: string) => (
    <QueryClientProvider client={client}>
      <PlanDialog
        draft="Private task"
        model={{ provider: 'worker', model: 'fast', canSwitch: true, quickModels: [] }}
        onClose={vi.fn()}
        onInsert={vi.fn()}
        profile={profile}
        sessionId="same-id"
      />
    </QueryClientProvider>
  )
  const { rerender } = render(view('first'))
  expect(screen.getByText('Private task')).toBeTruthy()
  rerender(view('second'))
  expect(screen.queryByText('Private task')).toBeNull()
  expect(screen.getByText('Chat or profile changed')).toBeTruthy()
  expect(screen.queryByText('Generate plan')).toBeNull()
})

it('plans on a temporary route without saving any profile changes', async () => {
  vi.clearAllMocks()
  const model = {
    provider: 'worker',
    model: 'fast',
    canSwitch: true,
    quickModels: [{ provider: 'other', providerName: 'Other', model: 'deep' }]
  }
  render(
    <QueryClientProvider client={new QueryClient()}>
      <PlanDialog draft="Fix the bug" model={model} onClose={vi.fn()} onInsert={vi.fn()} profile="dev" sessionId="s" />
    </QueryClientProvider>
  )
  const select = screen.getByLabelText('Planner model') as HTMLSelectElement
  await waitFor(() => expect(select.disabled).toBe(false))
  fireEvent.change(select, { target: { value: select.options[1].value } })
  fireEvent.click(screen.getByText('Generate plan'))
  await screen.findByLabelText('Execution plan')
  expect(setModelAssignment).not.toHaveBeenCalled()
  expect(requestOneShot).toHaveBeenCalledWith(
    expect.objectContaining({ template: 'temporary_plan', variables: expect.objectContaining({ model: 'deep' }) })
  )
})

it('keeps an effort-only choice temporary on a named planner', async () => {
  vi.clearAllMocks()
  vi.mocked(getAuxiliaryModels).mockResolvedValueOnce({
    tasks: [{ task: 'planner', provider: 'worker', model: 'deep' }]
  } as Awaited<ReturnType<typeof getAuxiliaryModels>>)
  render(
    <QueryClientProvider client={new QueryClient()}>
      <PlanDialog draft="Review" model={{ provider: 'worker', model: 'fast', canSwitch: true, quickModels: [] }}
        onClose={vi.fn()} onInsert={vi.fn()} profile="dev" sessionId="s" />
    </QueryClientProvider>
  )
  const effort = screen.getByLabelText('Planner effort') as HTMLSelectElement
  await waitFor(() => expect(effort.disabled).toBe(false))
  fireEvent.change(effort, { target: { value: 'high' } })
  fireEvent.click(screen.getByText('Generate plan'))
  await screen.findByLabelText('Execution plan')
  expect(setModelAssignment).not.toHaveBeenCalled()
  expect(requestOneShot).toHaveBeenCalledWith(expect.objectContaining({
    variables: expect.objectContaining({ provider: 'worker', model: 'deep', effort: 'high' })
  }))
})

it('filters unsupported effort and does not send the draft if closed during a save', async () => {
  vi.clearAllMocks()
  vi.mocked(cachedDeclaredEffortLevels).mockReturnValue(['low'])
  let finish!: () => void
  const pending = new Promise<void>(resolve => { finish = resolve })
  vi.mocked(setModelAssignment).mockImplementationOnce(async () => {
    await pending
    return {} as Awaited<ReturnType<typeof setModelAssignment>>
  })
  const { unmount } = render(
    <QueryClientProvider client={new QueryClient()}>
      <PlanDialog draft="Review" model={{ provider: 'worker', model: 'fast', canSwitch: true,
        quickModels: [{ provider: 'other', providerName: 'Other', model: 'deep' }] }}
        onClose={vi.fn()} onInsert={vi.fn()} profile="dev" sessionId="s" />
    </QueryClientProvider>
  )
  const select = screen.getByLabelText('Planner model') as HTMLSelectElement
  await waitFor(() => expect(select.disabled).toBe(false))
  fireEvent.change(select, { target: { value: select.options[1].value } })
  expect(screen.queryByRole('option', { name: 'high' })).toBeNull()
  fireEvent.click(screen.getByLabelText(/Save as profile default/))
  fireEvent.click(screen.getByText('Save planner and generate'))
  expect(setModelAssignment).toHaveBeenCalledOnce()
  unmount()
  finish()
  await pending
  expect(requestOneShot).not.toHaveBeenCalled()
  vi.mocked(cachedDeclaredEffortLevels).mockReset()
})
