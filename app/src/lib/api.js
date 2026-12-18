import { writable } from 'svelte/store'

import { client } from './generated/client.gen'
import { endMySession, refreshTokens as refreshCall } from './generated/sdk.gen'
import { pushToast } from './toasts.js'

const ACCESS_KEY = 'ht.access'
const REFRESH_KEY = 'ht.refresh'

/**
 * Whether a session is currently held.
 *
 * A store rather than a plain localStorage read, because components need to
 * re-render the moment a session starts or ends.
 */
export const signedIn = writable(Boolean(localStorage.getItem(ACCESS_KEY)))

/** Read the stored access token, or null when signed out. */
function accessToken() {
  return localStorage.getItem(ACCESS_KEY)
}

/**
 * Read the stored access token's claims, unverified.
 *
 * @returns {Record<string, unknown>|null} The claims, or null when there is no
 *   readable token.
 */
function tokenClaims() {
  const token = accessToken()
  if (!token) return null
  try {
    const [, body] = token.split('.')
    return JSON.parse(atob(body.replace(/-/g, '+').replace(/_/g, '/')))
  } catch {
    return null
  }
}

/**
 * Whose token this is, read from the token itself.
 *
 * Not a substitute for asking the server — nothing is authorised on the
 * strength of this — but the device has to know whose snapshot it is holding
 * *before* it restores any of it, and a round trip is exactly what it does not
 * have at that moment.
 *
 * @returns {number|null} The account id, or null when there is no readable token.
 */
export function tokenHolder() {
  const id = Number(tokenClaims()?.sub)
  return Number.isInteger(id) ? id : null
}

/**
 * Which sign-in this device holds, read from the token: what a sign-out asks
 * the server to end.
 *
 * @returns {number|null} The session id, or null when there is no readable token.
 */
export function sessionId() {
  const id = tokenClaims()?.sid
  return Number.isInteger(id) ? id : null
}

/** Persist a freshly issued token pair and mark the session as active. */
export function storeTokens({ access_token, refresh_token }) {
  localStorage.setItem(ACCESS_KEY, access_token)
  if (refresh_token) localStorage.setItem(REFRESH_KEY, refresh_token)
  signedIn.set(true)
}

/**
 * How long a sign-out waits for the server to end its session.
 *
 * Bounded, as everything a sign-out sends is: a connection that neither
 * answers nor fails must not hold the press.
 */
const END_SESSION_WAIT = 5000

/**
 * Ask the server to end this device's sign-in, before its tokens are dropped.
 *
 * Best effort, as the push purge before it is. Offline, the sign-out still
 * happens here; the session expires on its own, or another device ends it
 * from Settings.
 *
 * @returns {Promise<void>}
 */
export async function endThisSession() {
  const sid = sessionId()
  if (sid === null) return
  try {
    await unwrap(() =>
      endMySession({ path: { session_id: sid }, signal: AbortSignal.timeout(END_SESSION_WAIT) })
    )
  } catch {
    // Never block a sign-out: leaving is what the person asked for.
  }
}

/** Forget every stored token and mark the session as ended. */
export function clearTokens() {
  localStorage.removeItem(ACCESS_KEY)
  localStorage.removeItem(REFRESH_KEY)
  signedIn.set(false)
}

/**
 * Trade the stored refresh token for a new pair.
 *
 * The reply carries the refresh token that replaces the one sent, which the
 * server answers again only for a minute. Tabs share the stored pair, so a tab
 * that refreshes a moment after another simply sends the newer one, and two
 * that race send the same one within that minute.
 *
 * Only a 401 is a refusal. No answer at all — a lost signal, a reload cutting
 * the request off — and a server error say nothing about the token, which may
 * well still be good: read as refusals, they cleared the tokens every tab of
 * the browser shares.
 *
 * @returns {Promise<boolean>} True when a usable access token is now stored,
 *   false when the server refused the refresh token.
 * @throws {Error} When the server could not be reached or failed to answer;
 *   carries `.status` for the latter.
 */
async function ensureFreshToken() {
  const refresh_token = localStorage.getItem(REFRESH_KEY)
  if (!refresh_token) return false
  const { data, error, response } = await refreshCall({ body: { refresh_token }, auth: false })
  if (!response) throw new Error(UNREACHABLE)
  if (response.status === 401) return false
  if (!response.ok) {
    const failure = new Error(describeFailure(error, response.status))
    failure.status = response.status
    throw failure
  }
  storeTokens(data)
  return true
}

/** What a request that never reached a server fails with; `quietly` reads it as offline. */
export const UNREACHABLE = 'Could not reach the server. Check your connection.'

/**
 * Turn an error body into one sentence a person can act on.
 *
 * A handler raising HTTPException puts a string in `detail`, but a failed
 * schema validation puts a *list* of `{loc, msg}` objects there instead.
 * Passing that list to `new Error()` yields "[object Object]", which tells the
 * reader nothing about which field was wrong.
 */
function describeFailure(payload, status) {
  const detail = payload?.detail
  if (typeof detail === 'string' && detail) return detail

  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((problem) => {
        // `loc` is ["body", "password"]; the field name is the informative part.
        const field = Array.isArray(problem.loc)
          ? problem.loc.filter((part) => part !== 'body').join('.')
          : ''
        return field ? `${field}: ${problem.msg ?? 'is not valid'}` : problem.msg
      })
      .join('; ')
  }

  return `Request failed (${status})`
}

// Every generated call carries the bearer token, so no call site handles auth.
client.setConfig({ auth: () => accessToken() ?? undefined })

/**
 * Whether this device is holding writes the server has not taken.
 *
 * Injected rather than imported: `sync.js` reads this module, and asking it a
 * question from here would be a cycle. It is a question about the app's state,
 * which the app answers.
 */
let holdingWrites = null

/**
 * Tell this module how to find out whether a queue is waiting.
 *
 * @param {() => boolean} ask
 */
export function whenHoldingWrites(ask) {
  holdingWrites = ask
}

let refreshing = null

/**
 * Refresh at most once at a time, however many calls hit 401 together.
 *
 * Rejects, for every caller sharing it, when the refresh got no answer or a
 * server error rather than a refusal (see `ensureFreshToken`).
 *
 * Exported for `sync.js`'s own queue drain, which talks to the same endpoint
 * this refreshes the token for but cannot go through `unwrap` — it needs the
 * raw response to tell a merge from a conflict, where `unwrap` would just
 * throw. An access token is only good for an hour by default, so without this
 * a queue flushing after a quiet stretch read an ordinary, silently-fixable
 * expiry as the server refusing the device outright.
 *
 * @returns {Promise<boolean>} True when a usable access token is now stored.
 */
export function refreshOnce() {
  refreshing ??= ensureFreshToken().finally(() => {
    refreshing = null
  })
  return refreshing
}

/**
 * Run a generated SDK call, refreshing the session once if it has expired.
 *
 * Takes a function rather than a promise so the call can simply be made again
 * after a refresh, with no need to reconstruct its arguments.
 *
 * The thrown Error carries the response status as `.status`, so a caller that
 * needs to tell one failure from another - a rate-limited login from a wrong
 * password - can do so without matching on the message text.
 *
 * @param {() => Promise<{data?: unknown, error?: unknown, response: Response}>} call
 * @returns {Promise<unknown>} The response body, or null for a 204.
 */
export async function unwrap(call) {
  // A 401 means "your session ended" only if there was a session. Signing in
  // with the wrong password is also a 401, and treating that as an expiry
  // redirected the login page to itself - reloading away the very message
  // that was meant to explain the failure.
  const hadSession = Boolean(localStorage.getItem(REFRESH_KEY) || accessToken())
  let { data, error, response } = await call()

  // A request that never reached a server - the process stopped, the network
  // dropped - resolves with no response at all. Every check below reads one, so
  // this has to be answered first, and answered as the connection failure it is.
  if (!response) throw new Error(UNREACHABLE)

  if (response.status === 401 && hadSession) {
    // A refresh that got no answer rejects out of here, as unreachable, before
    // anything below can take it for a refusal and clear the tokens.
    if (await refreshOnce()) {
      ;({ data, error, response } = await call())
    }
    if (response.status === 401) {
      // A device holding writes nobody else has is not sent back to the login
      // page: doing that clears the tokens, and the queue's only route back to
      // the server is signing in as the same account. The badge says what has
      // happened and the sign-in form is a tap away, with everything intact.
      //
      // The queue itself is never cleared here, whichever branch runs. Only
      // tokens are.
      if (holdingWrites?.()) {
        const refused = new Error('Sign in again to sync the changes on this device')
        refused.status = 401
        throw refused
      }
      // Replace rather than push: the expired page must not stay in history, or
      // Back lands on it, 401s again and bounces forward to login for ever.
      clearTokens()
      // Carrying where it was, so signing in again returns there rather than
      // to the landing page. The form checks it is one of this app's own paths.
      const here = window.location.pathname + window.location.search
      window.location.replace(
        window.location.pathname === '/login' ? here : `/login?next=${encodeURIComponent(here)}`
      )
      throw new Error('Session expired')
    }
  }

  if (!response.ok) {
    const failure = new Error(describeFailure(error, response.status))
    failure.status = response.status
    throw failure
  }
  return response.status === 204 ? null : data
}

/** Run an SDK call, reporting any failure as a toast and returning null. */
export async function attempt(call) {
  try {
    return await unwrap(call)
  } catch (failure) {
    pushToast(failure.message)
    return null
  }
}
