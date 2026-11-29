import { StrictMode, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { getLang, onLangChange } from './i18n'
import './styles.css'

/** A language change redraws everything (every text is read through t() while rendering). */
function Root() {
  const [lang, setLang] = useState(getLang())
  useEffect(() => onLangChange(() => setLang(getLang())), [])
  return <App key={lang} />
}

createRoot(document.getElementById('root')!).render(<StrictMode><Root /></StrictMode>)
