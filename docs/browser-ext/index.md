# Browser extension

The Calkit browser extension, compatible with Chrome, Firefox, Edge, and more,
allows you to interact with your project from other tools:
Overleaf for syncing figures, results, and text,
GitHub for viewing artifacts stored with DVC and viewing LaTeX diffs
on PRs,
and journal and preprint webpages for saving reference information directly
to a BibTeX references collection inside your project repo,
optionally syncing with Zotero.

## Installation

The extension is available in the
[Chrome Web Store](https://chromewebstore.google.com/detail/idhdomgapfolnpffanajdckdaojencal),
for Chrome, Edge, and other Chromium browsers,
and on [Firefox Add-ons](https://addons.mozilla.org/firefox/addon/calkit/).

## Signing in

From a compatible website,
click the Calkit toolbar button in the bottom right corner of the page
and select "Sign in."

## Working with projects on your machine

<!-- TODO: needs human review -->

The extension can work with projects on your machine too, e.g., open the
script or notebook that makes a figure on Overleaf in your editor, and show
on Overleaf what's changed on your machine that isn't saved or synced yet.
It talks to Calkit on your machine directly, not through a hub.

Calkit's installer sets this up, or run:

```sh
calkit browser-link install
```

Then, in the extension's options, click **Connect** under
**This machine**. The editor is Calkit's `default_editor` setting, VS Code
unless set otherwise, e.g., with
`calkit config set default_editor cursor`. An editor built on VS Code,
e.g., Cursor, VSCodium, Positron, or Antigravity, gets Calkit's extension
if it doesn't have it.

<!-- TODO: needs human review -->

When it's connected, the Overleaf panel works with the project on your
machine rather than through calkit.io, and says **On this machine**.
It finds the project from its `calkit.yaml`, and **Sync now** runs
`calkit overleaf sync` there, instead of on GitHub Actions.
If any stages are out of date, checking **Run pipeline** next to it runs
`calkit run --save --overleaf` instead,
and with nothing to sync, **Run and sync** does the same.
The pipeline stages in the Calkit sidebar are the ones on your machine,
in the order `calkit.yaml` defines them,
and each expands to show what it reads and makes, what's out of date,
and buttons to open it in your editor or on calkit.io.
**This machine** in the PDF pane's toolbar shows the PDF built there in
place of Overleaf's, so you don't wait for Overleaf to compile it.
If the project isn't on your machine, the panel offers to clone it,
to `~/calkit/NAME` unless you choose another folder, and if it's there
more than once, e.g., as Git worktrees, it uses the one in `~/calkit`, or
the one you select.
Overleaf credentials come from your Calkit account, as for
`calkit overleaf sync`, so connecting Overleaf once works on every
machine you use.
Without the connection, or for a project that isn't on your machine,
the panel works through calkit.io as before.

## Overleaf

<!-- prettier-ignore -->
!!! note

    Syncing from the extension, the same as syncing from calkit.io,
    needs your Calkit account to have access to Overleaf.
    If it doesn't, the panel asks for an Overleaf Git token,
    which requires Overleaf Premium,
    and offers **Connect with Overleaf login**, which works without it.
    See [Overleaf integration](../overleaf.md#connecting-to-overleaf)
    for more.

**Get a token from Overleaf** opens your Overleaf account settings,
where you click **Generate token**.
The extension saves the token to your Calkit account
and takes you back to your project, with nothing to copy and paste.

**Connect with Overleaf login** sends the session your browser is signed in to
Overleaf with to your Calkit account, so the hub can sync for you.
If you later sign out of Overleaf, that session stops working,
and the panel offers to connect again.

Opening an Overleaf project shows the Calkit button in the corner, which
turns amber when a sync would do something, so a figure that was
regenerated and never made it to Overleaf is visible without going looking
for it.
Clicking it shows the Calkit project that syncs with this one and what a
sync would do:

- **Figures to sync**, meaning figures whose content in the project differs
  from what's currently on Overleaf. This is the case worth catching, since a
  regenerated figure that never made it to Overleaf leaves the paper showing
  old results.
- A **stale** flag on any figure whose pipeline stage is itself out of date,
  which means the figure should be regenerated with `calkit run` before it's
  worth syncing.
- Other changed files, files removed from the project, and a count of Overleaf
  edits waiting to come back.
- A **Sync now** button, which does the same thing as `calkit overleaf sync`.

If the Overleaf project isn't linked to a Calkit project yet, the panel lets
you search your projects, check whether one of them already syncs with it, or
import the Overleaf project into a project as a new publication.

Linked Overleaf projects are indexed on the hub the first time a sync or a
status check runs for them, which is what lets the extension go from an
Overleaf URL back to your project.

<!-- TODO: needs human review -->

To make a new Calkit project for the paper,
open the Calkit extension panel on Overleaf and click
**Make this paper reproducible**.
**Select analysis folder** makes the project from a folder of your code and
data on this machine, with the paper in it.
If you already have a GitHub repo for your code, data, figures, etc.,
check **This project already has a GitHub repo**,
then start typing your GitHub repo name.
You'll see an option for what folder you want the Overleaf project to live
in inside the larger project.

Note: If you haven't installed the Calkit GitHub app for the repo in question,
you'll need to do that.
If Calkit doesn't have access to Overleaf yet,
the panel asks you to connect it first.

Once everything is connected, syncing between them is a single action.
The Overleaf document becomes a Calkit pipeline stage with explicit
inputs for the figures, so they can be checked for staleness,
synced, and built offline and pushed back up to the web.

### Comments on the PDF

<!-- TODO: needs human review -->

**Comments** in the PDF pane's toolbar shows Overleaf's PDF with the
comment threads in the document's source,
written in [Calkit's comment format](../latex.md#comments),
highlighted where they apply.
This machine's PDF always shows them.
Select text in the PDF to comment on it, reply to or resolve a thread in
the panel beside it, or double-click the PDF to go to that line of the
source.
Threads are kept in step with Overleaf's own comments:
a comment added, replied to, resolved, or deleted on either side shows up on
the other, and a thread started on the PDF is posted to Overleaf too.
Boxes and hovering show where figures and values come from,
the same as on Overleaf's PDF.

## GitHub

On a repository page, the Calkit button in the lower right indicates if the
current repo is a Calkit project.
If it's not, you can turn it into one.
If it is, Calkit will intersperse your DVC-tracked artifacts
in the GitHub file view with a badge showing that's how it's stored.
From the Calkit extension you can also visit the project on its Calkit hub.

A project that lives on a different hub from the one you're signed in to is
still recognized, and the panel points you at the hub it belongs to.

When viewing a pull request, the outputs it changes appear as a card at the
bottom of the conversation, where the diff can't show them: GitHub only has
the `.dvc` pointer file, which says an output changed but nothing about how.
Each one opens on top of the pull request, showing whatever is most useful:
the project's LaTeX diff if it built one, otherwise both versions side by
side.
The overlay's other views are one click away, and the same list is in the
extension's panel.

If the project builds a **LaTeX diff** of the document against the base
branch (see [LaTeX documents](../latex.md)), that's what opens: the typeset
paper with insertions and deletions marked where they happen.

A PDF without one falls back to a **text diff**, which compares the words in
the two versions. Side by side answers "did the figures move"; the text diff
answers "did the wording change". It reads text out of the PDFs themselves,
so text that reflowed around an edit can show up as changed, and a scanned
PDF has nothing to read.

<!-- TODO: needs human review -->

A Plotly figure saved as JSON is drawn rather than shown as JSON.
One committed to Git gets a **View figure** button on its file's page on
GitHub, next to **Raw**.
On a pull request, the card also lists the Plotly figures declared in
`calkit.yaml` and committed to Git that it adds or changes,
and comparing two versions says what changed,
e.g., a trace added, points added to one, or the title edited.

## Reference management

On a journal, publisher, or preprint page, the extension reads the page's
citation metadata and checks whether that reference is already in a collection
in your current active project.
From the panel you can import it into any `.bib` collection, and read or edit
the notes stored on it.
See [References](../references.md) for how collections and notes work.

The extension watches the major preprint servers and publishers, including
arXiv, bioRxiv, PLOS, Springer, Wiley, Elsevier, Nature, Science, MDPI,
Cambridge Core, AIP, ACS, RSC, IOP, ASME, AIAA, and Oxford.
That list will never be complete, so for anything not on it, open the Calkit
toolbar popup: it reads the page you're on directly and detects the reference
the same way.

If it isn't there you can add it, then read and edit the notes on it.
To save it under a different project, select that project from the dropdown
and add it there.

## Privacy

See the [privacy policy](../privacy.md#browser-extension).
