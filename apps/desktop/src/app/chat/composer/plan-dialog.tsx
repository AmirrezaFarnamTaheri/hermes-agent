import { REASONING_EFFORT_VALUES } from '@hermes/shared'
import { AccountPanel, type AccountRequest } from '@hermes/shared/account-panel'
import { useQuery } from '@tanstack/react-query'
import { useCallback, useLayoutEffect, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { getAuxiliaryModels, manageAccounts, type ProfileScope, profileScopeKey, setModelAssignment } from '@/hermes'
import { cachedDeclaredEffortLevels } from '@/lib/model-options'
import { requestOneShot } from '@/lib/oneshot'

import { ModelPill } from './model-pill'
import { ReasoningPill } from './reasoning-pill'
import type { ChatBarState } from './types'

interface PlanProps {
  model: ChatBarState['model']
  sessionId?: string | null
  profile?: ProfileScope
  draft: string
  onClose: () => void
  onInsert: (text: string) => void
}

export function PlanDialog(props: PlanProps) {
  const { profile, sessionId, onClose } = props
  const [owner] = useState(() => JSON.stringify([profileScopeKey(profile), sessionId]))
  const ownerChanged = owner !== JSON.stringify([profileScopeKey(profile), sessionId])
  if (ownerChanged) {
    return (
      <Dialog onOpenChange={open => { if (!open) { onClose() } }} open>
        <DialogContent>
          <DialogTitle>Chat or profile changed</DialogTitle>
          <p>Reopen Orchestrator in the intended chat.</p>
          <Button onClick={onClose}>Close</Button>
        </DialogContent>
      </Dialog>
    )
  }

  return <PlanEditor {...props} />
}

async function savePlanner(
  model: PlanProps['model'],
  planner: Awaited<ReturnType<typeof getAuxiliaryModels>>['tasks'][number] | undefined,
  choice: string,
  effort: string | undefined,
  profile: PlanProps['profile']
) {
  const selected = model.quickModels?.find(row => JSON.stringify([row.provider, row.model]) === choice)
  if (!planner || (choice && !selected)) {
    throw new Error('Planner unavailable')
  }
  await setModelAssignment(
    {
      task: 'planner',
      scope: 'auxiliary',
      provider: selected?.provider ?? planner.provider,
      model: selected?.model ?? planner.model,
      ...(!selected && planner.base_url ? { base_url: planner.base_url } : {}),
      reasoning_effort: effort === undefined ? planner.reasoning_effort : effort || null
    },
    profile
  )
}

interface PlanSourceProps {
  loading: boolean
  missing: boolean
  retry: () => void
  source: string
}

function PlanSource({ loading, missing, retry, source }: PlanSourceProps) {
  return (
    <>
      {loading && missing && <p role="status">Loading planner settings…</p>}
      {!loading && missing && (
        <p role="alert">
          Planner unavailable. Check your profile connection.{' '}
          <button className="underline" onClick={retry} type="button">Retry</button>
        </p>
      )}
      {source.trim() ? (
        <p className="max-h-28 overflow-auto whitespace-pre-wrap">{source}</p>
      ) : (
        <p>Type your task in the chat box first.</p>
      )}
    </>
  )
}

function PlanEditor({ model, sessionId, profile, draft, onClose, onInsert }: PlanProps) {
  const routes = useQuery({
    queryKey: ['orchestrator', profileScopeKey(profile)],
    queryFn: () => getAuxiliaryModels(profile),
    staleTime: 0
  })
  const [showRouting, setShowRouting] = useState(false)
  const request = useCallback((body: AccountRequest) => manageAccounts(body, profile), [profile])
  const planner = routes.data?.tasks.find(row => row.task === 'planner')
  const [choice, setChoice] = useState('')
  const [effort, setEffort] = useState<string>()
  const [source] = useState(draft)
  const current = useRef(false)
  useLayoutEffect(() => {
    current.current = source === draft
    return () => { current.current = false }
  }, [source, draft])
  const profileLabel = typeof profile === 'string' ? profile : profile?.profile
  const [plan, setPlan] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)

  const changesPlanner = [Boolean(choice), effort !== undefined].some(Boolean)
  const [temporary, setTemporary] = useState(true)
  const useOverride = temporary && changesPlanner
  function supportsOverride() {
    return Boolean(choice || (planner?.model && planner.provider && planner.provider !== 'auto' && !planner.base_url))
  }
  const canOverrideEffort = supportsOverride()
  const [saved, setSaved] = useState(false)
  const plannerLocked = [busy, !planner, plan !== null].some(Boolean)
  const draftChanged = source !== draft

  function selectedRoute() {
    return choice ? model.quickModels?.find(row => JSON.stringify([row.provider, row.model]) === choice) : planner
  }
  const chosenRoute = selectedRoute()
  function supportedEfforts() {
    if (!chosenRoute?.model || !chosenRoute.provider) {return []}
    const declared = cachedDeclaredEffortLevels({
      ownerConnectionId: typeof profile === 'object' ? profile?.connectionId : undefined,
      profile: typeof profile === 'string' ? profile : profile?.profile,
      sessionId
    }, chosenRoute.provider, chosenRoute.model)
    return REASONING_EFFORT_VALUES.filter(value => !declared || declared.includes(value))
  }
  function invalidEffort() {
    return effort && !supportedEfforts().some(value => value === effort)
  }
  const efforts = supportedEfforts()

  async function persistPlanner() {
    await savePlanner(model, planner, choice, effort, profile)
    if (!current.current) {return}
    const refreshed = await routes.refetch()
    if (!current.current) {return}
    const actual = refreshed.data?.tasks.find(row => row.task === 'planner')
    if (refreshed.isError || !actual || actual.model !== chosenRoute?.model || actual.provider !== chosenRoute.provider ||
      (effort !== undefined && (actual.reasoning_effort ?? '') !== effort)) {
      throw new Error('Planner changed during save')
    }
    setSaved(true)
    setChoice('')
    setEffort(undefined)
  }

  async function generate() {
    if (busy || !current.current) {return}
    setBusy(true)
    setFailed(false)
    try {
      if (invalidEffort()) {
        throw new Error('Unsupported planner effort')
      }
      const selected = changesPlanner && canOverrideEffort ? chosenRoute : null
      if (useOverride && !selected) {
        throw new Error('Planner unavailable')
      }
      if (changesPlanner && !useOverride) {
        await persistPlanner()
      }
      if (!current.current || invalidEffort()) {
        throw new Error('Planner selection changed')
      }
      const result = await requestOneShot({
        task: 'planner',
        sessionId: sessionId ?? null,
        instructions:
          'Draft a concise execution plan for the requested task in the user’s language. Include constraints, assumptions to check and verification. Do not execute anything or claim access to files.',
        input: source,
        ...(selected && {
          template: 'temporary_plan',
          variables: { draft: source, provider: selected.provider, model: selected.model, effort }
        }),
        maxTokens: 2000
      })
      if (!current.current) {return}
      setPlan(result.trim() || null)
      setFailed(!result.trim())
    } catch {
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog
      onOpenChange={open => {
        if (!open) {
          onClose()
        }
      }}
      open
    >
      <DialogContent>
        <DialogTitle>Orchestrator</DialogTitle>
        <DialogDescription>
          Only the draft text goes to the planner. The current chat model executes when you send.
          {changesPlanner && !useOverride && ` Saving changes future plans in ${profileLabel || 'this profile'}.`}
        </DialogDescription>
        {changesPlanner && (
          <label className="flex items-center gap-2 text-sm">
            <input checked={!temporary} disabled={plannerLocked} onChange={event => setTemporary(!event.target.checked)} type="checkbox" />
            Save as profile default (unchecked applies to this plan only)
          </label>
        )}
        <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 text-sm">
          <span className="col-span-full font-medium">Planner</span>
          <select
            aria-label="Planner model"
            className="min-w-0 cursor-pointer rounded-md border bg-background px-2 py-1.5 focus-visible:outline-2 disabled:cursor-not-allowed"
            disabled={plannerLocked}
            onChange={event => {
              setChoice(event.target.value)
              setEffort(event.target.value ? '' : undefined)
              setSaved(false)
            }}
            value={choice}
          >
            <option value="">{planner?.model ? planner.provider + ' · ' + planner.model : 'Use main model'}</option>
            {model.quickModels?.map(row => (
              <option key={JSON.stringify([row.provider, row.model])} value={JSON.stringify([row.provider, row.model])}>
                {row.providerName} · {row.model}
              </option>
            ))}
          </select>
          <select
            aria-label="Planner effort"
            className="min-w-0 cursor-pointer rounded-md border bg-background px-2 py-1.5 focus-visible:outline-2 disabled:cursor-not-allowed"
            disabled={plannerLocked || !canOverrideEffort || !efforts.length}
            onChange={event => {
              setSaved(false)
              setEffort(event.target.value)
            }}
            value={effort ?? planner?.reasoning_effort ?? ''}
          >
            <option value="">Default effort</option>
            {efforts.map(value => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
          <span className="col-span-full mt-1 font-medium">Executor</span>
          <ModelPill disabled={busy} model={model} />
          <ReasoningPill disabled={busy} model={model} />
        </div>
        <button aria-expanded={showRouting} className="rounded-md border px-3 py-2 text-start text-sm hover:bg-muted focus-visible:outline-2" onClick={() => setShowRouting(value => !value)} type="button">
          Accounts and rotation · Profile
        </button>
        {showRouting && <div className="max-h-80 overflow-auto px-1"><AccountPanel request={request} /></div>}
        <PlanSource loading={routes.isFetching} missing={!planner} retry={() => void routes.refetch()} source={source} />
        {plan !== null && (
          <textarea
            aria-label="Execution plan"
            className="min-h-48 w-full rounded-md border p-2"
            onChange={event => setPlan(event.target.value)}
            value={plan}
          />
        )}
        <PlanActions
          busy={busy}
          changesPlanner={changesPlanner && !useOverride}
          discard={() => setPlan(null)}
          draftChanged={draftChanged}
          failed={failed}
          generate={generate}
          locked={plannerLocked || draftChanged || !source.trim()}
          onClose={onClose}
          onInsert={onInsert}
          plan={plan}
          saved={saved}
        />
      </DialogContent>
    </Dialog>
  )
}

interface PlanActionsProps extends Pick<PlanProps, 'onClose' | 'onInsert'> {
  draftChanged: boolean
  saved: boolean
  failed: boolean
  busy: boolean
  plan: string | null
  discard: () => void
  generate: () => Promise<void>
  changesPlanner: boolean
  locked: boolean
}

function PlanActions({
  draftChanged, saved, failed, busy, plan, discard, generate, changesPlanner, locked, onClose, onInsert
}: PlanActionsProps) {
  return (
    <>
        {draftChanged && <p role="alert">Your draft changed. Reopen Orchestrator to plan the updated task.</p>}
        {saved && failed && <p>Planner settings were saved. Retry to generate the plan.</p>}
        {failed && <p role="alert">Couldn’t generate a plan. Check your planner model and retry.</p>}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose} variant="ghost">
            Cancel
          </Button>
          {plan !== null && (
            <Button disabled={busy} onClick={discard} variant="ghost">
              Discard plan
            </Button>
          )}
          {plan !== null ? (
            <Button
              disabled={!plan.trim() || draftChanged}
              onClick={() => {
                onInsert('\nProposed execution plan:\n' + plan + '\n')
                onClose()
              }}
            >
              Insert plan
            </Button>
          ) : (
            <Button disabled={locked || draftChanged} onClick={() => void generate()}>
              {busy ? 'Planning…' : changesPlanner ? 'Save planner and generate' : 'Generate plan'}
            </Button>
          )}
        </div>
    </>
  )
}
