import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/onest'
import './ui/tokens.css'
import './ui/base.css'
import App from './App'
import { LangProvider } from './i18n'
import { FeedbackProvider } from './ui'

createRoot(document.getElementById('root')!).render(
  <StrictMode><LangProvider><FeedbackProvider><App /></FeedbackProvider></LangProvider></StrictMode>,
)
