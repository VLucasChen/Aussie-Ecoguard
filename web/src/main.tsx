import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, HashRouter } from 'react-router-dom'
import { DEMO } from './config'
import { installDemoBackend } from './demo/backend'
import { AuthProvider } from './auth'
import App from './App'
import './styles.css'

// The demo is a static site (GitHub Pages), so it routes with the URL hash and simulates the backend in the browser.
if (DEMO) installDemoBackend()
const Router = DEMO ? HashRouter : BrowserRouter

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <Router>
      <AuthProvider>
        <App />
      </AuthProvider>
    </Router>
  </React.StrictMode>,
)
