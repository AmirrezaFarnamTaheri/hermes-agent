import './account-panel.css'

import { useCallback, useEffect, useRef, useState } from 'react'

interface Account {
  active: boolean
  can_undo: boolean
  preferred_id: string | null
  checked_at: number | null
  cooldown_until: number | null
  expires_at: number | null
  id: string
  label: string
  model_cooldowns: Record<string, number>
  plan: string | null
  preferred: boolean
  provider: string
  stale: boolean
  state: string
  windows: { label: string; reset_at: number | null; scope: string; used_percent: number }[]
}

export interface AccountRequest {
  action: 'list' | 'refresh' | 'switch' | 'undo' | 'clear'
  provider?: string
  account_id?: string
  expected_id?: string | null
}

export interface AccountResponse {
  accounts?: Account[]
  history?: { provider: string; action: string; at: number }[]
  message?: string
  refresh_started?: boolean
  verified?: boolean
}

interface Props {
  request: (body: AccountRequest) => Promise<AccountResponse>
}

function when(seconds: number) {
  return new Date(seconds * 1000).toLocaleString()
}

function AccountDetails({ row }: { row: Account }) {
  return (
    <div className="account-health-details">
      {row.windows.map((item, index) => (
        <div key={item.label + index}>
          <div className="account-health-line">
            <span>{item.label} · {item.scope}</span>
            <strong>{Math.round(item.used_percent)}% used</strong>
          </div>
          <progress aria-label={item.label + ' used'} max={100} value={item.used_percent} />
          {item.reset_at && <small>Resets {when(item.reset_at)}</small>}
        </div>
      ))}
      {!row.windows.length && <span>Quota unavailable</span>}
      {row.cooldown_until && <span>Limited until {when(row.cooldown_until)}</span>}
      {Object.entries(row.model_cooldowns).map(([name, until]) => (
        <span key={name}>{name} limited until {when(until)}</span>
      ))}
      {row.expires_at && <small>Credential expiry · {when(row.expires_at)}</small>}
      {row.checked_at && <small>{row.stale ? 'Stale reading' : 'Checked'} · {when(row.checked_at)}</small>}
    </div>
  )
}

export function AccountPanel({ request }: Props) {
  const [history, setHistory] = useState<AccountResponse['history']>()
  const [accounts, setAccounts] = useState<Account[]>()
  const [busy, setBusy] = useState(true)
  const [notice, setNotice] = useState('')
  const [confirm, setConfirm] = useState<Account>()
  const sequence = useRef(0)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  const perform = useCallback(async function execute(body: AccountRequest, polls = 0) {
    clearTimeout(timer.current)
    const token = ++sequence.current
    setBusy(true)
    setConfirm(undefined)
    try {
      let result = await request(body)
      if (token !== sequence.current) {return}
      if (body.action === 'switch' || body.action === 'undo' || body.action === 'clear') {
        if (!result.verified) {throw new Error('Unconfirmed preference')}
        setNotice(result.message ?? 'Preference saved locally.')
        result = await request({ action: 'list' })
        if (token !== sequence.current) {return}
      } else if (body.action === 'refresh') {
        setNotice(result.refresh_started ? 'Checking supported accounts…' : 'Showing available readings.')
      } else if (!polls) {
        setNotice('')
      }
      if (!Array.isArray(result.accounts)) {throw new Error('Missing inventory')}
      setHistory(result.history)
      setAccounts(result.accounts)
      if (polls > 0 && (body.action === 'list' || result.refresh_started)) {
        timer.current = setTimeout(() => void execute({ action: 'list' }, polls - 1), 3000)
      }
    } catch {
      if (token === sequence.current) {
        setHistory(undefined)
        setAccounts(undefined)
        setNotice('Account status could not be confirmed. Reload before making changes.')
      }
    } finally {
      if (token === sequence.current) {setBusy(false)}
    }
  }, [request])

  const cancel = useCallback(() => {
    sequence.current++
    clearTimeout(timer.current)
  }, [])

  useEffect(() => {
    void perform({ action: 'list' })
    return cancel
  }, [perform, cancel])

  function change(row: Account) {
    void perform({
      action: row.preferred ? (row.can_undo ? 'undo' : 'clear') : 'switch',
      account_id: row.preferred ? undefined : row.id,
      expected_id: row.preferred_id,
      provider: row.provider
    })
  }

  return (
    <section aria-label="Account health" className="account-health">
      <div className="account-health-line">
        <strong>Account health</strong>
        <button disabled={busy} onClick={() => void perform(accounts ? { action: 'refresh' } : { action: 'list' }, accounts ? 4 : 0)} type="button">
          {busy ? 'Checking…' : accounts ? 'Refresh usage' : 'Reload'}
        </button>
      </div>
      <p role="status">{notice}</p>
      {accounts?.length === 0 && <p>No pooled accounts in this profile.</p>}
      {!!accounts?.length && <p>Preferences apply to future selections. Current sessions keep their credentials.</p>}
      <div className="account-health-grid">
        {accounts?.map(row => (
          <article key={row.provider + row.id}>
            <small>{row.provider}{row.plan && ' · ' + row.plan}</small>
            <div className="account-health-line">
              <strong>{row.label}</strong>
              <span>{row.state === 'unknown' ? 'Usage unknown' : row.state}</span>
            </div>
            {row.preferred && <strong>{row.active ? 'Preferred' : 'Preference unavailable'}</strong>}
            <AccountDetails row={row} />
            {confirm === row ? (
              <div>
                <p>{row.preferred ? (row.can_undo ? 'Restore the previous preference?' : 'Return to automatic selection?') : 'Prefer this account when eligible?'}</p>
                <div className="account-health-line">
                  <button aria-label={'Confirm preference for ' + row.label} disabled={busy} onClick={() => change(row)} type="button">Confirm</button>
                  <button onClick={() => setConfirm(undefined)} type="button">Cancel</button>
                </div>
              </div>
            ) : (
              <button aria-label={(row.preferred ? (row.can_undo ? 'Undo preference for ' : 'Clear preference for ') : 'Prefer ') + row.label} disabled={busy || (!row.preferred && !['ready', 'unknown'].includes(row.state))}
                onClick={() => { clearTimeout(timer.current); setNotice(''); setConfirm(row) }} type="button">
                {row.preferred ? (row.can_undo ? 'Undo preference' : 'Clear preference') : 'Prefer account'}
              </button>
            )}
          </article>
        ))}
      </div>
      {!!history?.length && (
        <details>
          <summary>Recent preference changes</summary>
          {history.map((event, index) => (
            <div className="account-health-line" key={event.at + '-' + index}>
              <span>{event.provider} · {event.action}</span>
              <small>{when(event.at)}</small>
            </div>
          ))}
        </details>
      )}
    </section>
  )
}
