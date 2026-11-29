import { useEffect, useState } from 'react'

/** Same test as the phone layout in styles.css: narrow, or a phone held sideways. */
export const PHONE_QUERY = '(max-width: 760px), (pointer: coarse) and (max-height: 500px)'

export function useMedia(query: string) {
  const [match, setMatch] = useState(() => matchMedia(query).matches)
  useEffect(() => {
    const m = matchMedia(query)
    const f = () => setMatch(m.matches)
    f()
    m.addEventListener('change', f)
    return () => m.removeEventListener('change', f)
  }, [query])
  return match
}

export const usePhone = () => useMedia(PHONE_QUERY)
