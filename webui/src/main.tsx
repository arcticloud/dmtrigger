import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/onest'
import './ui/tokens.css'
import './ui/base.css'
import App from './App'
import { takeSharedKey } from './client'
import { LangProvider } from './i18n'
import { FeedbackProvider } from './ui'

takeSharedKey()
createRoot(document.getElementById('root')!).render(
  <StrictMode><LangProvider><FeedbackProvider><App /></FeedbackProvider></LangProvider></StrictMode>,
)
