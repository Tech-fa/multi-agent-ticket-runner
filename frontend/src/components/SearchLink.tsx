// Search and pick a link target (one epic or many ticket dependencies), not free text.

import { useId, useMemo, useState, type KeyboardEvent } from 'react'

export interface SearchOption {
  value: string
  label: string
  group?: string
}

interface SearchLinkProps {
  id: string
  options: SearchOption[]
  /** One value when multiple is false. */
  value: string
  /** Many values when multiple is true. */
  values: string[]
  multiple: boolean
  placeholder?: string
  emptyHint?: string
  onChange: (next: string | string[]) => void
}

function match(query: string, opt: SearchOption): boolean {
  if (query === '') {
    return true
  }
  const q = query.toLowerCase()
  return opt.value.toLowerCase().includes(q) || opt.label.toLowerCase().includes(q)
}

export function SearchLink({ id, options, value, values, multiple, placeholder = 'Search…', emptyHint, onChange }: SearchLinkProps) {
  const listId = useId()
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)

  const selectedSet = useMemo(
    () => new Set(multiple ? values : value !== '' ? [value] : []),
    [multiple, values, value],
  )
  const selected = multiple ? values : value !== '' ? [value] : []
  const filtered = useMemo(
    () => options.filter((o) => match(query, o) && (!multiple || !selectedSet.has(o.value))),
    [options, query, multiple, selectedSet],
  )
  const groups = useMemo(() => {
    const map = new Map<string, SearchOption[]>()
    for (const o of filtered) {
      const g = o.group ?? ''
      if (!map.has(g)) {
        map.set(g, [])
      }
      map.get(g)!.push(o)
    }
    return map
  }, [filtered])

  function pick(opt: SearchOption) {
    if (multiple) {
      onChange([...values, opt.value])
      setQuery('')
    } else {
      onChange(opt.value)
      setQuery('')
      setOpen(false)
    }
  }

  function remove(v: string) {
    if (multiple) {
      onChange(values.filter((d) => d !== v))
    } else {
      onChange('')
    }
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Escape') {
      setOpen(false)
    }
  }

  const labelOf = (v: string) => options.find((o) => o.value === v)?.label ?? v

  return (
    <div className="search-link">
      {selected.length > 0 && (
        <ul className="search-link-chips" aria-label="Linked">
          {selected.map((v) => (
            <li key={v}>
              <span>{labelOf(v)}</span>
              <button type="button" className="ghost" aria-label={'Remove ' + v} onClick={() => remove(v)}>×</button>
            </li>
          ))}
        </ul>
      )}
      <input
        id={id}
        type="search"
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        autoComplete="off"
        placeholder={placeholder}
        value={query}
        onChange={(e) => {
          setQuery(e.target.value)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => {
          // Let a mousedown on an option run before the list closes.
          window.setTimeout(() => setOpen(false), 150)
        }}
        onKeyDown={onKeyDown}
      />
      {open && (
        <ul id={listId} className="search-link-list" role="listbox">
          {filtered.length === 0 && <li className="hint">{emptyHint ?? 'No matches.'}</li>}
          {[...groups.entries()].map(([g, items]) => (
            <li key={g || '_'} className={g === '' ? '' : 'search-link-group'}>
              {g !== '' && <span className="search-link-group-label">{g}</span>}
              <ul className={g === '' ? 'search-link-flat' : ''}>
                {items.map((o) => (
                  <li key={o.value} role="option">
                    <button type="button" onMouseDown={(e) => e.preventDefault()} onClick={() => pick(o)}>{o.label}</button>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}