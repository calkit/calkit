// Functionality for working with Google OAuth and its file picker

const GOOGLE_OAUTH_STATE_KEY = "google_oauth_state"
const GOOGLE_OAUTH_SELECT_KEY = "google_oauth_select_file"

// Generate a fresh, unguessable OAuth `state`, persisting it in sessionStorage
// so the /auth/google callback can confirm the response belongs to a flow this
// browser started (CSRF protection). Returns the value to send to Google.
// `selectFileId` is a file to select in Google's picker once it's connected.
export const createGoogleOAuthState = (selectFileId?: string): string => {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  const state = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(
    "",
  )
  sessionStorage.setItem(GOOGLE_OAUTH_STATE_KEY, state)
  // Not one left from a flow that was abandoned
  sessionStorage.removeItem(GOOGLE_OAUTH_SELECT_KEY)
  if (selectFileId) {
    sessionStorage.setItem(GOOGLE_OAUTH_SELECT_KEY, selectFileId)
  }
  return state
}

// Read and clear the state stored by createGoogleOAuthState. Single-use.
export const consumeGoogleOAuthState = (): string | null => {
  const state = sessionStorage.getItem(GOOGLE_OAUTH_STATE_KEY)
  sessionStorage.removeItem(GOOGLE_OAUTH_STATE_KEY)
  return state
}

// Read and clear the file to select now that Google is connected, if any
export const consumeGoogleFileToSelect = (): string | undefined => {
  const fileId = sessionStorage.getItem(GOOGLE_OAUTH_SELECT_KEY)
  sessionStorage.removeItem(GOOGLE_OAUTH_SELECT_KEY)
  return fileId ?? undefined
}

// Google OAuth authorization endpoint
export const getGoogleAuthUrl = () => {
  return "https://accounts.google.com/o/oauth2/v2/auth"
}

export const getGoogleRedirectUri = () => {
  const apiUrl = String(import.meta.env.VITE_API_URL)
  if (apiUrl.includes("localhost")) {
    return "http://localhost:5173/auth/google"
  }
  if (apiUrl.includes("staging")) {
    return "https://staging.calkit.io/auth/google"
  }
  return "https://calkit.io/auth/google"
}

// Send the browser to Google to authorize. The callback lands on /auth/google,
// which signs the user in (creating the account if needed) or, when already
// signed in, connects Google to the existing account.
export const startGoogleOAuth = (): void => {
  const params = new URLSearchParams({
    client_id: String(import.meta.env.VITE_GOOGLE_CLIENT_ID),
    redirect_uri: getGoogleRedirectUri(),
    response_type: "code",
    scope: "openid email profile",
    state: createGoogleOAuthState(),
    access_type: "offline",
    prompt: "consent",
    // So the token also keeps what was granted before, e.g., Drive access
    include_granted_scopes: "true",
  })
  location.href = `${getGoogleAuthUrl()}?${params.toString()}`
}

// What Calkit can export, so the picker shows only these
const PICKER_MIME_TYPES = [
  "application/vnd.google-apps.presentation",
  "application/vnd.google-apps.drawing",
  "application/vnd.google-apps.document",
  "application/vnd.google-apps.spreadsheet",
]

const loadPickerApi = (): Promise<any> =>
  new Promise((resolve, reject) => {
    const w = window as any
    const load = () =>
      w.gapi.load("picker", {
        callback: () => resolve(w.google.picker),
        onerror: () => reject(new Error("Failed to load Google's picker")),
      })
    if (w.gapi) {
      load()
      return
    }
    const script = document.createElement("script")
    script.src = "https://apis.google.com/js/api.js"
    script.onload = load
    script.onerror = () => reject(new Error("Failed to load Google's picker"))
    document.body.appendChild(script)
  })

export interface PickedGoogleFile {
  id: string
  name: string
}

// Open Google's file picker over the page, so files selected in it can be
// opened by Calkit, which only has access to files it made or that were
// selected for it. A `fileId`, e.g., from the CLI, is shown on its own.
export const openGooglePicker = async ({
  accessToken,
  apiKey,
  appId,
  fileId,
  onPicked,
}: {
  accessToken: string
  apiKey: string
  appId: string
  fileId?: string
  onPicked: (files: PickedGoogleFile[]) => void
}): Promise<void> => {
  const picker = await loadPickerApi()
  const view = new picker.DocsView(picker.ViewId.DOCS)
    .setMode(picker.DocsViewMode.LIST)
    .setMimeTypes(PICKER_MIME_TYPES.join(","))
  if (fileId) {
    view.setFileIds(fileId)
  }
  new picker.PickerBuilder()
    .addView(view)
    .enableFeature(picker.Feature.MULTISELECT_ENABLED)
    .setOAuthToken(accessToken)
    .setDeveloperKey(apiKey)
    .setAppId(appId)
    .setCallback((data: any) => {
      if (data.action === picker.Action.PICKED) {
        onPicked(
          data.docs.map((d: any) => ({
            id: String(d.id),
            name: String(d.name),
          })),
        )
      }
    })
    .build()
    .setVisible(true)
}
