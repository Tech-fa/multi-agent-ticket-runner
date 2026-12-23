// The API client: same-origin fetch with the session cookie, the CSRF token on every change, and
// {"error"} turned into an ApiError whose message is meant for the person.

import type { Session } from './types'

export class ApiError extends Error {
  status: number
  body: Record<string, unknown>

  constructor(status: number, message: string, body: Record<string, unknown> = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
}

let csrf: string | null = null
let onUnauthorized: () => void = () => {
  if (window.location.pathname !== '/login') {
    window.location.assign('/login')
  }
}

/** The router registers a handler so a 401 navigates to /login without a reload. */
export function setUnauthorizedHandler(handler: () => void): void {
  onUnauthorized = handler
}

export function rememberSession(session: Session): Session {
  csrf = session.csrf
  return session
}

export async function getSession(): Promise<Session> {
  const res = await fetch('/api/session', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
  const body = await parse(res)
  if (!res.ok) {
    throw new ApiError(res.status, errorText(body, res.status), body)
  }
  return rememberSession(body as unknown as Session)
}

/** A GET that never sends a 401 to the sign-in redirect: public boards and share links. */
export async function publicGet<T>(path: string): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
  } catch {
    throw new ApiError(0, 'The API could not be reached.')
  }
  const data = await parse(res)
  if (!res.ok) {
    throw new ApiError(res.status, errorText(data, res.status), data)
  }
  return data as T
}

async function token(): Promise<string> {
  if (csrf === null) {
    await getSession()
  }
  return csrf ?? ''
}

async function parse(res: Response): Promise<Record<string, unknown>> {
  const type = res.headers.get('content-type') ?? ''
  if (!type.includes('application/json')) {
    const text = await res.text().catch(() => '')
    return text === '' ? {} : { error: text.slice(0, 300) }
  }
  try {
    const data: unknown = await res.json()
    return data !== null && typeof data === 'object' ? (data as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

function errorText(body: Record<string, unknown>, status: number): string {
  if (typeof body.error === 'string' && body.error !== '') {
    return body.error
  }
  if (status === 502 || status === 504) {
    return 'The API is not running.'
  }
  return 'That did not work (' + status + ').'
}

type Method = 'GET' | 'POST' | 'PUT' | 'DELETE'

interface Options {
  /** JSON body, or FormData for multipart. */
  body?: unknown
  query?: Record<string, string | number | undefined | null>
}

function withQuery(path: string, query?: Options['query']): string {
  if (!query) {
    return path
  }
  const params = new URLSearchParams()
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== '') {
      params.set(k, String(v))
    }
  }
  const qs = params.toString()
  return qs === '' ? path : path + (path.includes('?') ? '&' : '?') + qs
}

async function send(method: Method, path: string, opts: Options, retried: boolean): Promise<unknown> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  let body: BodyInit | undefined
  if (opts.body instanceof FormData) {
    body = opts.body
  } else if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(opts.body)
  }
  if (method !== 'GET') {
    headers['X-CSRF-Token'] = await token()
  }
  let res: Response
  try {
    res = await fetch(withQuery(path, opts.query), { method, headers, body, credentials: 'same-origin' })
  } catch {
    throw new ApiError(0, 'The API could not be reached.')
  }
  const data = await parse(res)
  if (res.ok) {
    return data
  }
  if (res.status === 401 && !path.startsWith('/api/session')) {
    csrf = null
    onUnauthorized()
  }
  // The token changes on login and logout (maybe in another tab): fetch it again and retry once.
  if (res.status === 403 && method !== 'GET' && !retried) {
    csrf = null
    return send(method, path, opts, true)
  }
  throw new ApiError(res.status, errorText(data, res.status), data)
}

export const api = {
  get: <T>(path: string, query?: Options['query']) => send('GET', path, { query }, false) as Promise<T>,
  post: <T>(path: string, body?: unknown, query?: Options['query']) => send('POST', path, { body, query }, false) as Promise<T>,
  put: <T>(path: string, body?: unknown) => send('PUT', path, { body }, false) as Promise<T>,
  del: <T>(path: string, query?: Options['query']) => send('DELETE', path, { query }, false) as Promise<T>,
}

export async function login(username: string, password: string): Promise<Session> {
  return rememberSession(await api.post<Session>('/api/session/login', { username, password }))
}

export async function logout(): Promise<Session> {
  return rememberSession(await api.post<Session>('/api/session/logout'))
}

/** Where the "Sign in with GitHub" link goes. The server sends the browser back to `next` afterwards. */
export function githubStartUrl(next: string): string {
  return '/api/auth/github/start?' + new URLSearchParams({ next }).toString()
}

export function messageOf(error: unknown): string {
  if (error instanceof Error) {
    return error.message
  }
  return 'That did not work.'
}

/** A path segment, encoded. */
export function seg(value: string | number): string {
  return encodeURIComponent(String(value))
}
