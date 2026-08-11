import type { ReactNode } from 'react'
import { NavLink } from 'react-router-dom'
import { useTargetFilter } from '../hooks/useTargetFilter.ts'

interface Props {
  meta?: ReactNode
}

function linkClass({ isActive }: { isActive: boolean }): string {
  return isActive ? 'active' : ''
}

export function TopBar({ meta }: Props) {
  const { search } = useTargetFilter()

  return (
    <header className="topbar">
      <span className="brand">dlt Ops</span>
      <nav>
        <NavLink to={{ pathname: '/', search }} end className={linkClass}>
          Overview
        </NavLink>
        <NavLink to={{ pathname: '/incidents', search }} className={linkClass}>
          Incidents
        </NavLink>
        <NavLink to={{ pathname: '/pipelines', search }} className={linkClass}>
          Pipelines
        </NavLink>
      </nav>
      <span className="meta">{meta}</span>
    </header>
  )
}
