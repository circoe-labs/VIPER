import { useEffect, useState } from 'react'
import { Outlet, useLocation } from 'react-router'

import { CompanyEditorProvider } from '../companies/CompanyEditorProvider'
import { LifecycleProvider } from '../lifecycle/LifecycleProvider'
import { readStorage, writeStorage } from '../lib/storage'
import { AccentPicker } from '../theme/AccentPicker'
import { ThemeSwitch } from '../theme/ThemeSwitch'
import { GlobalSearch } from './GlobalSearch'
import { Sidebar } from './Sidebar'
import { UserMenu } from './UserMenu'
import './shell.css'

const SIDEBAR_STORAGE_KEY = 'viper.sidebar'
const COMPACT_RAIL = '(max-width: 70rem)'

export function AppShell() {
  // The page animates in when the section changes (not on every sub-route or query change).
  const section = useLocation().pathname.split('/')[1] ?? ''
  const [collapsed, setCollapsed] = useState(() => readStorage(SIDEBAR_STORAGE_KEY) === 'collapsed')

  // Keep the mobile rail independent of the desktop preference and folded groups.
  const [compact, setCompact] = useState(() => typeof window.matchMedia === 'function' && window.matchMedia(COMPACT_RAIL).matches)
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const query = window.matchMedia(COMPACT_RAIL)
    const resize = () => { setCompact(query.matches) }
    query.addEventListener('change', resize)
    return () => { query.removeEventListener('change', resize) }
  }, [])

  function toggleSidebar() {
    writeStorage(SIDEBAR_STORAGE_KEY, collapsed ? 'expanded' : 'collapsed')
    setCollapsed(!collapsed)
  }

  // Record editors that any page or the global search can open are mounted above the routed page.
  return (
    <LifecycleProvider>
    <CompanyEditorProvider>
      <div className="app-shell" data-sidebar={compact || collapsed ? 'collapsed' : 'expanded'}>
        <a className="skip-link" href="#main-content">
          Aller au contenu
        </a>
        <Sidebar collapsed={compact || collapsed} onToggle={toggleSidebar} />
        <div className="app-shell__body">
          <header className="app-header">
            <div className="app-header__search">
              <GlobalSearch />
            </div>
            <div className="app-header__actions">
              <AccentPicker />
              <ThemeSwitch />
              <UserMenu />
            </div>
          </header>
          <main id="main-content" className="app-shell__main" tabIndex={-1}>
            <div key={section} className="page-enter">
              <Outlet />
            </div>
          </main>
        </div>
      </div>
    </CompanyEditorProvider>
    </LifecycleProvider>
  )
}
