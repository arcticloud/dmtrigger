import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/onest'
import '../ui/tokens.css'
import '../ui/base.css'
import './profile.css'
import { LangProvider } from '../i18n'
import { FeedbackProvider } from '../ui'
import { takeIntent } from './api'
import { Profile } from './Profile'

const intent = takeIntent()
// A page restored by the Back button keeps its busy buttons and an old list.
window.addEventListener('pageshow', (event) => { if (event.persisted) window.location.reload() })
window.addEventListener('hashchange', () => { if (/^#(leave$|switch=)/.test(window.location.hash)) window.location.reload() })

createRoot(document.getElementById('root')!).render(
  <StrictMode><LangProvider><FeedbackProvider><Profile intent={intent} /></FeedbackProvider></LangProvider></StrictMode>,
)
