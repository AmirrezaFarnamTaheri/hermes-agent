import { isSilentTool } from '@/lib/tool-render-class'

import { finiteSeconds } from './turn-work-fold'

interface Call {
  type: string
  toolName?: string
  toolCallId?: string
  timestamp?: number
  completedAt?: number
  isError?: boolean
  result?: unknown
}

export function workReceipt(parts: readonly Call[]) {
  const calls = new Map<string | number, Call>()
  for (const part of parts) {
    if (part.type === 'tool-call' && part.toolName && !isSilentTool(part.toolName)) {
      calls.set(part.toolCallId || calls.size, part)
    }
  }

  return Array.from(calls.values(), call => {
    const start = finiteSeconds(call.timestamp)
    const end = finiteSeconds(call.completedAt)
    const seconds = start !== undefined && end !== undefined && end >= start ? end - start : null
    const outcome = call.isError ? 'Error' : call.result == null ? 'Unconfirmed' : 'Result received'
    return { name: call.toolName, outcome, seconds }
  })
}

export function WorkReceipt({ parts }: { parts: readonly Call[] }) {
  const rows = workReceipt(parts)
  if (!rows.length) {
    return null
  }

  const uncertain = rows.filter(row => row.outcome === 'Unconfirmed').length
  const errors = rows.filter(row => row.outcome === 'Error').length
  return (
    <details className="text-xs text-muted-foreground">
      <summary>Tool activity ({rows.length}){errors > 0 && ` · ${errors} errors`}{uncertain > 0 && ` · ${uncertain} unconfirmed`}</summary>
      <ol className="max-h-48 overflow-auto">
        {rows.map((row, index) => (
          <li className="flex items-baseline gap-2 py-1" key={index}>
            <span className="min-w-0 flex-1 truncate">{row.name}</span>
            <span>{row.outcome}</span>
            {row.seconds !== null && <span className="tabular-nums">{row.seconds.toFixed(1)}s</span>}
          </li>
        ))}
      </ol>
      {uncertain > 0 && <p>Check the destination before repeating an action. Its result may be missing from this chat.</p>}
    </details>
  )
}
