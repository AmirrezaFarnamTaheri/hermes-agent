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
    { name: 'terminal', outcome: 'Result received', seconds: 3 },
    { name: 'terminal', outcome: 'Error', seconds: null },
    { name: 'terminal', outcome: 'Unconfirmed', seconds: null }
  ])
})
