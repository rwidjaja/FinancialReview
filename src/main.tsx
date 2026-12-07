import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { applyDeviceAttributes } from './hooks/useDevice'

// Tag <html> with data-device before the first paint so touch-only CSS applies
// without a flash (desktop gets no attribute and is unaffected).
applyDeviceAttributes()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
