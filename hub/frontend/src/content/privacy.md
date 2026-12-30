<!-- calkit include path=docs/privacy.md site-url=https://docs.calkit.org -->

# Privacy policy

Last updated: 2026-12-27

This covers the Calkit hub at [calkit.io](https://calkit.io), the Calkit
command line tool and Python package, the Calkit browser extension, and the
Calkit add-in for PowerPoint.
Self-hosted hubs are run by whoever hosts them, and their own policies
apply.

Calkit is run by Pete Bachant as a sole proprietor, who is responsible for
the information described here. Questions and requests go to
[help@calkit.io](mailto:help@calkit.io).

The short version: we keep what's needed to run your account, count
anonymous page views to see how the site is used, and, only if you allow
it, keep a record of which features you use so we can make Calkit better.
Your data is never sold, never used for advertising, never used to train
AI models, and never shared with anyone for their own purposes.

## How usage information is used

Calkit tries to do a focused set of things well. Knowing which features
people actually use, and which they don't, is how we decide where to spend
effort: the features people rely on get improved, and the ones nobody uses
get removed, so the tools stay clean and focused rather than piling up
options.

That's the only thing usage information is for. We look at it in aggregate
(e.g., how many people ran a notebook from the hub this month), not to
watch what any one person is doing.

## The hub (calkit.io)

### What your account stores

- **Profile**: your email address, name, account name, and GitHub username
  if you signed in with GitHub. Passwords are stored only as a salted hash.
- **Connected accounts**: access tokens for services you connect, such as
  GitHub, Zenodo, Zotero, Google Drive, and Overleaf, so the hub can act on
  your behalf when you ask it to.
  If you connect Overleaf with your browser's Overleaf login instead of a
  Git token, the hub stores that login session, encrypted.
  Unlike a token, which only reaches your Overleaf projects,
  a session gives full access to your Overleaf account.
  Disconnecting Overleaf under Settings → Connected accounts deletes it.
- **Your work**: projects, datasets, comments, questions, releases,
  notifications, organization memberships, and feedback you send.
  Project repositories themselves live on GitHub, under your account or
  organization, and large files live in the hub's object storage.
- **Subscription**: your plan, and a customer ID from our payment
  processor. Card details go directly to the payment processor and never
  reach Calkit.

### Google user data

You can sign in to the hub with Google, which gives it your name and
email address.
Separately, you can connect Google Drive under Settings → Connected
accounts, so projects can include Google Slides, Drawings, Docs, and
Sheets.

- **What it can reach**: only the Drive files Calkit created for you, or
  that you selected in Calkit's Google file picker.
  It asks for no access to the rest of your Drive.
- **What it does with them**: what you or your project's pipeline ask
  for, e.g., export a presentation to a PDF, put a project's figures in
  it, read when it was last edited, or share it with the project's
  collaborators.
  It shares files with the people who have access to the project,
  and with anyone who has the link if the project is public,
  and takes that access back when they leave or the project is deleted or
  made private.
  Your collaborators' requests for a file you linked to a project, e.g.,
  exporting it when they run the pipeline, go through your Google account.
- **What it keeps**: your Google tokens, encrypted, and which files are
  linked to which projects, and whom Calkit shared them with.
  Exports, e.g., a figure exported from a presentation, are saved in the
  project like any other pipeline output, wherever it keeps them, e.g., in
  its Git repository or the hub's storage.
- **Who else sees it**: only those the files are shared with as described
  above: the project's collaborators, and anyone with a file's link if the
  project is public.
  Google user data is never sold, used for advertising, or used to train
  AI models.

Disconnecting Google under Settings → Connected accounts, or deleting
your account, tries to take back the access Calkit gave others to the files
you linked to projects, deletes the record of those links, deletes your
tokens, and revokes Calkit's access to your Google account.
Google can refuse to take access back, e.g., when it can't be reached, so
check your files' sharing in Google Drive afterward.
You can also remove Calkit's access on
[Google's third-party access page](https://myaccount.google.com/connections).

Calkit's use and transfer of information received from Google APIs
adheres to the
[Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
including the Limited Use requirements.

### Usage information

The hub always counts anonymous page views, and keeps fuller usage
information only if you allow it.

Anonymous page views record which pages are opened, when, and whether the
visit looks like a person rather than a bot. They are not linked to your
account, no identifier is stored on your device, and no IP address is sent
to our analytics provider, so they can't be traced back to you. The hub
briefly uses your IP address and browser's user agent to tell one day's
visits apart, then discards them. These counts are used only to see how
much each part of the site is used.

When you first visit, the hub also asks whether you allow fuller usage
information to be recorded. If you accept, page views stop being anonymous
and the hub records the pages you visit and the features you use, along with
an approximate location derived from your IP address. While you're signed
in, this is associated with your account, and includes actions recorded by
the hub's server, such as creating a project or publishing a release.

If you reject, only the anonymous page views described above are kept; none
of the fuller information is recorded, and nothing for this purpose is
stored on your device. Once you're signed in, your choice is saved to your
account, so it applies on every device you use.

You can change your choice at any time under Settings → Privacy. Stopping
it stops future recording of the fuller information. To have usage
information that was already recorded deleted, email
[help@calkit.io](mailto:help@calkit.io).

### Server logs

Like most web services, the hub's servers log requests, including IP
addresses, to keep the service running and secure. These logs are deleted
after 30 days.

### What's stored in your browser

- Login tokens, so you stay signed in.
- Small preferences, such as light or dark mode and where to return to
  after signing in.
- Your answer to the usage information question.
- If you allowed usage information, an anonymous identifier used to group
  your visits together.

### Who else processes your data

The hub relies on service providers for hosting and storage, payments,
email delivery, and usage analytics. They process data only to provide that
service to Calkit, not for their own purposes. When you connect an outside
account, like GitHub or Zenodo, data you send there through the hub is
governed by that service's policy.

### Why we're allowed to use it

- **Account information and your work**: needed to provide the service you
  signed up for.
- **Anonymous page views**: our legitimate interest in understanding how the
  site is used, without identifying you or storing anything on your device.
- **Fuller usage information**: only with your consent, which you can
  withdraw at any time.
- **Server logs**: our legitimate interest in keeping the service running
  and secure.

### Where it's stored

calkit.io runs on a server in the United States, and the service providers
it relies on store data in the United States as well. If you use the hub
from outside the United States, including from the EU or UK, your
information is transferred to and processed in the United States.

## The command line tool and Python package

<!-- TODO: needs human review -->

The `calkit` CLI and Python package do not send usage information to Calkit
unless you turn that on, as described [below](#sharing-usage-from-the-cli).
Otherwise they contact a Calkit hub only
when you run a command that uses one, such as signing in or pushing data to
hub storage, and contact other services, like GitHub, only when you
configure and use them. The same goes for the Calkit VS Code and JupyterLab
extensions, which work through the CLI.

<!-- TODO: needs human review -->

The exception is the hub link (`calkit hub link`), which you install to
reach a machine from the hub.
When it checks in, it sends how many of each kind of request the hub made
to the machine, e.g., runs started or terminals opened, and which coding
agents were started, never what was run or where.
The hub keeps these as usage information only if you allowed it, as
described [above](#usage-information).

### Sharing usage from the CLI

<!-- TODO: needs human review -->

Sharing which commands you use is optional, and off unless you turn it on.
What's shared is anonymous:
counts of the commands that were run, under a random ID that isn't linked
to your account, with nothing about your projects or files.
It's used only to decide which features to improve and which to remove,
as described [above](#how-usage-information-is-used),
and like the rest of your data it's never sold or used for advertising.

Calkit never asks: it mentions how to turn it on once,
when you run `calkit hub login` or `calkit browser-link install`
in a terminal, and allowing usage information on the hub doesn't turn it on.

If you do, about once a day Calkit sends calkit.io,
whichever hub you use, a count of:

- Each command's name, e.g., `new figure` or `run`,
  and whether it succeeded, failed, or was interrupted.
- How long they took, altogether.
- Whether they were run from a terminal, VS Code, the browser extension,
  a coding agent, CI, or something else.
- For commands that run the pipeline, e.g., `calkit run`,
  the kinds of stages in it, e.g., `python-script`.
- A few things done from the browser extension through Calkit on your
  computer, e.g., opening a terminal on Overleaf.

With those go the day, Calkit's version, your operating system's name,
and two random IDs made for this:
one for the installation, which tells it apart from another,
and one for each batch sent, so a batch sent twice is counted once.
Neither ID is linked to your account, and your IP address isn't passed on
to our analytics provider.
It never includes a command's arguments, or the names or contents of your
files, projects, or stages, or error messages.

Until it's sent, what's been counted is in `~/.calkit/usage.jsonl`,
and then, while it waits to be sent, in the `~/.calkit/usage-outbox` folder,
where you can read it.

To turn it on or off:

```sh
calkit config set share_usage true
calkit config set share_usage false
```

Turning it off deletes the ID and anything not yet sent.
Setting `DO_NOT_TRACK=1` or `CALKIT_SHARE_USAGE=false` in the environment
also keeps anything from being counted,
as does turning off telemetry in VS Code for what its extension runs.

### Tools Calkit runs

Calkit runs other tools on your behalf, which have their own policies. In
particular, [DVC](https://dvc.org/doc/user-guide/analytics) sends anonymous
usage statistics to its developers by default. To turn that off:

```sh
calkit dvc config --global core.analytics false
```

## Browser extension

The [browser extension](https://docs.calkit.org/browser-ext) exists to connect the sites
where research work happens to a Calkit hub you already have an account on.
It collects no usage information and has no advertising. Nothing is sent
anywhere for Calkit's own purposes.
If it's connected to Calkit on your computer, and you chose to
[share usage from the CLI](#sharing-usage-from-the-cli),
Calkit there counts some of what the extension asks it to do.

### What is kept on your device

Three things, in the browser's extension storage:

- **Settings**: which Calkit hub is selected, the address of a self-hosted
  hub if you configured one, and which project is active.
- **Credentials**: the access and refresh tokens for each hub you have
  signed in to.
- **Your email address**, for each hub you are signed in to, so the
  extension can show which account it is using.

Signing out deletes the credentials and the email address for that hub.
Uninstalling the extension deletes all of it.

### What is sent, and where

Everything below goes to the Calkit hub you selected and signed in to.
That is calkit.io unless you chose another instance, in which case it is
the one you configured, which may be run by you or your institution.

- **On a journal or preprint page** in the extension's site list: the
  paper's DOI, arXiv ID, or title, to ask whether it is already in your
  project's references. This happens when the page loads, so the extension
  can tell you whether the paper is already filed before you click.
- **On a GitHub repository page**: the repository's owner and name, to ask
  whether it is one of your projects.
- **On an Overleaf project page**: the Overleaf project ID from the URL,
  to find which Calkit project it syncs with.
- **When you click Connect with Overleaf login**: your Overleaf login
  session, read from overleaf.com's `overleaf_session2` cookie,
  so the hub can sync with Overleaf for you without Overleaf Premium.
  The cookie is read only when you click, and the extension doesn't keep it.
- **When you save a reference**: the citation fields being saved, which
  include the page's URL.
- **When you view an artifact**: the project and file path, so the hub can
  return a short-lived link to the file.

Two other requests do not involve your data:

- The extension reads a public repository's `calkit.yaml` from
  `raw.githubusercontent.com` to tell whether it is a Calkit project. Only
  the repository name is involved, and GitHub is already serving you the
  page you are on.
- Artifacts are downloaded from the object storage your hub uses (Amazon S3
  or Google Cloud Storage), using a short-lived signed link the hub issued.

### Calkit on your computer

<!-- TODO: needs human review -->

If you connect the extension to Calkit on your computer, from its options,
the browser starts Calkit there and passes it the extension's requests
directly, without the network: which project, by owner and name, and which
file in it to open, e.g., the script that makes a figure. Calkit answers
with its version, the editor projects open in, where the project is on
your computer, and which of its files there aren't saved or synced with
Overleaf. None of it goes to a hub.

<!-- TODO: needs human review -->

On Overleaf, the extension also asks Calkit there which of your projects
syncs with the Overleaf project you're on, and to run, save, sync, or
clone a project, and to send the PDF it built. Calkit keeps a list of
your projects' Overleaf projects, the checkout to use for each project,
and a record of each run, sync, and clone in `~/.calkit/browser-link`.
Running, saving, and syncing reach GitHub, Overleaf, and your hub, as
the same commands do from a terminal.

You can disconnect it with **Disconnect** under **This machine** in the
extension's options, or with `calkit browser-link uninstall`.

### What is never collected

Browsing history, cookies (other than Overleaf's login cookie, when you
ask to connect it), page contents beyond the citation metadata described
above, form input, keystrokes, location, and anything at all on sites
outside the extension's site list. The extension has no access to other
sites unless you grant it, which it asks for only when you configure a
self-hosted hub.

Your credentials never reach a web page: every request to a hub is made
from the extension's own background script.

### Your control over the extension

- Signing out removes the stored credentials and email for that hub.
- Clearing the active project stops reference lookups, which need a project
  to check against.
- Uninstalling removes everything the extension stored.

## PowerPoint add-in

<!-- TODO: needs human review -->

The [Calkit add-in for PowerPoint](https://docs.calkit.org/powerpoint) puts a project's figures,
values, and tables in slides and keeps them up to date.
It collects no usage information and has no advertising.
Nothing is sent anywhere for Calkit's own purposes.

### What is kept on your device

- **Credentials**: the access and refresh tokens for the hub you signed in
  to, in the add-in's storage in PowerPoint.
  Signing out deletes them.
- **In the deck itself**, saved with it and sent with it to anyone you share
  it with: which project the deck was last updated in, as a document
  property, e.g., `calkit://calkit.io/owner/name`, and on each linked
  shape, hidden tags naming the project and file it shows, e.g.,
  `calkit://calkit.io/owner/name/figures/gain.png?kind=figure`, and for a
  picture,
  a hash of its contents, so an update can skip it if it's current.
  They also record which version of the file it shows:
  a hash of the file, and the commit and URL of the Git repo it's from,
  without any credentials.

### What is sent, and where

Everything below goes to the Calkit hub you signed in to,
which is calkit.io unless you chose another instance.

- **When you sign in**: a request for a sign-in code, which you approve on
  the hub, signed in there.
- **When you browse or update**: which projects you have, and the
  project's figures, values, and tables, asked for by project and path.
  Updating also asks whether what the deck shows is out of date in its
  project.
  Files are downloaded from the object storage your hub uses (Amazon S3 or
  Google Cloud Storage), using a short-lived signed link the hub issued.

The add-in doesn't send your slides to the hub.
PowerPoint loads Microsoft's Office.js library from Microsoft, as it does
for every add-in, and Microsoft's own policies cover PowerPoint.

### Calkit on your computer

If you install Calkit's link for the add-in,
with `calkit office link install`,
or start it with `calkit office link start`,
Calkit on your computer answers the add-in
over an encrypted connection to `localhost`,
without going through a hub.
It answers only pages from the hosts that can serve the add-in,
i.e., calkit.io, the hub you use, and those you list,
and only what the add-in asks for:

- where the deck is saved, to find which project it's in, and that
  project's files and whether its pipeline is up to date;
- with **Find components**, the deck as it's open, to match what it shows
  against the project's files, which is deleted once it's been read;
- when you ask, running the pipeline, saving the project, or adding a stage
  that exports the deck, which reach GitHub and your hub as the same
  commands do from a terminal.

It keeps its certificates and a log of errors in `~/.calkit/office-link`.
`calkit office link uninstall` removes it.

## Your choices and rights

- **Usage information**: allow or stop it at any time under Settings →
  Privacy on the hub, and ask for what was already recorded to be deleted.
- **Correcting your information**: edit your profile under Settings → My
  profile.
- **Deleting your account**: Settings → Danger zone deletes your account
  and the information stored with it. Repositories on GitHub belong to you
  or your organization and are not deleted.
- **Anything else**, including a copy of the information we hold about you,
  or a question about this policy: email
  [help@calkit.io](mailto:help@calkit.io).

## Changes to this policy

When this policy changes, the date at the top will change with it, and the
history of every change is public in the
[Calkit repository](https://github.com/calkit/calkit/commits/main/docs/privacy.md).

Calkit is open source, so what's described here can be checked against
what the software actually does at
[github.com/calkit/calkit](https://github.com/calkit/calkit).

<!-- /calkit include -->
