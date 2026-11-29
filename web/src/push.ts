// Push notifications on this phone / computer (service worker web/public/sw.js, VAPID key from the API).
import { Api } from './api'
import { t } from './i18n'

export const pushSupported = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window
/** iPhones only allow it once the site is on the home screen (opened as an app). */
export const isIos = () => /iPhone|iPad|iPod/.test(navigator.userAgent)
export const standalone = () => matchMedia('(display-mode: standalone)').matches || (navigator as Navigator & { standalone?: boolean }).standalone === true

const b64ToBytes = (b64: string) => {
  const s = atob(b64.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((b64.length + 3) % 4))
  return Uint8Array.from(s, c => c.charCodeAt(0))
}

export async function currentSubscription(): Promise<PushSubscription | null> {
  if (!pushSupported()) return null
  const reg = await navigator.serviceWorker.getRegistration('/')
  return reg ? reg.pushManager.getSubscription() : null
}

export async function enablePush(): Promise<void> {
  if (!pushSupported()) throw new Error(t('This browser does not support notifications'))
  const perm = await Notification.requestPermission()
  if (perm !== 'granted') throw new Error(t('Notifications blocked — allow them in the browser settings'))
  const reg = await navigator.serviceWorker.register('/sw.js', { scope: '/' })
  await navigator.serviceWorker.ready
  const { vapidPublicKey } = await Api.news()
  const sub = (await reg.pushManager.getSubscription()) ??
    await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(vapidPublicKey) })
  await Api.pushSubscribe(sub.toJSON())
}

export async function disablePush(): Promise<void> {
  const sub = await currentSubscription()
  if (!sub) return
  await Api.pushUnsubscribe(sub.endpoint).catch(() => undefined)
  await sub.unsubscribe()
}
