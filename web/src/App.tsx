import { Component, useEffect, useState, type ReactNode } from 'react'
import { Api, HttpError, avatarUrl, displayName, friendly, initConfig, rememberMe, rememberedProfile, selectProfile, session } from './api'
import { Avatar, CardPreviewLayer, Loading, Logo } from './components/ui'
import { openCard, playCard } from './play'
import { Icon, type IconName } from './components/icons'
import { AddProfile, Profiles } from './pages/Profiles'
import { HomePage } from './pages/Home'
import { BrowsePage, SearchPage } from './pages/Browse'
import { DetailPage } from './pages/Detail'
import { CalendarPage, RequestsPage, SettingsPage } from './pages/Other'
import { PlayerPage } from './pages/Player'
import { NewsPage } from './pages/News'
import { MyListPage } from './pages/MyList'
import { StatsPage } from './pages/Stats'
import { AdminPage } from './pages/Admin'
import { PartyPage } from './pages/Party'
import { canGoBack, go, goBack, stampHistory } from './router'
import { setLang, t } from './i18n'
import { SetupPage } from './pages/Setup'

/** A page that crashes shows a message instead of a blank screen; changing page (key) starts fresh. */
class PageBoundary extends Component<{ children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null }
  static getDerivedStateFromError(e: unknown) { return { error: String((e as Error)?.message ?? e) } }
  componentDidCatch(e: unknown) { console.error('page crashed', e) }
  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="errorbox">
        <div>{t('This page could not be shown.')}</div>
        <div className="muted">{this.state.error}</div>
        <button className="btn btn-primary" onClick={() => { this.setState({ error: null }); go('/') }}><span>{t('Back to home')}</span></button>
      </div>
    )
  }
}

const path0 = (hash: string) => hash.split('?')[0]
/** A link with a broken "%" escape ("#/title/%E0") threw outside every error boundary: blank app. */
const decodeKey = (s: string) => { try { return decodeURIComponent(s) } catch { return s } }

/** The profile whose language was last applied: once per sign-in / profile, not at every render — the app is redrawn
 *  from the top on a language change, and re-applying it then undid the setup page's language switch at once. */
let langAppliedFor: object | null = null


let restoring = 0

function useHash() {
  const [hash, setHash] = useState(location.hash.slice(1) || '/')
  useEffect(() => {
    if (typeof (history.state as { idx?: number } | null)?.idx !== 'number') {
      try { history.replaceState({ ...(history.state ?? {}), idx: 0 }, '') } catch { /* rate-limited */ }
    }
    stampHistory()                // records the opening page's index
    // Back / forward: the page comes back where it was (its scroll is kept in the history entry); a new page starts
    // at the top. Pages render their data asynchronously, so the scroll is applied once the page is tall enough.
    const f = () => {
      stampHistory()
      setHash(location.hash.slice(1) || '/')
      const gen = ++restoring        // a newer page change cancels this restore (it scrolled the next page)
      const target = (history.state as { scroll?: number } | null)?.scroll
      if (!target) { window.scrollTo(0, 0); return }
      const until = Date.now() + 4000
      const tick = () => {
        if (gen !== restoring) return
        if (document.documentElement.scrollHeight - innerHeight >= target - 2) window.scrollTo(0, target)
        else if (Date.now() < until) requestAnimationFrame(tick)
      }
      requestAnimationFrame(tick)
    }
    let t: ReturnType<typeof setTimeout> | undefined
    const save = () => {
      clearTimeout(t)
      t = setTimeout(() => {
        try { history.replaceState({ ...(history.state ?? {}), scroll: window.scrollY }, '') } catch { /* rate-limited */ }
      }, 150)
    }
    window.addEventListener('scroll', save, { passive: true })
    window.addEventListener('hashchange', f)
    return () => { window.removeEventListener('hashchange', f); window.removeEventListener('scroll', save) }
  }, [])
  return hash
}

// The left menu (computers and tablets). Labels go through t() when shown.
const RAIL: [string, string, IconName][] = [
  ['/search', 'Search', 'search'], ['/', 'Home', 'home'], ['/shows', 'Shows', 'tv'], ['/movies', 'Movies', 'movie'],
  ['/my-list', 'My list', 'playlistCheck'],
  ['/requests', 'My requests', 'download'], ['/calendar', 'Calendar', 'calendar'], ['/notifications', 'Notifications', 'bell'],
  ['#random', 'Surprise me', 'shuffle'], ['/settings', 'Settings', 'settings'],
]
const ADMIN_ITEM: [string, string, IconName] = ['/admin', 'Administration', 'shield']

/** Unread notifications, refreshed every 5 minutes (badge on the bell). */
const newsState = { unseen: 0, listeners: new Set<() => void>() }
const setUnseen = (n: number) => { newsState.unseen = n; newsState.listeners.forEach(f => f()) }
// One poller for every badge (the rail and the phone bars are both mounted), not while the tab is hidden.
let unseenUsers = 0
let unseenTimer: ReturnType<typeof setInterval> | undefined
function useUnseen() {
  const [, bump] = useState(0)
  useEffect(() => {
    const f = () => bump(x => x + 1)
    newsState.listeners.add(f)
    const poll = () => { if (session.current && !document.hidden) Api.news().then(r => setUnseen(r.unseen)).catch(() => undefined) }
    if (unseenUsers++ === 0) { poll(); unseenTimer = setInterval(poll, 300000) }
    return () => { newsState.listeners.delete(f); if (--unseenUsers === 0) clearInterval(unseenTimer) }
  }, [])
  return newsState.unseen
}
// Phones: the five most used sections at the bottom; the rest sits in the top bar.
const TABS: [string, string, IconName][] = [
  ['/', 'Home', 'home'], ['/search', 'Search', 'search'], ['/shows', 'Shows', 'tv'], ['/movies', 'Movies', 'movie'],
  ['/requests', 'Requests', 'download'],
]
const isActive = (path: string, href: string) => path === href || (href !== '/' && path.startsWith(href))

async function randomPick() {
  try { const c = await Api.random(); go('/title/' + c.key) } catch (e) { alert(friendly(e)) }
}

function ProfileAvatar({ size }: { size: string }) {
  const p = session.current
  if (!p) return null
  return <Avatar name={p.name} color={p.color} size={size}
    img={avatarUrl(p.avatar) ?? (p.imageTag ? `/Users/${p.userId}/Images/Primary?fillHeight=96&tag=${p.imageTag}` : null)} />
}

function Rail({ path }: { path: string }) {
  const unseen = useUnseen()
  const items = session.me?.isAdmin ? [...RAIL.slice(0, -1), ADMIN_ITEM, RAIL[RAIL.length - 1]] : RAIL
  return (
    <nav className="rail" aria-label={t('Menu')}>
      <div className="rail-col">
        <a href="#/" className="rail-logo"><Logo height="calc(26 * var(--dp))" /></a>
        {path !== '/' && canGoBack() && (
          <button className="rail-item rail-back" onClick={goBack} aria-label={t('Back')}>
            <span className="rail-icon"><Icon name="back" size="calc(26 * var(--dp))" /></span>
            <span className="rail-label">{t('Back')}</span>
          </button>
        )}
        <a href="#/settings" className="rail-profile">
          <ProfileAvatar size="calc(36 * var(--dp))" />
          <span className="rail-label rail-name">{displayName(session.current?.name)}</span>
        </a>
        {items.map(([href, label, icon]) => (
          <a key={href} href={href === '#random' ? undefined : '#' + href} role="button" tabIndex={0}
            className={`rail-item ${isActive(path, href) ? 'on' : ''}`}
            onClick={href === '#random' ? e => { e.preventDefault(); randomPick() } : undefined}
            // A link without href is not activated by the keyboard: Enter / Space did nothing on "Surprise me".
            onKeyDown={href === '#random' ? e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); randomPick() } } : undefined}>
            <span className="rail-icon"><Icon name={icon} size="calc(26 * var(--dp))" />
              {href === '/notifications' && unseen > 0 && <span className="badge-dot">{unseen > 9 ? '9+' : unseen}</span>}</span>
            <span className="rail-label">{t(label)}</span>
          </a>
        ))}
      </div>
    </nav>
  )
}

function useScrolled(limit = 40) {
  const [scrolled, setScrolled] = useState(false)
  useEffect(() => {
    const f = () => setScrolled(window.scrollY > limit)
    f()
    window.addEventListener('scroll', f, { passive: true })
    return () => window.removeEventListener('scroll', f)
  }, [limit])
  return scrolled
}

/** Phones: a top bar (logo, or a back arrow on a title page) and bottom tabs.
 *  Both keep clear of the status bar / notch / home bar (--safe-*): the top icons used to sit under the status bar
 *  of an iPhone with the app on its home screen, where taps do not reach the page. */
function PhoneBars({ path }: { path: string }) {
  const scrolled = useScrolled()
  const unseen = useUnseen()
  // A Back arrow instead of the logo on every page that is not one of the bottom tabs: the app on the home screen
  // has no browser Back button.
  const back = path.startsWith('/title/') || (!TABS.some(([href]) => href === path) && canGoBack())
  return (
    <>
      <header className={`topbar ${scrolled ? 'solid' : ''}`}>
        {back
          ? <button className="icon-btn topbar-back" aria-label={t('Back')} onClick={goBack}>
              <Icon name="back" size={26} /></button>
          : <a href="#/" className="topbar-logo" aria-label={t('Home')}><Logo height={22} /></a>}
        <div className="topbar-right">
          <a href="#/notifications" className={`icon-btn topbar-bell ${isActive(path, '/notifications') ? 'on' : ''}`} aria-label={t('Notifications')}>
            <Icon name="bell" size={24} />{unseen > 0 && <span className="badge-dot">{unseen > 9 ? '9+' : unseen}</span>}</a>
          <a href="#/calendar" className={`icon-btn ${isActive(path, '/calendar') ? 'on' : ''}`} aria-label={t('Calendar')}><Icon name="calendar" size={24} /></a>
          <button className="icon-btn" aria-label={t('Surprise me')} onClick={randomPick}><Icon name="shuffle" size={24} /></button>
          <a href="#/settings" className="topbar-avatar" aria-label={t('Settings')}><ProfileAvatar size="30px" /></a>
        </div>
      </header>
      <nav className="tabbar" aria-label={t('Sections')}>
        {TABS.map(([href, label, icon]) => (
          <a key={href} href={'#' + href} className={isActive(path, href) ? 'on' : ''}>
            <Icon name={icon} size={24} /><span>{t(label)}</span>
          </a>
        ))}
      </nav>
    </>
  )
}

/** The whole app (pages, menus, player). */
export default function App() {
  const hash = useHash()
  const [ready, setReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [, force] = useState(0)

  useEffect(() => {
    initConfig().then(() => {
      const remembered = rememberedProfile()
      if (remembered) selectProfile(remembered)
      setReady(true)
    }).catch(e => setError(friendly(e)))
  }, [])

  // The profile's language once known (a change redraws the whole app, see main.tsx).
  useEffect(() => {
    const me = session.me
    if (!me || me === langAppliedFor) return
    langAppliedFor = me
    if (me.prefs.uiLang) setLang(me.prefs.uiLang)
  })

  useEffect(() => {
    if (ready && session.current && !session.me) {
      Api.me().then(me => { rememberMe(me); force(x => x + 1) }).catch(e => {
        if (e instanceof HttpError && e.code === 401) { selectProfile(null); go('/profiles') }
      })
    }
  }, [ready, hash])

  if (error) return <Loading text={t('Cannot reach the server: {error}', { error })} />
  if (!ready) return <Loading />
  if (!session.configured || path0(hash) === '/setup') return <SetupPage />

  const [path, query = ''] = hash.split('?')
  const params = new URLSearchParams(query)
  const rerender = () => force(x => x + 1)

  // Watch parties: friends come with a link and no profile.
  if (path.startsWith('/party/')) return <PageBoundary key={path}><PartyPage code={path.slice(7).toUpperCase()} /></PageBoundary>
  if (path === '/add-profile') return <AddProfile onDone={() => { rerender(); go('/') }} />
  if (!session.current || path === '/profiles') {
    if (!session.profiles.length) return <AddProfile onDone={() => { rerender(); go('/') }} />
    return <Profiles onPick={() => { rerender(); go('/') }} />
  }
  if (path.startsWith('/watch/')) return <PageBoundary key={path}><PlayerPage itemId={path.slice(7)} params={params} /></PageBoundary>

  let page
  if (path === '/') page = <HomePage />
  else if (path === '/movies') page = <BrowsePage type="movie" />
  else if (path === '/shows') page = <BrowsePage type="tv" />
  else if (path === '/search') page = <SearchPage q={params.get('q') ?? ''} />
  else if (path === '/my-list') page = <MyListPage />
  else if (path === '/stats') page = <StatsPage key={params.get('user') ?? ''} user={params.get('user')} />
  else if (path === '/requests') page = <RequestsPage />
  else if (path === '/calendar') page = <CalendarPage />
  else if (path === '/settings') page = <SettingsPage onChange={rerender} />
  else if (path === '/notifications') page = <NewsPage onSeen={() => setUnseen(0)} />
  else if (path === '/admin') page = <AdminPage />
  else if (path.startsWith('/title/')) page = <DetailPage key={path} itemKey={decodeKey(path.slice(7))} season={params.get('s')} />
  else page = <HomePage />
  return (
    <div className="app">
      <Rail path={path} />
      <PhoneBars path={path} />
      <main className="main"><PageBoundary key={path}>{page}</PageBoundary></main>
      <CardPreviewLayer onPlay={playCard} onOpen={openCard} />
    </div>
  )
}
