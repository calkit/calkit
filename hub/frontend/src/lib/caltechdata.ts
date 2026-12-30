// Functionality for connecting CaltechDATA with OAuth

import { UsersService } from "../client"

const CALTECHDATA_OAUTH_STATE_KEY = "caltechdata_oauth_state"
const CALTECHDATA_OAUTH_REDIRECT_KEY = "caltechdata_oauth_redirect_uri"

// Generate a single-use OAuth `state` for CSRF protection
const createCaltechDataOAuthState = (): string => {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  const state = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(
    "",
  )
  sessionStorage.setItem(CALTECHDATA_OAUTH_STATE_KEY, state)
  return state
}

// Send the browser to CaltechDATA to connect; the backend builds the URL,
// since it holds the client ID
export const startCaltechDataAuth = async () => {
  const response = await UsersService.postUserCaltechdataAuthStart({
    caltechDataAuthStartRequest: { state: createCaltechDataOAuthState() },
  })
  // The code exchange must repeat the redirect URI the backend chose
  sessionStorage.setItem(
    CALTECHDATA_OAUTH_REDIRECT_KEY,
    response.data.redirect_uri,
  )
  location.href = response.data.authorize_url
}

// Read and clear what was stored when the flow started. Single-use.
export const consumeCaltechDataOAuthState = (): {
  state: string | null
  redirectUri: string | null
} => {
  const state = sessionStorage.getItem(CALTECHDATA_OAUTH_STATE_KEY)
  const redirectUri = sessionStorage.getItem(CALTECHDATA_OAUTH_REDIRECT_KEY)
  sessionStorage.removeItem(CALTECHDATA_OAUTH_STATE_KEY)
  sessionStorage.removeItem(CALTECHDATA_OAUTH_REDIRECT_KEY)
  return { state, redirectUri }
}
