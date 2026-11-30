import { useState, useLayoutEffect, useRef, useEffect } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { Link, NavLink, Navigate, Outlet, Route, Routes, useNavigate, useLocation } from 'react-router-dom'
import {
  confirmResetPassword,
  confirmSignIn,
  confirmUserAttribute,
  fetchAuthSession,
  resetPassword,
  sendUserAttributeVerificationCode,
  signIn,
} from 'aws-amplify/auth'
import { apiUrl, configured, DEMO } from './config'
import { DemoBanner } from './demo/ui'
import { enterDemo, markSignedOut } from './demo/backend'
import { authenticatedGet, useAuth } from './auth'
import { gcpWhoami, errorMessage, NETWORK_MESSAGE } from './api'
import {
  UploadPage,
  SearchPage,
  ResultsPage,
  LostPetPage,
  ChatbotPage,
  SubscriptionsPage,
  ManageMyUploadPage,
} from './Features'

function ErrorMessage({ message }: { message: string }) {
  return message ? (
    <div className="error" role="alert">
      {message}
    </div>
  ) : null
}
function errorText(error: unknown) {
  // Never expose Cognito internal diagnostics or raw tokens in the browser UI.
  if (typeof error === 'object' && error && 'name' in error) {
    const name = String((error as { name: unknown }).name)
    if (name === 'NotAuthorizedException') return 'Incorrect email or password.'
    if (name === 'UserNotFoundException') return 'Incorrect email or password.'
    if (name === 'LimitExceededException' || name === 'TooManyRequestsException')
      return 'Too many attempts. Try again later.'
    if (name === 'CodeMismatchException') return 'The verification code was incorrect.'
    if (name === 'ExpiredCodeException') return 'The code has expired. Request a new one.'
    if (name === 'InvalidPasswordException') return 'Your password does not meet the required rules.'
    if (name === 'NetworkError') return NETWORK_MESSAGE
  }
  return 'Something went wrong. Please check your details and try again.'
}
function AuthShell({ title, subtitle, children }: { title: string; subtitle: string; children: ReactNode }) {
  return (
    <div className="auth-layout">
      <aside className="brand-panel">
        <div className="brand-mark">✳</div>
        <h1>
          Aussie<span>EcoGuard</span>
        </h1>
        <p>Protecting wildlife through secure cloud technology.</p>
        <div className="brand-foot">AWS Cognito authentication</div>
      </aside>
      <main className="auth-panel">
        <div className="auth-card">
          <div className="eyebrow">ACCOUNT ACCESS</div>
          <h2>{title}</h2>
          <p className="sub">{subtitle}</p>
          {children}
        </div>
      </main>
    </div>
  )
}
function Signup() {
  const [firstName, setFirstName] = useState(''),
    [lastName, setLastName] = useState(''),
    [email, setEmail] = useState('')
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [done, setDone] = useState(false)
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const response = await fetch(`${apiUrl}/signup`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ firstName: firstName.trim(), lastName: lastName.trim(), email: email.trim() }),
      })
      const body = (await response.json()) as { message?: string }
      if (!response.ok)
        throw new Error(
          response.status === 409 ? 'An account with this email already exists.' : body.message || 'Signup failed.',
        )
      setDone(true)
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <AuthShell title="Create your account" subtitle="Sign up to securely manage and search wildlife media.">
      {done ? (
        <div className="success">
          <h3>Check your email</h3>
          <p>
            Cognito has been asked to email a temporary password to <strong>{email}</strong>. Use it to sign in, then
            choose your own password.
          </p>
          <Link className="button" to="/login">
            Go to sign in
          </Link>
        </div>
      ) : (
        <form onSubmit={submit} className="stack">
          <div className="two">
            <label>
              First name
              <input
                required
                maxLength={50}
                autoComplete="given-name"
                value={firstName}
                onChange={e => setFirstName(e.target.value)}
              />
            </label>
            <label>
              Last name
              <input
                required
                maxLength={50}
                autoComplete="family-name"
                value={lastName}
                onChange={e => setLastName(e.target.value)}
              />
            </label>
          </div>
          <label>
            Email address
            <input
              required
              type="email"
              autoComplete="email"
              value={email}
              onChange={e => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <ErrorMessage message={error} />
          <button disabled={busy} type="submit">
            {busy ? 'Creating account…' : 'Create account'}
          </button>
        </form>
      )}
      <p className="small">
        Already registered? <Link to="/login">Sign in</Link>
      </p>
    </AuthShell>
  )
}
function Login() {
  const [email, setEmail] = useState(''),
    [password, setPassword] = useState(''),
    [newPassword, setNewPassword] = useState('')
  const [stage, setStage] = useState<'login' | 'new-password'>('login'),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false)
  const auth = useAuth(),
    navigate = useNavigate()
  const finish = async () => {
    await auth.refresh()
    navigate('/dashboard', { replace: true })
  }
  const submitLogin = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const result = await signIn({ username: email.trim(), password })
      if (result.nextStep.signInStep === 'CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED') setStage('new-password')
      else if (result.nextStep.signInStep === 'DONE') await finish()
      else setError('Additional sign-in step required. Please contact your project administrator.')
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  const submitNewPassword = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const result = await confirmSignIn({ challengeResponse: newPassword })
      if (result.nextStep.signInStep === 'DONE') await finish()
      else setError('Additional sign-in step required. Please contact your project administrator.')
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <AuthShell
      title={stage === 'login' ? 'Welcome back' : 'Set your password'}
      subtitle={
        stage === 'login'
          ? 'Sign in with your AussieEcoGuard account.'
          : 'Cognito requires a new password on your first login.'
      }
    >
      {DEMO && (
        <div className="notice demo-enter">
          <p>
            This is the demo. There are no real accounts: you sign in as a demo visitor, and the backend is simulated in
            your browser.
          </p>
          <button
            type="button"
            onClick={() => {
              enterDemo()
              void finish()
            }}
          >
            Enter the demo
          </button>
        </div>
      )}
      {stage === 'login' ? (
        <form className="stack" onSubmit={submitLogin}>
          <label>
            Email address
            <input
              type="email"
              required
              autoComplete="username"
              value={email}
              onChange={e => setEmail(e.target.value)}
            />
          </label>
          <label>
            Password
            <input
              type="password"
              required
              autoComplete="current-password"
              value={password}
              onChange={e => setPassword(e.target.value)}
            />
          </label>
          <ErrorMessage message={error} />
          <button disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        </form>
      ) : (
        <form className="stack" onSubmit={submitNewPassword}>
          <p className="notice">Choose at least 8 characters, including uppercase, lowercase and a number.</p>
          <label>
            New password
            <input
              type="password"
              minLength={8}
              required
              autoComplete="new-password"
              value={newPassword}
              onChange={e => setNewPassword(e.target.value)}
            />
          </label>
          <ErrorMessage message={error} />
          <button disabled={busy}>{busy ? 'Updating…' : 'Set password and sign in'}</button>
        </form>
      )}
      <p className="small">
        <Link to="/forgot-password">Forgot password?</Link> · New here? <Link to="/signup">Create account</Link>
      </p>
    </AuthShell>
  )
}
function VerifyEmail() {
  const [code, setCode] = useState(''),
    [error, setError] = useState(''),
    [message, setMessage] = useState(''),
    [busy, setBusy] = useState(false)
  const auth = useAuth(),
    navigate = useNavigate()
  const send = async () => {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await sendUserAttributeVerificationCode({ userAttributeKey: 'email' })
      setMessage('A verification code has been sent to your email.')
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await confirmUserAttribute({ userAttributeKey: 'email', confirmationCode: code.trim() })
      await fetchAuthSession({ forceRefresh: true })
      await auth.refresh()
      navigate('/dashboard', { replace: true })
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <AuthShell
      title="Verify your email"
      subtitle={`Verify ${auth.email || 'your email'} before accessing protected features.`}
    >
      <form className="stack" onSubmit={submit}>
        <button type="button" className="button-secondary" disabled={busy} onClick={() => void send()}>
          Send verification code
        </button>
        {message && (
          <div className="success" role="status">
            {message}
          </div>
        )}
        <label>
          Verification code
          <input
            value={code}
            onChange={e => setCode(e.target.value)}
            required
            inputMode="numeric"
            autoComplete="one-time-code"
          />
        </label>
        <ErrorMessage message={error} />
        <button disabled={busy}>{busy ? 'Verifying…' : 'Verify email'}</button>
      </form>
    </AuthShell>
  )
}
function ForgotPassword() {
  const [email, setEmail] = useState(''),
    [code, setCode] = useState(''),
    [password, setPassword] = useState('')
  const [stage, setStage] = useState<'request' | 'confirm' | 'complete'>('request'),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false)
  const request = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await resetPassword({ username: email.trim() })
      setStage('confirm')
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  const confirm = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await confirmResetPassword({ username: email.trim(), confirmationCode: code.trim(), newPassword: password })
      setStage('complete')
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <AuthShell title="Reset password" subtitle="Recover access using an email verification code.">
      {stage === 'complete' ? (
        <div className="success">
          Password updated. <Link to="/login">Return to sign in</Link>.
        </div>
      ) : (
        <form className="stack" onSubmit={stage === 'request' ? request : confirm}>
          {stage === 'request' ? (
            <label>
              Email address
              <input type="email" required value={email} onChange={e => setEmail(e.target.value)} />
            </label>
          ) : (
            <>
              <p className="notice">
                If an account exists for {email.trim() || 'this email'}, a code has been sent. No email after a few
                minutes? Check the address, or <Link to="/signup">create an account</Link>.
              </p>
              <label>
                Code from email
                <input required value={code} onChange={e => setCode(e.target.value)} />
              </label>
              <label>
                New password
                <input
                  type="password"
                  required
                  minLength={8}
                  autoComplete="new-password"
                  value={password}
                  onChange={e => setPassword(e.target.value)}
                />
              </label>
            </>
          )}
          <ErrorMessage message={error} />
          <button disabled={busy}>{stage === 'request' ? 'Send reset code' : 'Set new password'}</button>
        </form>
      )}
      <p className="small">
        <Link to="/login">Back to login</Link>
      </p>
    </AuthShell>
  )
}
function Protected({ children }: { children: ReactNode }) {
  const auth = useAuth()
  if (auth.checking) return <div className="loading">Checking your session…</div>
  if (!auth.signedIn) return <Navigate to="/login" replace />
  if (!auth.emailVerified) return <Navigate to="/verify-email" replace />
  return <>{children}</>
}
function SignedInOnly({ children }: { children: ReactNode }) {
  const auth = useAuth()
  if (auth.checking) return <div className="loading">Checking your session…</div>
  return auth.signedIn ? <>{children}</> : <Navigate to="/login" replace />
}
function Layout() {
  const auth = useAuth(),
    navigate = useNavigate(),
    location = useLocation(),
    [error, setError] = useState('')
  const [searchMenuOpen, setSearchMenuOpen] = useState(location.pathname === '/search')
  const navRef = useRef<HTMLElement | null>(null)
  const [indicator, setIndicator] = useState({ top: 0, height: 0 })
  useEffect(() => {
    setSearchMenuOpen(location.pathname === '/search')
  }, [location.pathname])
  const tabParam = new URLSearchParams(location.search).get('tab')
  const activeSearchTab = tabParam === 'thumbnail' || tabParam === 'uploaded-file' ? tabParam : 'tags'
  useLayoutEffect(() => {
    const nav = navRef.current
    if (!nav) return
    const updateIndicator = () => {
      const activeItem = nav.querySelector<HTMLElement>('.sidebar-nav-item.active')
      if (!activeItem) return
      const top = activeItem.offsetTop
      const height = activeItem.offsetHeight
      setIndicator(current => (current.top === top && current.height === height ? current : { top, height }))
    }
    updateIndicator()
    const observer = new ResizeObserver(updateIndicator)
    observer.observe(nav)
    const submenu = nav.querySelector<HTMLElement>('.sidebar-submenu')
    if (submenu) observer.observe(submenu)
    return () => observer.disconnect()
  }, [location.pathname, searchMenuOpen])
  const toggleSearchMenu = () => {
    if (location.pathname !== '/search') {
      navigate('/search?tab=tags')
      setSearchMenuOpen(true)
    } else {
      setSearchMenuOpen(open => !open)
    }
  }
  const logout = async () => {
    if (DEMO) markSignedOut()
    try {
      await auth.logout()
      navigate('/login', { replace: true })
    } catch {
      setError('Could not contact Cognito to complete global sign-out. Check your connection and try again.')
    }
  }
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <Link className="logo" to="/dashboard">
          <span className="brand-icon">✳</span> Aussie<span>EcoGuard</span>
        </Link>
        <p className="nav-label">WORKSPACE</p>
        <nav ref={navRef}>
          <span
            className="nav-active-indicator"
            aria-hidden="true"
            style={{ transform: `translateY(${indicator.top}px)`, height: `${indicator.height}px` }}
          />
          <NavLink className="sidebar-nav-item" to="/dashboard">
            Overview
          </NavLink>
          <NavLink className="sidebar-nav-item" to="/upload">
            Upload
          </NavLink>
          <button
            type="button"
            className={`sidebar-nav-item sidebar-nav-toggle ${location.pathname === '/search' ? 'active' : ''}`}
            onClick={toggleSearchMenu}
            aria-expanded={searchMenuOpen}
            aria-controls="search-submenu"
          >
            <span>Search</span>
            <span className={`sidebar-chevron ${searchMenuOpen ? 'open' : ''}`} aria-hidden="true" />
          </button>
          <div
            className={`sidebar-submenu ${searchMenuOpen ? 'open' : ''}`}
            id="search-submenu"
            aria-hidden={!searchMenuOpen}
          >
            <div className="sidebar-submenu-inner">
              <Link
                to="/search?tab=tags"
                className={activeSearchTab === 'tags' ? 'active' : ''}
                aria-current={activeSearchTab === 'tags' ? 'page' : undefined}
              >
                Tags
              </Link>
              <Link
                to="/search?tab=thumbnail"
                className={activeSearchTab === 'thumbnail' ? 'active' : ''}
                aria-current={activeSearchTab === 'thumbnail' ? 'page' : undefined}
              >
                Thumbnail URL
              </Link>
              <Link
                to="/search?tab=uploaded-file"
                className={activeSearchTab === 'uploaded-file' ? 'active' : ''}
                aria-current={activeSearchTab === 'uploaded-file' ? 'page' : undefined}
              >
                Uploaded file
              </Link>
            </div>
          </div>
          <NavLink className="sidebar-nav-item" to="/manage">
            Manage my uploads
          </NavLink>
          <NavLink className="sidebar-nav-item" to="/results">
            Results
          </NavLink>
          <NavLink className="sidebar-nav-item" to="/lost-pet">
            Lost pet
          </NavLink>
          <NavLink className="sidebar-nav-item" to="/chat">
            Chatbot
          </NavLink>
          <NavLink className="sidebar-nav-item" to="/subscriptions">
            Alerts
          </NavLink>
          <NavLink className="sidebar-nav-item" to="/profile">
            Profile & security
          </NavLink>
        </nav>
        <div className="sidebar-bottom">
          <span className="mini-label">Signed in</span>
          <strong>{auth.email}</strong>
          <button className="button-secondary" onClick={() => void logout()}>
            Sign out
          </button>
          <ErrorMessage message={error} />
        </div>
      </aside>
      <div className="workspace">
        <DemoBanner />
        <header className="topbar">
          <span>Wildlife media intelligence</span>
          <span className="pill">Secure session</span>
        </header>
        <main className="content" key={location.pathname}>
          <Outlet />
        </main>
      </div>
    </div>
  )
}
function Dashboard() {
  return (
    <>
      <div className="eyebrow">AUSSIE ECOGUARD</div>
      <h1>Welcome to your workspace</h1>
      <p className="lead">Your identity is authenticated with AWS Cognito, and these pages require a valid session.</p>
      <div className="tiles">
        <Link className="tile" to="/upload">
          <span>01</span>
          <h3>Upload media</h3>
          <p>Secure presigned S3 uploads with duplicate detection</p>
        </Link>
        <Link className="tile" to="/search">
          <span>02</span>
          <h3>Search wildlife</h3>
          <p>Search species, inspect thumbnails and manage tags</p>
        </Link>
        <Link className="tile" to="/profile">
          <span>03</span>
          <h3>Security check</h3>
          <p>Test your authenticated AWS /me endpoint</p>
        </Link>
      </div>
    </>
  )
}
function Profile() {
  const auth = useAuth(),
    [awsData, setAwsData] = useState(''),
    [gcpData, setGcpData] = useState(''),
    [error, setError] = useState(''),
    [loading, setLoading] = useState(false)
  const testAws = async () => {
    setLoading(true)
    setError('')
    setAwsData('')
    try {
      const result = await authenticatedGet('/me')
      setAwsData(`HTTP ${result.status}\n${JSON.stringify(result.body, null, 2)}`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }
  const testGcp = async () => {
    setLoading(true)
    setError('')
    setGcpData('')
    try {
      const result = await gcpWhoami()
      setGcpData(`HTTP 200\n${JSON.stringify(result, null, 2)}`)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setLoading(false)
    }
  }
  return (
    <>
      <div className="eyebrow">AUTHENTICATION</div>
      <h1>Profile & security</h1>
      <p className="lead">
        Your account: <strong>{auth.email}</strong>
      </p>
      <div className="two-panels">
        <div className="panel">
          <h3>AWS authorisation</h3>
          <p>
            Send the raw Cognito ID token to the protected API Gateway <code>GET /me</code> endpoint.
          </p>
          <button disabled={loading} onClick={() => void testAws()}>
            {loading ? 'Testing…' : 'Test AWS /me'}
          </button>
          {awsData && <pre className="result">{awsData}</pre>}
        </div>
        <div className="panel">
          <h3>GCP cross-cloud authorisation</h3>
          <p>
            Send the same Cognito ID token with the <code>Bearer</code> prefix to Cloud Run <code>GET /whoami</code>.
          </p>
          <button disabled={loading} onClick={() => void testGcp()}>
            {loading ? 'Testing…' : 'Test GCP /whoami'}
          </button>
          {gcpData && <pre className="result">{gcpData}</pre>}
        </div>
      </div>
      <ErrorMessage message={error} />
      <p className="small">
        Browser route guards are for navigation. AWS and GCP independently verify requests. Signed media links remain
        valid until expiry.
      </p>
    </>
  )
}
function Root() {
  const auth = useAuth()
  return <Navigate to={auth.signedIn ? (auth.emailVerified ? '/dashboard' : '/verify-email') : '/login'} replace />
}
export default function App() {
  const auth = useAuth()
  if (!configured)
    return (
      <div className="config-error">
        <h1>AussieEcoGuard needs configuration</h1>
        <p>
          Copy <code>web/.env.example</code> to <code>web/.env</code>, supply the Cognito user pool, web client and API
          URL from CloudFormation, then restart the dev server.
        </p>
      </div>
    )
  return (
    <Routes>
      <Route path="/" element={auth.checking ? <div className="loading">Checking your session…</div> : <Root />} />
      <Route path="/login" element={auth.signedIn ? <Navigate to="/dashboard" replace /> : <Login />} />
      <Route path="/signup" element={auth.signedIn ? <Navigate to="/dashboard" replace /> : <Signup />} />
      <Route path="/forgot-password" element={<ForgotPassword />} />
      <Route
        path="/verify-email"
        element={
          <SignedInOnly>
            <VerifyEmail />
          </SignedInOnly>
        }
      />
      <Route
        element={
          <Protected>
            <Layout />
          </Protected>
        }
      >
        <Route path="/dashboard" element={<Dashboard />} />
        <Route path="/upload" element={<UploadPage />} />
        <Route path="/search" element={<SearchPage />} />
        <Route path="/manage" element={<ManageMyUploadPage />} />
        <Route path="/results" element={<ResultsPage />} />
        <Route path="/search-by-file" element={<Navigate to="/search?tab=uploaded-file" replace />} />
        <Route path="/lost-pet" element={<LostPetPage />} />
        <Route path="/chat" element={<ChatbotPage />} />
        <Route path="/subscriptions" element={<SubscriptionsPage />} />
        <Route path="/profile" element={<Profile />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}
