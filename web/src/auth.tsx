import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { fetchAuthSession, fetchUserAttributes, getCurrentUser, signOut } from 'aws-amplify/auth'
import { apiUrl, configured } from './config'
import { UNAUTHORIZED_EVENT } from './api'

type AuthState = { checking: boolean; signedIn: boolean; emailVerified: boolean; email: string }
type AuthContextValue = AuthState & { refresh: () => Promise<void>; logout: () => Promise<void> }
const AuthContext = createContext<AuthContextValue | undefined>(undefined)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ checking: true, signedIn: false, emailVerified: false, email: '' })

  const refresh = useCallback(async () => {
    if (!configured) {
      setState({ checking: false, signedIn: false, emailVerified: false, email: '' })
      return
    }
    try {
      await getCurrentUser()
      const attributes = await fetchUserAttributes()
      setState({
        checking: false,
        signedIn: true,
        emailVerified: attributes.email_verified === 'true',
        email: attributes.email || '',
      })
    } catch {
      setState({ checking: false, signedIn: false, emailVerified: false, email: '' })
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  // Amplify keeps the tokens in localStorage, so signing out in another tab removes them here too, but this
  // tab's React state would not notice. Check the stored session when another tab changes it, when this tab
  // regains focus and when an API call is refused with 401; a failed check (offline) never signs anyone out.
  useEffect(() => {
    if (!configured) return
    const recheck = async () => {
      try {
        const session = await fetchAuthSession()
        if (!session.tokens)
          setState(s => (s.signedIn ? { checking: false, signedIn: false, emailVerified: false, email: '' } : s))
      } catch {
        /* keep the current state */
      }
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') void recheck()
    }
    window.addEventListener('storage', recheck)
    window.addEventListener('focus', recheck)
    window.addEventListener(UNAUTHORIZED_EVENT, recheck)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.removeEventListener('storage', recheck)
      window.removeEventListener('focus', recheck)
      window.removeEventListener(UNAUTHORIZED_EVENT, recheck)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [])

  const logout = useCallback(async () => {
    try {
      await signOut({ global: true })
    } finally {
      setState({ checking: false, signedIn: false, emailVerified: false, email: '' })
    }
  }, [])

  const value = useMemo(() => ({ ...state, refresh, logout }), [state, refresh, logout])
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be within AuthProvider')
  return ctx
}

export async function authenticatedGet(path: string): Promise<{ status: number; body: unknown }> {
  const session = await fetchAuthSession()
  const token = session.tokens?.idToken?.toString() // AWS API Gateway REST Cognito authorizer expects ID token
  if (!token) throw new Error('Please sign in first.')
  const response = await fetch(`${apiUrl}${path}`, { headers: { Authorization: token } })
  let body: unknown
  try {
    body = await response.json()
  } catch {
    body = { message: 'Unexpected API response.' }
  }
  return { status: response.status, body }
}
