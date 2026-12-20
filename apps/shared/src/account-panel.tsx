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
  expected_policy?: Policy | null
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

const providerNames: Record<string, string> = {
  'openai-codex': 'ChatGPT and Codex', openrouter: 'OpenRouter', 'antigravity-acp': 'Antigravity',
  'antigravity-acp-replay': 'Antigravity Replay', anthropic: 'Anthropic', 'xai-oauth': 'Grok'
}

function displayAccounts(accounts: Account[]) {
  const rows = accounts.map(row => ({ ...row, label: accountName(row) }))
  const groups = new Map<string, Account[]>()
  for (const row of rows) {
    const key = JSON.stringify([row.provider, row.label])
    const group = groups.get(key)
    if (group) {group.push(row)}
    else {groups.set(key, [row])}
  }
  for (const group of groups.values()) {
    if (group.length < 2) {continue}
    const prefixes = new Set(group.map(row => row.id.slice(0, 6)))
    for (const row of group) {
      row.label += ' · ' + (prefixes.size === group.length ? row.id.slice(0, 6) : row.id)
    }
  }
  return rows
}
function accountName(row: Account) {
  if (row.label === 'device_code') {return 'Device sign-in'}
  if (row.label.endsWith('_API_KEY')) {return 'Environment key'}
  return row.label.replace(/^key #/, 'Key #')
}

function AccountDetails({ row }: { row: Account }) {
  return (
    <div className="account-health-details">
      {row.windows.map((item, index) => (
        <div className="account-window" key={item.label + index}>
          <div className="account-health-line">
            <span>{item.label}{item.scope !== 'account' && ' · ' + item.scope}</span>
            <strong>{Math.round(item.used_percent)}% used</strong>
          </div>
          <progress aria-label={item.label + ' used'} data-exhausted={item.used_percent >= 100} max={100} value={item.used_percent} />
          {item.reset_at && <small>Resets {when(item.reset_at)}</small>}
        </div>
      ))}
      {!row.windows.length && row.state !== 'unknown' && row.state !== 'unavailable' && <span>No usage data</span>}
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
  const available = new Set(rows.map(row => row.id))
  const broken = (['planner', 'executor'] as const).filter(key =>
    routes[key]?.ids.some(id => !available.has(id)))
  const [role, setRole] = useState<Role>(() => broken[0] ?? 'provider')
  const [draft, setDraft] = useState<Policy>()
  const { strategy, ids } = draft ?? routes[role] ?? { strategy: '', ids: [] }
  const missing = ids.some(id => !available.has(id))
  const summary = (key: Role) => {
    const policy = routes[key]
    const names = policy?.ids.map(id => {
      const row = rows.find(item => item.id === id)
      return row ? row.label : 'Unavailable account'
    })
    const method = policy?.strategy || routes.provider?.strategy || 'fill_first'
    return [names?.length ? names.join(', ') : 'All accounts', method.replaceAll('_', ' ')].join(' · ')
  }
  return (
    <>
    {broken.map(key => <p key={key} role="alert">
      {key === 'planner' ? 'Planner' : 'Executor'} routing includes an unavailable account. Review rotation and load balancing.
    </p>)}
    <details className="account-routing">
      <summary>Rotation and load balancing</summary>
      <div aria-label="Saved routing" className="account-routes" role="group">
        <p><strong>Provider default</strong> {summary('provider')}</p>
        <p><strong>Planner</strong> {summary('planner')}</p>
        <p><strong>Executor</strong> {summary('executor')}</p>
      </div>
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
          <p>Leave all unchecked to allow any account. A custom strategy or account selection overrides the preferred account.</p>
          {rows.map(row => <label key={row.id} style={{ display: 'block' }}>
            <input checked={ids.includes(row.id)} onChange={event => setDraft({
              strategy, ids: event.target.checked ? [...ids, row.id] : ids.filter(id => id !== row.id)
            })} type="checkbox" /> {row.label} · {row.state}
          </label>)}
          {missing && <button onClick={() => setDraft({ strategy, ids: ids.filter(id => available.has(id)) })}
            type="button">Remove unavailable accounts</button>}
          <button onClick={() => setDraft({ strategy: '', ids: [] })} type="button">Reset to provider</button>
        </>}
        {draft && <>
          <button disabled={missing} onClick={() => save({ action: 'routing', provider, role, strategy, ids,
            expected_policy: routes[role] ?? null })} type="button">Save routing</button>
          <button onClick={() => setDraft(undefined)} type="button">Discard changes</button>
        </>}
      </fieldset>
    </details>
    </>
  )
}

export function AccountPanel({ request, providerId }: Props) {
  const [history, setHistory] = useState<AccountResponse['history']>()
  const [routing, setRouting] = useState<AccountResponse>()
  const [accounts, setAccounts] = useState<Account[]>()
  const [busy, setBusy] = useState(true)
  const [notice, setNotice] = useState('')
  const [needsReload, setNeedsReload] = useState(false)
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
      setNeedsReload(false)
      setRouting(result)
      setHistory(result.history?.filter(event => !providerId || event.provider === providerId))
      setAccounts(displayAccounts(result.accounts.filter(row => !providerId || row.provider === providerId)))
      if (polls > 0 && (body.action === 'list' || result.refresh_started)) {
        timer.current = setTimeout(() => void execute({ action: 'list' }, polls - 1), 3000)
      }
    } catch {
      if (token === sequence.current) {
        if (body.action === 'list') {
          setHistory(undefined)
          setAccounts(undefined)
        }
        setNeedsReload(true)
        setNotice('Account status could not be confirmed. Reload to check the latest settings.')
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
    setAccounts(undefined)
    setHistory(undefined)
    setRouting(undefined)
    setNotice('')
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
    if (action === 'switch' && !['ready', 'unknown'].includes(row.state)) {
      return null
    }
    return (
      <button aria-label={(action === 'switch' ? 'Prefer ' : label + ' for ') + row.label}
        disabled={busy}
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
        <span>Changes apply to new chats.</span>
        <button disabled={busy} onClick={() => void (accounts && !needsReload
          ? perform({ action: 'refresh' }, 4) : perform({ action: 'list' }))} type="button">
          {busy ? 'Checking…' : accounts && !needsReload ? 'Refresh usage' : 'Reload'}
        </button>
      </div>
      <p role="status">{busy && !accounts ? 'Loading accounts…' : notice}</p>
      {accounts?.length === 0 && <p>Sign in or add an API key to manage accounts in this profile.</p>}
      {accounts && [...new Set([...accounts.map(row => row.provider), ...Object.keys(routing?.routing ?? {})])]
        .filter(provider => !providerId || providerId === provider).map(provider => {
        const rows = accounts.filter(row => row.provider === provider)
        const routes = routing?.routing?.[provider]
        const missingPreference = rows[0]?.preferred_id && !rows.some(row => row.preferred)
        return <section className="account-provider" id={providerId ? undefined : 'account-routing-' + provider}
          key={provider} tabIndex={-1}>
          {!providerId && <div className="account-provider-heading">
            <strong>{providerNames[provider] ?? provider}</strong>
            <small>{rows.length === 1 ? '1 account' : rows.length + ' accounts'}</small>
          </div>}
          {missingPreference && <p role="alert">The preferred account is missing. Clear the preference or choose another account.</p>}
          <div className="account-health-grid">
          {rows.map(row => (
          <article key={row.provider + ':' + row.id}>
            <div className="account-health-line">
              <strong>{row.label}{row.plan && ' · ' + row.plan}</strong>
              <span className="account-state" data-state={row.state}>{row.state === 'unknown' ? 'Usage unknown' : row.state}</span>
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
                    <p>Higher weights receive more traffic with weighted rotation. Leave limits blank for no cap. Matching quota groups share limits.</p>
                    <label>Weight <input defaultValue={row.weight} max="100" min="1" name="weight" required type="number" /></label>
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
              {missingPreference && row === rows[0] && preferenceButton(row, 'clear')}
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
                <p>{{ switch: `Use ${row.label} for new chats when available?`, undo: 'Restore the previous preference?', clear: 'Return to automatic selection?' }[confirm.action]}</p>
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
          {routes && routing?.strategies && <Routing busy={busy} key={JSON.stringify(routes)} provider={provider}
            routes={routes} rows={rows} save={perform} strategies={routing.strategies} />}
        </section>
      })}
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
