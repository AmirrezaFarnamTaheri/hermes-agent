import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { Textarea } from '@/components/ui/textarea'
import type { CronJob } from '@/hermes'

interface WorkflowProps {
  jobs: CronJob[]
  prompt: string
  apply: (prompt: string) => void
}

export function workflowSteps(prompt: string) {
  const blocks = prompt.split(/\n\n(?=\d+\. )/)
  return blocks.every((block, index) => block.startsWith(`${index + 1}. `))
    ? blocks.map(block => block.replace(/^\d+\. /, ''))
    : [prompt]
}

export function WorkflowReview({ jobs, prompt, apply }: WorkflowProps) {
  const [steps, setSteps] = useState<string[] | null>(null)
  const [original, setOriginal] = useState('')
  const preview = steps?.map((text, index) => `${index + 1}. ${text.trim()}`).join('\n\n')

  function start(value: string) {
    setOriginal(prompt)
    setSteps(workflowSteps(value))
  }

  return (
    <>
      <Button onClick={() => start(prompt)} size="inline" type="button" variant="textStrong">
        Edit as steps
      </Button>
      {steps && (
        <Dialog onOpenChange={open => { if (!open) { setSteps(null) } }} open>
          <DialogContent className="max-h-[80vh] overflow-y-auto">
            <DialogTitle>Review instructions</DialogTitle>
            <DialogDescription>Only the instructions change. Applying them does not run or save this routine.</DialogDescription>
            {jobs.length > 0 && (
              <select aria-label="Reuse instructions" onChange={event => {
                const job = jobs.find(row => row.id === event.target.value)
                if (job?.prompt) { start(job.prompt) }
              }} value="">
                <option disabled value="">Use steps from…</option>
                {jobs.map(job => <option key={job.id} value={job.id}>{job.name || job.id}</option>)}
              </select>
            )}
            {steps.map((text, index) => (
              <div className="flex items-center gap-2" key={index}>
                <Textarea aria-label={`Step ${index + 1}`} onChange={event => {
                  const value = event.target.value
                  setSteps(steps.map((item, i) => i === index ? value : item))
                }} value={text} />
                <Button aria-label={`Remove step ${index + 1}`} disabled={steps.length === 1}
                  onClick={() => setSteps(steps.filter((_, i) => i !== index))} type="button" variant="ghost">Remove</Button>
              </div>
            ))}
            <Button onClick={() => setSteps([...steps, ''])} type="button" variant="secondary">Add step</Button>
            <pre className="whitespace-pre-wrap break-all">{preview}</pre>
            {original !== prompt && <p role="alert">Instructions changed. Reopen the editor.</p>}
            <Button disabled={original !== prompt || steps.some(text => !text.trim())}
              onClick={() => { if (preview) { apply(preview); setSteps(null) } }} type="button">Apply to draft</Button>
          </DialogContent>
        </Dialog>
      )}
    </>
  )
}
