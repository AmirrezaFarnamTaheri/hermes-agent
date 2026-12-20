import { useState } from 'react'

import { connectorToolName } from '@/lib/connector-tools'
import { isFileEditTool, isSilentTool } from '@/lib/tool-render-class'
import { toolResultRecord, type ToolResultSource } from '@/lib/tool-result-metadata'

import { deriveChangedFiles } from './changed-files'
import { finiteSeconds } from './turn-work-fold'

interface Call extends ToolResultSource {
  type: string
  toolName?: string
  toolCallId?: string
  timestamp?: number
  completedAt?: number
  isError?: boolean
  args?: unknown
  durationS?: number
}

function groupFor(name: string) {
  if (isFileEditTool(name)) {
    return 'Files'
  }
  if (name === 'terminal' || name === 'execute_code') {
    return 'Commands and checks'
  }
  return connectorToolName(name) || name === 'send_message' || name === 'connectors'
    ? 'External actions'
    : 'Other tools'
}

function receiptRow(call: Call) {
  const name = call.toolName ?? ''
  const group = groupFor(name)
  const start = finiteSeconds(call.timestamp)
  const end = finiteSeconds(call.completedAt)
  const result = toolResultRecord(call)
  const measured = finiteSeconds(call.durationS) ?? finiteSeconds(result.duration_s)
  const seconds = measured ?? (start !== undefined && end !== undefined && end >= start ? end - start : null)
  const code = group === 'Commands and checks' && Number.isInteger(result.exit_code) ? result.exit_code : null
  const error = call.isError || result.error || result.success === false || (code !== null && code !== 0)
  const outcome = error ? 'Error' : call.result == null ? 'Unconfirmed' : 'Result received'
  const file = group === 'Files' && outcome === 'Result received' ? deriveChangedFiles([call])[0] : undefined
  const evidence = file ? `${file.path} (+${file.added} −${file.removed})` : code !== null ? `Exit ${code}` : null

  return { evidence, group, name, outcome, seconds }
}

function uniqueCalls(parts: readonly Call[]) {
  const calls = new Map<string | number, Call>()
  for (const part of parts) {
    if (part.type === 'tool-call' && part.toolName && !isSilentTool(part.toolName)) {
      const key = part.toolCallId || calls.size
      calls.set(key, { ...calls.get(key), ...part })
    }
  }

  return Array.from(calls.values())
}

export function workReceipt(parts: readonly Call[]) {
  return uniqueCalls(parts).map(receiptRow)
}

function ToolTiming({ calls }: { calls: Call[] }) {
  const spans = calls.flatMap(call => {
    const start = finiteSeconds(call.timestamp)
    const end = finiteSeconds(call.completedAt)
    return start !== undefined && end !== undefined && end >= start ? [{ start, end }] : []
  }).sort((a, b) => a.start - b.start)
  if (!spans.length) {
    return <p>Start and finish times unavailable.</p>
  }
  let through = spans[0].start
  let elapsed = 0
  for (const { start, end } of spans) {
    elapsed += Math.max(0, end - Math.max(start, through))
    through = Math.max(through, end)
  }
  return <p className="py-1 tabular-nums">
    {elapsed.toFixed(1)}s in tools · {spans.length} of {calls.length} timed · Overlap counted once
  </p>
}

export function WorkReceipt({ parts }: { parts: readonly Call[] }) {
  const [view, setView] = useState('grouped')
  const calls = uniqueCalls(parts)
  const rows = calls.map(receiptRow)
  if (!rows.length) {
    return null
  }

  const uncertain = rows.filter(row => row.outcome === 'Unconfirmed').length
  const errors = rows.filter(row => row.outcome === 'Error').length
  const shown = view === 'review' ? rows.filter(row => row.outcome !== 'Result received') : rows
  const groups = view === 'grouped' ? [...new Set(rows.map(row => row.group))] : ['']
  const longest = Math.max(0, ...shown.map(row => row.seconds ?? 0))
  return (
    <details className="text-xs text-muted-foreground">
      <summary>Tool activity ({rows.length}){errors > 0 && ` · ${errors} errors`}{uncertain > 0 && ` · ${uncertain} unconfirmed`}</summary>
      <select aria-label="Tool activity view" onChange={event => setView(event.target.value)} value={view}>
        <option value="grouped">By type</option>
        <option value="timeline">In call order</option>
        <option value="review">Needs review ({errors + uncertain})</option>
      </select>
      {view === 'timeline' && <ToolTiming calls={calls} />}
      {view === 'review' && !shown.length && <p>No reported errors or missing results.</p>}
      <div className="max-h-48 overflow-auto">
        {groups.map(group => (
          <section key={group}>
            <strong>{group}</strong>
            <ol>
              {shown.filter(row => !group || row.group === group).map((row, index) => (
                <li className="flex items-baseline gap-2 py-1" key={index}>
                  <span className="min-w-0 flex-1 break-all">{row.name}{row.evidence && ` · ${row.evidence}`}</span>
                  {view === 'timeline' && row.seconds !== null && longest > 0 && (
                    <meter aria-label="Duration relative to longest call" max={longest} min={0} value={row.seconds} />
                  )}
                  <span>{row.outcome}</span>
                  {row.seconds !== null && <span className="tabular-nums">{row.seconds.toFixed(1)}s</span>}
                </li>
              ))}
            </ol>
          </section>
        ))}
      </div>
      {(uncertain > 0 || rows.some(row => row.group === 'External actions' && row.outcome === 'Error')) && <p>Check the destination before repeating an action. Its result may be missing from this chat.</p>}
    </details>
  )
}
