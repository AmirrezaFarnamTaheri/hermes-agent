import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'

import { WorkReceipt, workReceipt } from './work-receipt'

it('counts parallel time once and excludes gaps and incomplete timings', () => {
  const call = { type: 'tool-call', toolName: 'terminal' }
  render(<WorkReceipt parts={[
    { ...call, timestamp: 5, completedAt: 9 },
    { ...call, timestamp: 1, completedAt: 6 },
    { ...call, timestamp: 2, completedAt: 3 },
    { ...call, timestamp: 12, completedAt: 14 },
    { ...call, timestamp: 16 }
  ]} />)
  fireEvent.change(screen.getByLabelText('Tool activity view'), { target: { value: 'timeline' } })
  expect(screen.getByText(/10.0s in tools · 4 of 5 timed/)).toBeTruthy()
})

it('merges updates without equating a missing result with success', () => {
  const call = { type: 'tool-call', toolName: 'terminal', timestamp: 5 }
  expect(workReceipt([
    { ...call, toolCallId: 'a' },
    { ...call, toolCallId: 'a', completedAt: 8, result: 'ok' },
    { ...call, completedAt: 4, isError: true },
    call
  ])).toEqual([
    { evidence: null, group: 'Commands and checks', name: 'terminal', outcome: 'Result received', seconds: 3 },
    { evidence: null, group: 'Commands and checks', name: 'terminal', outcome: 'Error', seconds: null },
    { evidence: null, group: 'Commands and checks', name: 'terminal', outcome: 'Unconfirmed', seconds: null }
  ])
})

it('keeps command exit evidence separate from external outcomes and hides raw arguments', () => {
  const rows = workReceipt([
    { type: 'tool-call', toolName: 'terminal', args: { command: 'secret' }, result: '{"exit_code":2}', durationS: 1.5 },
    { type: 'tool-call', toolName: 'connectors__github__merge', result: { success: false } },
    { type: 'tool-call', toolName: 'send_message', result: null },
    { type: 'tool-call', toolName: 'terminal', result: { exit_code: 0 } }
  ])
  expect(rows[0]).toMatchObject({ evidence: 'Exit 2', outcome: 'Error', seconds: 1.5 })
  expect(rows[1]).toMatchObject({ group: 'External actions', outcome: 'Error' })
  expect(rows[2]).toMatchObject({ group: 'External actions', outcome: 'Unconfirmed' })
  expect(rows[3]).toMatchObject({ evidence: 'Exit 0', outcome: 'Result received' })
  expect(JSON.stringify(rows)).not.toContain('secret')
})

it('uses diff evidence only for completed file calls, merging the argument and result events', () => {
  const edit = { type: 'tool-call', toolName: 'write_file', args: { path: 'a.ts' }, timestamp: 2 }
  const rows = workReceipt([
    { ...edit, toolCallId: 'w' },
    { type: 'tool-call', toolName: 'write_file', toolCallId: 'w', completedAt: 4, result: { diff: '-old\n+new' } },
    edit
  ])
  expect(rows[0]).toMatchObject({ group: 'Files', evidence: 'a.ts (+1 −1)', seconds: 2 })
  expect(rows[1]).toMatchObject({ evidence: null, outcome: 'Unconfirmed' })
})

it('filters unresolved actions and keeps call order without offering replay', () => {
  render(<WorkReceipt parts={[
    { type: 'tool-call', toolName: 'terminal', result: { exit_code: 0 }, durationS: 4 },
    { type: 'tool-call', toolName: 'send_message', durationS: 2 }
  ]} />)
  fireEvent.click(screen.getByText(/Tool activity/))
  const view = screen.getByLabelText('Tool activity view')
  fireEvent.change(view, { target: { value: 'timeline' } })
  const calls = screen.getAllByRole('listitem')
  expect(calls[0].textContent).toContain('terminal')
  expect(calls[1].textContent).toContain('send_message')
  fireEvent.change(view, { target: { value: 'review' } })
  expect(screen.getAllByRole('listitem')).toHaveLength(1)
  expect(screen.getByText('send_message')).toBeTruthy()
  expect(screen.queryByRole('button', { name: /retry|resend/i })).toBeNull()
})
