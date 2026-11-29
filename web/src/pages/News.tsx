// Notifications — "X is ready to watch", "New episodes of Y" (api/couchside/notify.py).
import { useEffect, useState } from 'react'
import { Api, friendly, image } from '../api'
import type { News } from '../types'
import { ErrorBox, Loading } from '../components/ui'
import { go } from '../router'
import { t, tn } from '../i18n'

export function ago(at: string | number): string {
  const ms = typeof at === 'number' ? at * 1000 : new Date(at).getTime()
  const min = Math.max(0, Math.round((Date.now() - ms) / 60000))
  if (min < 1) return t('just now')
  if (min < 60) return t('{n} min ago', { n: min })
  const h = Math.round(min / 60)
  if (h < 24) return t('{n} h ago', { n: h })
  const d = Math.round(h / 24)
  if (d < 45) return d === 1 ? t('yesterday') : t('{n} days ago', { n: d })
  if (d < 335) return tn(Math.round(d / 30.4), '{n} month ago', '{n} months ago')
  return tn(Math.round(d / 365), '{n} year ago', '{n} years ago')
}

export const newsLink = (n: News) => n.key ? '/title/' + n.key + (n.season ? `?s=${n.season}` : '') : '/'

export function NewsPage({ onSeen }: { onSeen: () => void }) {
  const [items, setItems] = useState<News[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    Api.news().then(r => { setItems(r.items); Api.newsSeen().then(onSeen).catch(() => undefined) }).catch(e => setError(friendly(e)))
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  if (error) return <ErrorBox message={error} />
  if (!items) return <Loading />
  return (
    <div className="page">
      <h1 className="page-title">{t('Notifications')}</h1>
      {items.length === 0 ? <p className="page-empty">{t('Nothing new yet. You will be told when a request arrives or a new episode of a show you follow is out.')}</p> : (
        <div className="list news">
          {items.map(n => (
            <button key={n.ref} className={`list-row news-row ${n.new ? 'new' : ''}`} onClick={() => go(newsLink(n))}>
              <span className="news-img">{n.image && <img src={image(n.image)} alt="" loading="lazy" />}</span>
              <span className="list-text">
                <span className="news-kind">{n.title}</span>
                <span className="news-body">{n.body}</span>
                <span className="news-at">{ago(n.at)}</span>
              </span>
              {n.new && <span className="news-dot" aria-label={t('New')} />}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
