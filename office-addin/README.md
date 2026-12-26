<!-- TODO: needs human review -->

# Calkit add-in for PowerPoint

A task pane that puts a Calkit project's figures, values, and tables in
PowerPoint slides, and brings them up to date when the project changes.
It reads the project from the hub, so it works with what's been pushed.

Each shape it inserts is linked to what it shows by a Calkit link naming
the project, the file, and the kind of component,
e.g., `calkit://calkit.io/alice/wake/figures/rates.png?kind=figure`,
`calkit://calkit.io/alice/wake/results/wake.json?kind=value&key=deficit`,
or `calkit://calkit.io/alice/wake/results/cases.csv?kind=table`,
in a hidden `CALKIT_COMPONENT` shape tag,
the same links `calkit office update-pptx` and the `pptx-export` stage
fill in, so a deck can be updated from either side.
A value in a sentence is recorded in its shape's `CALKIT_VALUES` tag,
since Office.js can't make or read fields,
and Calkit turns it into a field when it updates or exports the deck.
With `calkit office link` running, it also works with projects on this
machine, unpushed changes included.
A deck can show several projects, each updated from its own checkout or the
hub, and each shape's `CALKIT_SOURCES` tag records which version it shows.

It needs PowerPoint with PowerPointApi 1.10, i.e., PowerPoint on the web
or Microsoft 365 PowerPoint, version 2601 or later on Windows
and 16.105 or later on Mac;
the manifest requires it, so PowerPoint doesn't offer the add-in elsewhere.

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

or calkit.io, to sign in with a real account:

```sh
VITE_API_URL=/_api API_PROXY_TARGET=https://api.calkit.io \
  VITE_HUB_URL=https://calkit.io npm run dev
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

## Publishing

<!-- TODO: needs human review -->

Once the hub serves it at `/office/`, as above,
there are three ways for people to get it,
all using the same `/office/manifest.xml`.
Changes to the add-in's code reach everyone when the hub is deployed;
a change to the manifest needs its `<Version>` raised,
which `npm run manifest` takes from `package.json`.

### With the Calkit CLI

`calkit office install` installs the manifest for PowerPoint on a Mac,
or says how to upload it elsewhere,
and sets up the local link.
This is enough for individuals and needs no review by Microsoft.

### For an organization

A Microsoft 365 admin can deploy it to everyone, or to groups,
from the [Microsoft 365 admin center](https://admin.microsoft.com):
**Settings**, **Integrated apps**, **Add-ins**, **Deploy Add-in**,
then upload a custom app by its manifest URL,
`https://calkit.io/office/manifest.xml`.
It can take 24 to 72 hours to appear in PowerPoint's ribbon.
See [Microsoft's docs](https://learn.microsoft.com/en-us/microsoft-365/admin/manage/manage-deployment-of-add-ins).

### In Microsoft Marketplace (AppSource)

Listing it lets anyone add it from PowerPoint's **Add-ins** button.
It's reviewed by Microsoft first, which can take weeks
and often more than one submission.
See [Microsoft's guide](https://learn.microsoft.com/en-us/partner-center/marketplace-offers/add-in-submission-guide)
and [certification policies](https://learn.microsoft.com/en-us/legal/marketplace/certification-policies).

1. Open a Partner Center account and enroll in the Microsoft 365 and
   Copilot program, which needs approval, so start early.
   The publisher name must match the manifest's `<ProviderName>`, `Calkit`,
   and can't be changed later.
2. Before submitting:
   - Validate the production manifest:
     `npx office-addin-manifest validate -p dist/manifest.xml`.
   - Give https links to the privacy policy,
     <https://docs.calkit.org/privacy/>, whose "PowerPoint add-in" section
     covers the add-in, as Microsoft requires,
     the terms of use or Microsoft's standard contract,
     and support, e.g., <https://docs.calkit.org/powerpoint/>.
   - Keep the manifest's `<Requirements>` matching the newest
     `PowerPointApi` the add-in calls, so it's offered only where it works,
     since it must work on every platform it's offered on,
     including PowerPoint on the web in each major browser
     and with touch only.
   - Make a 216 to 350 px square PNG logo and 1280 × 720 PNG screenshots.
3. In Partner Center, under **Marketplace offers**,
   **Microsoft 365 and Copilot**, create an Office add-in offer,
   upload `dist/manifest.xml`, and fill in its properties
   (at most two categories), listing, and availability.
4. In **Notes for certification**,
   give reviewers a calkit.io test account and a project with a deck to try,
   e.g., `calkit/example-powerpoint`, and steps: sign in, insert a figure,
   value, and table, change a result, and update.
   Submissions without clear steps fail.
   Say the local link is optional, installed with the Calkit CLI,
   and list it as a prerequisite for working with projects on the
   machine in the listing's description, since an add-in may not need
   software beyond what its listing says.
5. Submit with **Review and publish**.
   Once certified, it's listed within about an hour.
   Changing the manifest later means submitting again.
