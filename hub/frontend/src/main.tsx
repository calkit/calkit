import { ChakraProvider } from "@chakra-ui/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import {
  RouterProvider,
  createBrowserHistory,
  createRouter,
} from "@tanstack/react-router"
import mixpanel from "mixpanel-browser"
import ReactDOM from "react-dom/client"

import { StrictMode } from "react"
import { client } from "./client/client.gen"
import NotFound from "./components/Common/NotFound"
import { initAnalytics, sensitivePropertyBlacklist } from "./lib/analytics"
import { forceRefreshAccessToken, getValidAccessToken } from "./lib/auth"
import { getAccessLinkTokenForPath } from "./lib/guestAccess"
import { reloadOnStaleChunk } from "./lib/staleChunks"
import { toBrowserPath, toRoutePath } from "./lib/subprojects"
import { routeTree } from "./routeTree.gen"
import theme from "./theme"

reloadOnStaleChunk(window)

client.setConfig({ baseURL: import.meta.env.VITE_API_URL })
// The token resolver needs the request URL to avoid refreshing recursively
// when requesting the refresh endpoint itself, so attach it with an axios
// interceptor rather than the client's auth callback.
client.instance.interceptors.request.use(async (config) => {
  const token = await getValidAccessToken(config.url)
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  // A link to a project, e.g., a reviewer's, goes with what's about it
  const linkToken = getAccessLinkTokenForPath(config.url)
  if (linkToken && !config.headers["X-Access-Link-Token"]) {
    config.headers["X-Access-Link-Token"] = linkToken
  }
  return config
})
// Tokens from before sign-in sessions existed have none, so actions that
// need one are refused until a refresh; refresh once and try again
client.instance.interceptors.response.use(undefined, async (error) => {
  const config = error.config
  if (
    error.response?.status === 403 &&
    error.response.data?.detail === "This requires signing in, not a token" &&
    config &&
    !config._sessionRetried
  ) {
    config._sessionRetried = true
    if (await forceRefreshAccessToken()) return client.instance(config)
  }
  throw error
})

const mixpanelToken = import.meta.env.VITE_MIXPANEL_TOKEN
mixpanel.init(mixpanelToken, {
  debug: String(import.meta.env.VITE_API_URL).startsWith("http://localhost"),
  // Page views are tracked in lib/analytics instead of automatically here, so
  // automated sessions can be tagged before any event is sent.
  track_pageview: false,
  persistence: "localStorage",
  // Mixpanel is initialized opted out, so it sends and stores nothing until
  // the visitor accepts analytics in the consent banner. Anonymous page views
  // are counted by the hub separately, without this SDK (see lib/analytics).
  opt_out_tracking_by_default: true,
  opt_out_persistence_by_default: true,
  // Our URLs can carry secrets, e.g., reset and invitation tokens, so Mixpanel
  // never receives the full current URL or referrer
  property_blacklist: sensitivePropertyBlacklist,
})

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { refetchOnWindowFocus: false, refetchOnMount: true },
  },
})

// A subproject's page is at /owner/parent/subprojects/name in the browser,
// and at /owner/parent~name for the router, so every project page serves it
const history = createBrowserHistory({
  parseLocation: () => {
    const { pathname, search, hash } = window.location
    const href = toRoutePath(`${pathname}${search}${hash}`)
    const [path, ...afterHash] = href.split("#")
    const [routePath, ...query] = path.split("?")
    return {
      href,
      pathname: routePath,
      search: query.length ? `?${query.join("?")}` : "",
      hash: afterHash.length ? `#${afterHash.join("#")}` : "",
      state: window.history.state ?? {
        __TSR_index: 0,
        key: Math.random().toString(36).slice(2),
      },
    }
  },
  createHref: toBrowserPath,
})

const router = createRouter({
  routeTree,
  history,
  defaultNotFoundComponent: () => <NotFound />,
})
declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router
  }
}
initAnalytics(router)

ReactDOM.createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ChakraProvider theme={theme}>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </ChakraProvider>
  </StrictMode>,
)
