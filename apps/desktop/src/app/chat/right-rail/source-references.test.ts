import { expect, it } from 'vitest'

import { sourceReferences } from './source-references'

it('separates same-name declarations and tentative calls, ignoring substrings', () => {
  const source = 'def run():\n  run()\n\ndef run():\n  rerun()\n  return run'
  expect(sourceReferences(source, 'run').map(hit => [hit.line, hit.kind]))
    .toEqual([[1, 'Declaration'], [2, 'Possible call'], [4, 'Declaration'], [6, 'Reference']])
  expect(sourceReferences(source, '.*')).toEqual([])
  expect(sourceReferences('$x()\n$x2()', '$x')).toHaveLength(1)
})

it('bounds large previews and indicates overflow', () => {
  expect(sourceReferences('foo()\n'.repeat(10000), 'foo')).toHaveLength(101)
})
