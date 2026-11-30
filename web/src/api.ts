/** Shared API client. AWS Gateway uses raw Cognito ID JWT; GCP Cloud Run requires Bearer. */
import { fetchAuthSession } from 'aws-amplify/auth'
import { apiUrl, gcpUrl } from './config'

export type MediaFile = {
  sha256: string
  fileType?: string
  fileUrl?: string
  thumbnailUrl?: string
  fileSignedUrl?: string
  thumbnailSignedUrl?: string
  previewUrl?: string
  tags?: Record<string, number>
  createdAt?: string
  score?: number
}
export type FileSearch = {
  count: number
  files: MediaFile[]
  query?: unknown
  detectedTags?: Record<string, number>
  message?: string
  framesChecked?: number
}
export type LostPetMatch = { score?: number; file: MediaFile; pet?: Record<string, unknown> }
export type LostPetSearch = { count: number; matches: LostPetMatch[]; message?: string }

export class RequestError extends Error {
  constructor(
    public status: number,
    message: string,
    public payload?: unknown,
  ) {
    super(message)
    this.name = 'RequestError'
  }
}

export async function idToken(forceRefresh = false): Promise<string> {
  const session = forceRefresh ? await fetchAuthSession({ forceRefresh: true }) : await fetchAuthSession()
  const value = session.tokens?.idToken?.toString()
  if (!value) throw new Error('Please sign in to continue.')
  return value
}

export const UNAUTHORIZED_EVENT = 'ecoguard:unauthorized'

async function interpret<T>(response: Response): Promise<T> {
  const payload: unknown = await response.json().catch(() => null)
  // A 401 that survived the token refresh means the session is gone (e.g. signed out in another tab).
  if (response.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT))
  if (!response.ok) {
    const message =
      typeof payload === 'object' && payload !== null && 'message' in payload && typeof payload.message === 'string'
        ? payload.message
        : `Request failed (HTTP ${response.status}).`
    throw new RequestError(response.status, message, payload)
  }
  return payload as T
}

export async function awsGet<T>(path: string): Promise<T> {
  const send = async (token: string) => fetch(`${apiUrl}${path}`, { headers: { Authorization: token } })
  let response = await send(await idToken())
  // GET is read-only: refresh Cognito's ID token on expiry, then retry once.
  if (response.status === 401) response = await send(await idToken(true))
  return interpret<T>(response)
}

export async function awsPost<T>(path: string, data: unknown): Promise<T> {
  const body = JSON.stringify(data)
  const send = async (token: string) =>
    fetch(`${apiUrl}${path}`, {
      method: 'POST',
      headers: { Authorization: token, 'Content-Type': 'application/json' },
      body,
    })
  let response = await send(await idToken())
  // Only retry query operations. Never silently replay uploads, edits, deletes,
  // subscriptions or Lex chats, where an extra request could change state.
  if (response.status === 401 && path.startsWith('/query/')) response = await send(await idToken(true))
  return interpret<T>(response)
}

function gcpBase(): string {
  if (!gcpUrl) throw new Error('GCP URL not configured. Add VITE_GCP_API_URL to web/.env and restart Vite.')
  return gcpUrl
}

export async function gcpWhoami(): Promise<Record<string, unknown>> {
  const send = async (token: string) => fetch(`${gcpBase()}/whoami`, { headers: { Authorization: `Bearer ${token}` } })
  let response = await send(await idToken())
  // Retry once with a refreshed Cognito token if the short-lived ID token expired.
  if (response.status === 401) response = await send(await idToken(true))
  return interpret<Record<string, unknown>>(response)
}

export async function gcpFileSearch(
  path: '/search/by-file' | '/search/lost-pet',
  file: File,
  extra?: Record<string, string>,
): Promise<FileSearch | (LostPetSearch & { pet?: Record<string, unknown> })> {
  const token = await idToken()
  const form = new FormData()
  form.append('file', file, file.name)
  Object.entries(extra || {}).forEach(([key, value]) => {
    if (value) form.append(key, value)
  })
  const send = async (jwt: string) =>
    fetch(`${gcpBase()}${path}`, { method: 'POST', headers: { Authorization: `Bearer ${jwt}` }, body: form })
  let response = await send(token)
  // Search is read-only; retry once after token refresh if GCP rejected an expired token.
  if (response.status === 401) response = await send(await idToken(true))
  // Do not set Content-Type. The browser must construct the multipart boundary.
  return interpret(response)
}

export type UploadInit = {
  duplicate: boolean
  uploadUrl: string
  method: 'PUT'
  headers: Record<string, string>
  fileUrl: string
  key: string
  expiresIn: number
}
export type DuplicateResponse = { duplicate: true; message: string; fileUrl?: string; thumbnailUrl?: string }

const mimeByExt: Record<string, string> = {
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  png: 'image/png',
  webp: 'image/webp',
  bmp: 'image/bmp',
  mp4: 'video/mp4',
  mov: 'video/quicktime',
  avi: 'video/x-msvideo',
}
const allowed = new Set(Object.values(mimeByExt))
// Some browsers report BMP files with the older "x-ms-bmp" type.
const mimeAliases: Record<string, string> = { 'image/x-ms-bmp': 'image/bmp' }

export function supportedContentType(file: File): string {
  const ext = file.name.split('.').pop()?.toLowerCase() || ''
  const mime = mimeByExt[ext]
  const reported = mimeAliases[file.type] ?? file.type
  if (!mime || (reported && reported !== mime && !(ext === 'jpg' && reported === 'image/jpeg'))) {
    throw new Error('Unsupported file. Choose JPEG, PNG, WebP, BMP, MP4, MOV or AVI.')
  }
  if (!allowed.has(mime)) throw new Error('Unsupported file format.')
  return mime
}

/** Reject an image the browser itself cannot decode (corrupted, or another format under an image name). */
export async function assertReadableImage(file: File, contentType: string): Promise<void> {
  if (!contentType.startsWith('image/') || typeof createImageBitmap !== 'function') return
  try {
    ;(await createImageBitmap(file)).close()
  } catch {
    throw new Error('This image looks corrupted or is not a real image file, so it was not uploaded.')
  }
}

export type UploadStatus = {
  sha256: string
  status: 'PENDING' | 'READY' | 'INVALID'
  message?: string
  tags?: Record<string, number>
}

/** Wait (a little) for the background processing of an upload; resolves with the last status seen. */
export async function waitForProcessing(
  sha256: string,
  seconds: number,
  onUpdate?: (status: UploadStatus) => void,
): Promise<UploadStatus> {
  const deadline = Date.now() + seconds * 1000
  let last: UploadStatus = { sha256, status: 'PENDING' }
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 2000))
    try {
      last = await awsGet<UploadStatus>(`/uploads/${sha256}`)
    } catch {
      continue
    }
    onUpdate?.(last)
    if (last.status !== 'PENDING') break
  }
  return last
}

/** Open a file in a new tab through a fresh 60-second link, minted after the access check at click time. */
export async function openOriginal(sha256: string, kind: 'file' | 'thumbnail' = 'file'): Promise<void> {
  // Open the tab inside the click, then point it at the link: browsers block a window opened after an await.
  const tab = window.open('', '_blank')
  try {
    const { url } = await awsGet<{ url: string }>(`/query/link?sha=${sha256}&kind=${kind}`)
    if (!tab) {
      window.location.assign(url)
      return
    }
    tab.opener = null
    tab.location.href = url
  } catch (error) {
    tab?.close()
    throw error
  }
}

export async function uploadMedia(
  file: File,
  visibility: 'public' | 'private',
  progress: (stage: string) => void,
): Promise<{ duplicate: boolean; fileUrl?: string; thumbnailUrl?: string; sha256?: string }> {
  if (!file.size || file.size > 500 * 1024 * 1024) throw new Error('File must be between 1 byte and 500 MB.')
  const contentType = supportedContentType(file)
  await assertReadableImage(file, contentType)
  if (!globalThis.crypto?.subtle) throw new Error('SHA-256 requires a secure context (localhost or HTTPS).')
  progress('Calculating SHA-256 checksum…')
  const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
  const sha256 = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
  progress('Checking for duplicates and requesting secure upload URL…')
  let init: UploadInit
  try {
    init = await awsPost<UploadInit>('/uploads', {
      sha256,
      contentType,
      size: file.size,
      fileName: file.name,
      visibility,
    })
  } catch (error) {
    if (error instanceof RequestError && error.status === 409) {
      const duplicate = error.payload as DuplicateResponse
      return { duplicate: true, fileUrl: duplicate.fileUrl, thumbnailUrl: duplicate.thumbnailUrl }
    }
    throw error
  }
  progress('Uploading original media directly to S3…')
  // Upload headers must match exactly the signed response; do not send Cognito tokens to S3.
  const put = await fetch(init.uploadUrl, { method: 'PUT', headers: init.headers, body: file })
  if (!put.ok) throw new Error(`S3 upload failed (HTTP ${put.status}). Check bucket CORS, signature and your network.`)
  return { duplicate: false, fileUrl: init.fileUrl, sha256 }
}

export const NETWORK_MESSAGE = "Can't reach the server. Check your internet connection and try again."

export function errorMessage(error: unknown): string {
  // fetch() rejects with a bare TypeError ("Failed to fetch", "Load failed", "NetworkError...") when the
  // request got no answer at all: offline, blocked by CORS or the server is down.
  if (error instanceof TypeError) return NETWORK_MESSAGE
  return error instanceof Error ? error.message : 'The request failed. Please try again.'
}
