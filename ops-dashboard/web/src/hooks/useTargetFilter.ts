import { useSearchParams } from 'react-router-dom'

export const ALL_TARGETS = 'all'

/** The target database filter lives in the URL so it survives a reload and can
    be shared, and so every page reads one predicate rather than holding its own
    copy. */
export function useTargetFilter() {
  const [params, setParams] = useSearchParams()
  const target = params.get('target') ?? ALL_TARGETS

  function setTarget(next: string) {
    const updated = new URLSearchParams(params)
    if (next === ALL_TARGETS) {
      updated.delete('target')
    } else {
      updated.set('target', next)
    }
    setParams(updated, { replace: true })
  }

  return { target, setTarget, search: target === ALL_TARGETS ? '' : `?target=${target}` }
}
