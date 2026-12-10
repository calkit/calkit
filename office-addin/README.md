<!-- TODO: needs human review -->

# Calkit add-in for PowerPoint

A task pane that puts a Calkit project's figures, values, and tables in
PowerPoint slides, and brings them up to date when the project changes.
It reads the project from the hub, so it works with what's been pushed.

Each shape it inserts is linked to its file by the first line of its alt
text description, e.g., `calkit:figures/rates.png`,
`calkit:results/wake.json#mean_deficit:.2f`, or `calkit:results/cases.csv`,
the same links `calkit office update-pptx` and the `pptx-export` stage
fill in, so a deck can be updated from either side.
A value inserted into a sentence is typed as
`{{calkit:results/wake.json#mean_deficit:.2f}}`,
which Calkit turns into a field and fills in when it updates or exports
the deck, since Office.js can't make fields.

It needs PowerPoint with PowerPointApi 1.10, i.e., Microsoft 365,
PowerPoint 2024, or PowerPoint on the web.

## Developing

```sh
cd office-addin
npm install
npm run certs   # once: trust a localhost certificate, since Office needs https
npm test
```

Serve it on https://localhost:3000 against a hub,
proxying the API so the hub needn't allow this origin, e.g.,
a local hub stack:

```sh
VITE_API_URL=/_api API_PROXY_TARGET=http://api.localhost npm run dev
```

`npm run dev` also writes `manifest-dev.xml`, for sideloading.

### Sideloading on macOS

```sh
mkdir -p ~/Library/Containers/com.microsoft.Powerpoint/Data/Documents/wef
cp manifest-dev.xml ~/Library/Containers/com.microsoft.Powerpoint/Data/Documents/wef/
```

Restart PowerPoint, open a deck, and select **Calkit** on the **Home** tab,
or under **Add-ins**.
Safari's Web Inspector can debug the task pane once
`defaults write com.microsoft.Powerpoint OfficeWebAddinDeveloperExtras -bool true`
is set.

On Windows and the web, upload the manifest from **Add-ins**,
**My Add-ins**, **Upload My Add-in**.

## Building

```sh
npm run build                             # dist/, served under /office/
HUB_URL=https://calkit.io npm run manifest  # dist/manifest.xml for that hub
```

The hub serves `dist/` at `/office/`, so the task pane shares the web
app's origin, which the API already allows,
and `/office/manifest.xml` is what people install.
Each hub's manifest has its own ID, derived from its URL,
so add-ins from two hubs can be installed side by side.

### Serving it from the hub

<!-- TODO: needs human review -->

Not wired in yet, since it changes how the hub's frontend image is built.
The frontend image's build context is `hub/frontend`, which can't see this
folder, so it takes:

1. In `hub/docker-compose.yml` (and the override),
   give the frontend build `additional_contexts: {office-addin: ../office-addin}`
   (Docker Compose 2.17 or later on the deploy host).
2. In `hub/frontend/Dockerfile`, a stage that runs
   `npm ci && npm run build && HUB_URL=https://${DOMAIN} npm run manifest`
   on `COPY --from=office-addin`, and
   `COPY --from=<that stage> /app/dist/ /usr/share/nginx/html/office/`
   in the nginx stage.
3. In `hub/frontend/nginx.conf`, a `location /office/` whose
   Content-Security-Policy lets Office frame it,
   since PowerPoint on the web shows task panes in an iframe, e.g.,
   `frame-ancestors 'self' https://*.officeapps.live.com https://*.office.com https://*.office365.com https://*.sharepoint.com https://*.cloud.microsoft`,
   with `try_files $uri =404`, so it doesn't fall back to the app.
