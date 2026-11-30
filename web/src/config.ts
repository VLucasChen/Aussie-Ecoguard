import { Amplify } from 'aws-amplify'

/** The demo build (VITE_DEMO=1) runs against a backend simulated in the browser (src/demo/backend.ts). */
export const DEMO = import.meta.env.VITE_DEMO === '1'

const userPoolId = DEMO ? 'ap-southeast-2_demo' : import.meta.env.VITE_COGNITO_USER_POOL_ID?.trim() || ''
const userPoolClientId = DEMO ? 'demo-client' : import.meta.env.VITE_COGNITO_WEB_CLIENT_ID?.trim() || ''
export const apiUrl = DEMO
  ? 'https://api.demo.invalid/dev'
  : (import.meta.env.VITE_AWS_API_URL || '').trim().replace(/\/$/, '')
export const gcpUrl = DEMO
  ? 'https://search.demo.invalid'
  : (import.meta.env.VITE_GCP_API_URL || '').trim().replace(/\/$/, '')

export const configured = Boolean(userPoolId && userPoolClientId && apiUrl)

if (userPoolId && userPoolClientId) {
  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId,
        userPoolClientId,
        loginWith: { email: true },
      },
    },
  })
}
