import { Amplify } from 'aws-amplify'

const userPoolId = import.meta.env.VITE_COGNITO_USER_POOL_ID?.trim() || ''
const userPoolClientId = import.meta.env.VITE_COGNITO_WEB_CLIENT_ID?.trim() || ''
export const apiUrl = (import.meta.env.VITE_AWS_API_URL || '').trim().replace(/\/$/, '')
export const gcpUrl = (import.meta.env.VITE_GCP_API_URL || '').trim().replace(/\/$/, '')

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
