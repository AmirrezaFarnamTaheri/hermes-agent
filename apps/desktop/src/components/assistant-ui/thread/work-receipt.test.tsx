import { expect, it } from 'vitest'

import { workReceipt } from './work-receipt'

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
