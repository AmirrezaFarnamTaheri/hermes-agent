import './account-panel.css'

import { useCallback, useEffect, useRef, useState } from 'react'

interface Limits {
  performance?: { ewma_ttft_ms?: number, ewma_latency_ms?: number, ewma_tps?: number }
  weight?: number
  rpm_limit?: number | null
  tpm_limit?: number | null
  daily_budget_usd?: number | null
  quota_group?: string | null
}

interface Account extends Limits {
  removable_key?: boolean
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

type Role = 'provider' | 'planner' | 'executor'
interface Policy {
  strategy: string
  ids: string[]
}
type Routes = Partial<Record<Role, Policy>>

export interface AccountRequest extends Limits {
  role?: Role
  strategy?: string
  ids?: string[]
  action: 'list' | 'refresh' | 'switch' | 'undo' | 'clear' | 'routing' | 'limits' | 'remove_key'
  provider?: string
  account_id?: string
  expected_id?: string | null
}

export interface AccountResponse {
  strategies?: Record<string, string>
  routing?: Record<string, Routes>
  accounts?: Account[]
  history?: { provider: string; action: string; at: number }[]
  message?: string
  refresh_started?: boolean
  verified?: boolean
}

interface Props {
  providerId?: string
  request: (body: AccountRequest) => Promise<AccountResponse>
}

function when(seconds: number) {
  return new Date(seconds * 1000).toLocaleString()
}

function AccountPerformance({ row }: { row: Account }) {
  if (!row.performance || !Object.keys(row.performance).length) {return null}
  return (
  <p>Recent averages · {[
    row.performance.ewma_ttft_ms != null && `First token ${Math.round(row.performance.ewma_ttft_ms)} ms`,
    row.performance.ewma_latency_ms != null && `Response ${Math.round(row.performance.ewma_latency_ms)} ms`,
    row.performance.ewma_tps != null && `${row.performance.ewma_tps.toFixed(1)} tokens/s`
  ].filter(Boolean).join(' · ')}</p>
  )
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

interface RoutingProps {
  provider: string
  rows: Account[]
  routes: Routes
  strategies: Record<string, string>
  busy: boolean
  save: (request: AccountRequest) => void
}

function Routing({ provider, rows, routes, strategies, busy, save }: RoutingProps) {
  const [role, setRole] = useState<Role>('provider')
  const [draft, setDraft] = useState<Policy>()
  const { strategy, ids } = draft ?? routes[role] ?? { strategy: '', ids: [] }
  const missing = ids.some(id => !rows.some(row => row.id === id))
  const summary = (key: Role) => {
    const policy = routes[key]
    const names = policy?.ids.map(id => rows.find(row => row.id === id)?.label ?? 'Unavailable account')
    const method = policy?.strategy || routes.provider?.strategy || 'fill_first'
    return [names?.length ? names.join(', ') : 'All accounts', method.replaceAll('_', ' ')].join(' · ')
  }
  return (
    <details>
      <summary>{provider} · Rotation and load balancing</summary>
      <p>Planner · {summary('planner')}</p>
      <p>Executor · {summary('executor')}</p>
      <fieldset disabled={busy}>
        <label>Apply to{' '}
          <select onChange={event => {
            setRole(event.target.value as Role)
            setDraft(undefined)
          }} value={role}>
            <option value="provider">Provider default</option>
            <option value="planner">Planner</option>
            <option value="executor">Executor</option>
          </select>
        </label>{' '}
        <label>Strategy{' '}
          <select onChange={event => setDraft({ ids, strategy: event.target.value })} value={strategy}>
            {role !== 'provider' && <option value="">Provider default</option>}
            {Object.keys(strategies).map(key => <option key={key} value={key}>{key.replaceAll('_', ' ')}</option>)}
          </select>
        </label>
        <p>{strategies[strategy || routes.provider?.strategy || '']}</p>
        {role === 'provider' && rows.some(row => row.preferred) && <p>A preferred account takes priority over rotation.</p>}
        {role !== 'provider' && <>
          <p>Leave all unchecked to use the whole pool. Role choices override account preference.</p>
          {rows.map(row => <label key={row.id} style={{ display: 'block' }}>
            <input checked={ids.includes(row.id)} onChange={event => setDraft({
              strategy, ids: event.target.checked ? [...ids, row.id] : ids.filter(id => id !== row.id)
            })} type="checkbox" /> {row.label} · {row.state}
          </label>)}
          {missing && <p role="alert">A selected account changed. Reset and select again.</p>}
          <button onClick={() => setDraft({ strategy: '', ids: [] })} type="button">Reset to provider</button>
        </>}
        <button disabled={!draft || missing} onClick={() => save({ action: 'routing', provider, role, strategy, ids })}
          type="button">Save routing</button>
      </fieldset>
    </details>
  )
}

export function AccountPanel({ request, providerId }: Props) {
  const [history, setHistory] = useState<AccountResponse['history']>()
  const [routing, setRouting] = useState<AccountResponse>()
  const [accounts, setAccounts] = useState<Account[]>()
  const [busy, setBusy] = useState(true)
  const [notice, setNotice] = useState('')
  const [confirm, setConfirm] = useState<{ row: Account; action: 'switch' | 'undo' | 'clear' }>()
  const trigger = useRef<HTMLButtonElement | null>(null)
  const cancelButton = useRef<HTMLButtonElement | null>(null)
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
      if (['switch', 'undo', 'clear'].includes(body.action)) {
        if (!result.verified) {throw new Error('Unconfirmed preference')}
        setNotice(result.message ?? 'Preference saved locally.')
        result = await request({ action: 'list' })
        if (token !== sequence.current) {return}
      } else if (body.action === 'remove_key') {
        setNotice('Key removed. Review role selections that used it.')
      } else if (body.action === 'routing' || body.action === 'limits') {
        setNotice('Routing saved for future selections in this profile.')
      } else if (body.action === 'refresh') {
        setNotice(result.refresh_started ? 'Checking supported accounts…' : 'Showing available readings.')
      } else if (!polls) {
        setNotice('')
      }
      if (!Array.isArray(result.accounts)) {throw new Error('Missing inventory')}
      setRouting(result)
      setHistory(result.history?.filter(event => !providerId || event.provider === providerId))
      setAccounts(result.accounts.filter(row => !providerId || row.provider === providerId))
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
  }, [request, providerId])

  const cancel = useCallback(() => {
    sequence.current++
    clearTimeout(timer.current)
  }, [])

  useEffect(() => {
    void perform({ action: 'list' })
    return cancel
  }, [perform, cancel])

  useEffect(() => {
    if (confirm) {
      cancelButton.current?.focus()
    } else if (!busy && trigger.current) {
      trigger.current.focus()
      trigger.current = null
    }
  }, [busy, confirm])

  function preferenceButton(row: Account, action: 'switch' | 'undo' | 'clear') {
    const label = { switch: 'Prefer account', undo: 'Undo preference', clear: 'Clear preference' }[action]
    return (
      <button aria-label={(action === 'switch' ? 'Prefer ' : label + ' for ') + row.label}
        disabled={busy || (action === 'switch' && !['ready', 'unknown'].includes(row.state))}
        onClick={event => {
          clearTimeout(timer.current)
          trigger.current = event.currentTarget
          setNotice('')
          setConfirm({ row, action })
        }} type="button">{label}</button>
    )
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
      {routing?.strategies && accounts && Object.keys(routing.routing ?? {}).filter(provider => !providerId || providerId === provider).map(provider => {
        const routes = routing.routing?.[provider]
        return routes && <Routing busy={busy} key={provider + JSON.stringify(routes)} provider={provider}
          routes={routes} rows={accounts.filter(row => row.provider === provider)}
          save={perform} strategies={routing.strategies ?? {}} />
      })}
      <div className="account-health-grid">
        {accounts?.map(row => (
          <article key={row.provider + ':' + row.id}>
            <small>{row.provider}{row.plan && ' · ' + row.plan}</small>
            <div className="account-health-line">
              <strong>{row.label}</strong>
              <span>{row.state === 'unknown' ? 'Usage unknown' : row.state}</span>
            </div>
            {row.preferred && <strong>{row.active ? 'Preferred' : 'Preference unavailable'}</strong>}
            <AccountDetails row={row} />
            {row.removable_key && <details>
              <summary>Remove key</summary>
              <p>Remove {row.label} from this profile? Roles using only this key will need another selection.</p>
              <button disabled={busy} onClick={() => void perform({
                action: 'remove_key', provider: row.provider, account_id: row.id
              })} type="button">Confirm removal</button>
            </details>}
            <AccountPerformance row={row} />
            {routing?.strategies && row.weight !== undefined && (
              <details>
                <summary>Weight and limits</summary>
                <form key={JSON.stringify([row.weight, row.rpm_limit, row.tpm_limit, row.daily_budget_usd, row.quota_group])}
                  onSubmit={event => {
                    event.preventDefault()
                    event.stopPropagation()
                    const data = new FormData(event.currentTarget)
                    void perform({ action: 'limits', provider: row.provider, account_id: row.id,
                      weight: Number(data.get('weight')), rpm_limit: Number(data.get('rpm')) || null,
                      tpm_limit: Number(data.get('tpm')) || null, daily_budget_usd: Number(data.get('budget')) || null,
                      quota_group: String(data.get('group') || '').trim() || null })
                  }}>
                  <fieldset disabled={busy}>
                    <label>Weight <input defaultValue={row.weight} max="100" min="1" name="weight" required type="number" /></label>
                    <p>Blank limits remove the cap. Accounts in the same quota group share limits.</p>
                    <label>Requests/min <input defaultValue={row.rpm_limit ?? ''} min="1" name="rpm" type="number" /></label>
                    <label>Tokens/min <input defaultValue={row.tpm_limit ?? ''} min="1" name="tpm" type="number" /></label>
                    <label>USD/day <input defaultValue={row.daily_budget_usd ?? ''} min="0.000001" name="budget" step="any" type="number" /></label>
                    <label>Quota group <input defaultValue={row.quota_group ?? ''} maxLength={64} name="group" pattern={String.raw`[A-Za-z0-9._:@\/\-]+`} title="Letters, digits, dot, underscore, colon, @, slash or hyphen" /></label>
                    <button type="submit">Save limits</button>
                  </fieldset>
                </form>
              </details>
            )}
            <div className={confirm?.row === row ? undefined : 'account-health-line'} hidden={confirm?.row === row}>
              {row.can_undo && (row.preferred || !row.preferred_id) && preferenceButton(row, 'undo')}
              {preferenceButton(row, row.preferred ? 'clear' : 'switch')}
            </div>
            {confirm?.row === row && (
              <div onKeyDown={event => {
                if (event.key === 'Escape') {
                  event.stopPropagation()
                  setConfirm(undefined)
                }
              }}>
                <p>{{ switch: 'Prefer this account when eligible?', undo: 'Restore the previous preference?', clear: 'Return to automatic selection?' }[confirm.action]}</p>
                <div className="account-health-line">
                  <button aria-label={'Confirm preference for ' + row.label} disabled={busy} onClick={() => void perform({
                    action: confirm.action,
                    account_id: confirm.action === 'switch' ? row.id : undefined,
                    expected_id: row.preferred_id,
                    provider: row.provider
                  })} type="button">Confirm</button>
                  <button onClick={() => setConfirm(undefined)} ref={cancelButton} type="button">Cancel</button>
                </div>
              </div>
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
