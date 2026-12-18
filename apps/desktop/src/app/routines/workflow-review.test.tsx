import { expect, it } from 'vitest'

import { workflowSteps } from './workflow-review'

it('accepts web workflow steps while preserving unrecognized lists intact', () => {
  expect(workflowSteps('1. Inspect\nnotes\n\n2. Test')).toEqual(['Inspect\nnotes', 'Test'])
  const raw = 'Intro\n\n2. Not a workflow'
  expect(workflowSteps(raw)).toEqual([raw])
})
