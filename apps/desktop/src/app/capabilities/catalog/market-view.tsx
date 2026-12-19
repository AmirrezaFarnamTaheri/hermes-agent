import { PLUGIN_CATEGORIES } from '@hermes/shared'
import { useStore } from '@nanostores/react'
import { type ReactNode, useMemo, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Codecs, persistentAtom } from '@/lib/persisted'
import { $translateMarketContent } from '@/store/market-translation'

import type { CatalogEntry } from './catalog-data'
import { CatalogMoreButton } from './catalog-more-button'
import { categoryLabel } from './skills-category-groups'

const $twoColumns = persistentAtom('hermes.desktop.market.twoColumns', false, Codecs.bool)
export const $compact = persistentAtom('hermes.desktop.market.compact', false, Codecs.bool)
export const $favorites = persistentAtom('hermes.desktop.market.favorites', [], Codecs.stringArray)
export const $hidden = persistentAtom('hermes.desktop.market.hidden', [], Codecs.stringArray)

function toggle(store: typeof $favorites, id: string) {
  const values = store.get()
  store.set(values.includes(id) ? values.filter(value => value !== id) : [...values, id])
}

export function MarketActions({ entry, close }: { entry: CatalogEntry; close?: () => void }) {
  const favorite = useStore($favorites).includes(entry.id)
  const hidden = useStore($hidden).includes(entry.id)

  return (
    <div className="flex items-center gap-1">
      <Button aria-pressed={favorite} onClick={() => toggle($favorites, entry.id)} size="sm" variant="ghost">
        {favorite ? 'Remove favorite' : 'Favorite'}
      </Button>
      <Button
        onClick={() => {
          toggle($hidden, entry.id)
          close?.()
        }}
        size="sm"
        variant="ghost"
      >
        {hidden ? 'Restore' : 'Hide'}
      </Button>
    </div>
  )
}

export function useMarketView(rows: CatalogEntry[], plugins: boolean, enabled: boolean, reset: () => void) {
  const [view, setView] = useState('browse')
  const translate = useStore($translateMarketContent)
  const twoColumns = useStore($twoColumns)
  const compact = useStore($compact) && enabled
  const favorites = useStore($favorites)
  const hidden = useStore($hidden)
  const mode = enabled && plugins ? view : 'browse'
  const visible = useMemo(() => {
    if (!enabled || !plugins || (mode === 'browse' && !hidden.length)) {
      return rows
    }
    const excluded = new Set(hidden)
    const saved = new Set(favorites)
    return rows.filter(({ id }) =>
      mode === 'hidden' ? excluded.has(id) : !excluded.has(id) && (mode === 'browse' || saved.has(id))
    )
  }, [enabled, plugins, rows, hidden, favorites, mode])

  const controls = enabled && (
    <>
      {plugins && (
        <select
          aria-label="Plugin collection"
          className="max-w-32 rounded-md bg-transparent px-1 py-1 text-xs"
          onChange={event => {
            reset()
            setView(event.target.value)
          }}
          value={mode}
        >
          <option value="browse">Browse</option>
          <option value="favorites">Favorites</option>
          <option value="hidden">Hidden</option>
        </select>
      )}
      <Button
        aria-pressed={translate}
        onClick={() => {
          if (
            translate ||
            window.confirm(
              'Send Chinese, Japanese and Korean Markdown prose to the configured model for English translation before skill and plugin installs this session? Code and configuration stay unchanged. Translation errors stop installation.'
            )
          ) {
            $translateMarketContent.set(!translate)
          }
        }}
        size="sm"
        title="Translate Chinese, Japanese and Korean Markdown prose before installing"
        variant={translate ? 'secondary' : 'ghost'}
      >
        {translate ? 'Translation on' : 'Translate content'}
      </Button>
      {compact && (
        <Button
          aria-pressed={twoColumns}
          onClick={() => $twoColumns.set(!twoColumns)}
          size="sm"
          title="Use two columns when space permits"
          variant={twoColumns ? 'secondary' : 'ghost'}
        >
          Two columns
        </Button>
      )}
      <Button
        aria-pressed={compact}
        onClick={() => {
          reset()
          $compact.set(!compact)
        }}
        size="sm"
        variant="ghost"
      >
        {compact ? 'Gallery' : 'Compact'}
      </Button>
    </>
  )
  return { compact, controls, visible, mode, canOrganize: enabled && plugins, clear: () => setView('browse') }
}

interface CompactProps {
  entries: CatalogEntry[]
  limit: number
  onMore: () => void
  onOpen: (entry: CatalogEntry) => void
  action: (entry: CatalogEntry) => ReactNode
  plugins: boolean
}

export function CompactMarket({ entries, limit, onMore, onOpen, action, plugins }: CompactProps) {
  const twoColumns = useStore($twoColumns)
  const groups = new Map<string, CatalogEntry[]>()
  for (const entry of entries.slice(0, limit)) {
    const label = (plugins && PLUGIN_CATEGORIES[entry.category]?.label) || categoryLabel(entry.category) || 'Other'
    const rows = groups.get(label)
    if (rows) {
      rows.push(entry)
    } else {
      groups.set(label, [entry])
    }
  }

  return (
    <div className="@container mx-auto h-full max-w-7xl overflow-y-auto px-4" data-catalog-scroll>
      {Array.from(groups, ([label, rows]) => (
        <section key={label}>
          <h3 className="mx-2 mt-4 mb-1 border-b pb-1 text-sm font-semibold">{label}</h3>
          <div className={twoColumns ? 'grid grid-cols-1 gap-x-5 @[52rem]:grid-cols-2' : undefined}>
            {rows.map(entry => (
              <div className="row-hover flex min-w-0 items-center gap-2 rounded-md px-2 py-1" key={entry.id}>
                <button className="min-w-0 flex-1 text-left" onClick={() => onOpen(entry)} type="button">
                  <span className="block truncate text-sm font-medium">{entry.name}</span>
                  <span className="block truncate text-xs text-(--ui-text-tertiary)">{entry.description}</span>
                </button>
                {plugins && <MarketActions entry={entry} />}
                {action(entry)}
              </div>
            ))}
          </div>
        </section>
      ))}
      {entries.length > limit && <CatalogMoreButton onMore={onMore} />}
    </div>
  )
}
