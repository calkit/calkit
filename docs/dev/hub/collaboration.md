# Collaboration requests and change sets

<!-- TODO: needs human review -->

The hub's collaboration model has two parts,
so a project lead who knows Git can get comments and edits
from collaborators who don't.

## Change sets

A `ChangeSet` is one set of changes to a project by one person,
like a pull request:
commits on a branch of its own, submitted for review,
or straight to the default branch, until its author archives it.
Comments count, since they're in the project's files.
Someone who can edit may still work in a change set
rather than commit directly.

Where a change set's commits go, and whose token makes them,
depends on who's making it and what they're answering:

- A writer pushes to the project's repo with their own GitHub token.
- Someone answering a request has the hub's GitHub App push a branch
  to the project's repo, so they need no GitHub account,
  but the project's CI runs their changes once submitted.
  A request can instead ask for GitHub users,
  whose suggestions go in their fork.
- Someone suggesting unasked does so in their fork,
  made with their own token,
  so CI treats it as any outsider's pull request, without secrets,
  and it records an inbound request.
- A request to edit lets its change sets go straight to the default branch.

Someone with a link anyone can answer needn't sign in,
and is only asked to comment or view.

Comments from someone who can't write wait on the hub,
the one thing a project keeps there rather than in Git,
since they aren't part of it until accepted:
the hub brokers them, like a mail server.
Its writers see them in the document viewer, and on their Collaboration page,
and accept them, which writes them into the source
with Calkit's own comment writers in one commit per file,
made with the accepting writer's token,
or reject them, which deletes them.
Nothing from someone who can't write enters the project's history,
or runs in its CI, until a writer accepts it,
so an absurd or abusive comment is deleted without a trace.
A comment is kept with where it was made,
e.g., its line and highlighted text, or its place in a PDF,
and placed when accepted, nearest that line if the text moved,
or at the top of the file if it's gone.
The hub escapes what would run, e.g., a Quarto comment's backticks,
which knitr and Jupyter run even escaped.
Someone not signed in owns theirs by a secret their browser keeps,
and claims them by signing in,
which, for a request that needs an account, sends them.
A link's uses count its change sets, so one used once makes one.

A link's token is after the "#" in its URL,
and the frontend sends it to the API in a header,
so it's in neither server's logs.
It's kept hashed, to look it up, and encrypted,
so whoever sent it can copy it again,
as can its project's admins, or writers for one granting nothing.
Only admins ask to edit, since edits can go straight to the default branch,
and cancelling a request is for good.
A commit's author is someone's only with a verified email,
since GitHub credits a commit to whichever account has its author email.
Otherwise a `Suggested-by` trailer names them,
marked "not signed in" for a name anyone could give,
and an unverified email never goes in a commit,
since history, and every pull request's head on GitHub, is for good.
The email is kept on the hub instead.

Someone with a link to comment or suggest that needs sign-in
can start before signing in, on a public project,
and signs in to submit, which makes the change set their account's.
Nothing they save runs in CI until its pull request is open,
and the sign-in is put off so a busy reviewer sees what's asked
before making an account, rather than meeting a sign-in page first.

A change set on a branch in the project's repo runs in its CI
with a token that can write to it once its pull request is open,
so only a link someone was sent, or a writer, makes one.
A request open to anyone who can read the project
is answered in a fork, by someone signed in with GitHub.

## Collaboration requests

A `CollabRequest` asks someone to work on part of a project,
and one asking to view or edit a whole project is an invitation
to collaborate on it, replacing invite links:

- Action: view, comment, suggest, or edit.
- Target: a kind, e.g., project, document, path, section, figure,
  release, stage, reference, or dataset,
  with a path and, inside it, a key, e.g., a section's label.
  A document's request covers the files in its folder, e.g., what it
  includes.
- Recipient: a Calkit user, who's notified on the hub and by email,
  an email, which gets a link, or anyone with a link.
  One for a Calkit user needn't have a link.
- Identity: anyone with the link, only to comment or view, any Calkit account,
  or one with the recipient's verified email.
  A GitHub account, whose changes go in their fork, is only for open
  requests, which require it, so it isn't offered when asking someone.
- Open: with neither a link nor a recipient, it's open to anyone
  who can read the project and signs in with GitHub,
  e.g., to let the public comment or suggest changes,
  which is off without one.
- Due date, which orders a recipient's list,
  and expiry, which stops the request working.

A request is pending until accepted, then in progress until completed,
or else cancelled by whoever asked, or declined.
Accepting one grants what it asks, e.g., reading a private project to
comment on it, or writing to one asked to edit the whole of it,
and only ever adds to someone's access.
Access a request granted records which request it was,
e.g., to see who joined by a link.
Only admins ask for what grants access.
Requests sent to someone are their to-do list across projects,
soonest due first, since reviews, e.g., a PI's,
are often what holds research up.
A request is answered in any number of change sets,
each linked to it, so it's known which link or ask a change came from.
One sent to someone is completed when their change set is submitted,
or, for an edit, saved;
a link for anyone is completed once an answer is accepted,
e.g., its pull request merged or its comments accepted,
though its link still works,
and one open to anyone who can read the project stays open.
Its status is checked on every save,
so cancelling or expiring one stops its change sets saving.

A project's open pull requests made elsewhere, e.g., on GitHub,
its writers' own included, are recorded as change sets
when its writers list them, so all its suggestions are in one place.
One merged or closed is done, and archived.
The Collaboration page is one list across projects,
what's waiting on the user first:
requests for them, others' suggestions and comments to review,
on projects they can write to or answering requests they sent,
and requests they sent, with what answering each left to review.
Each opens where it's acted on.

## Later

- A `Session`: a stretch of work on a machine or in the hub,
  possibly by several people, with its coding agents and terminals,
  holding any number of change sets.
- Requests for more kinds of work, e.g., reviewing a release,
  writing a section, or adding rows to a dataset,
  and perhaps running a stage on someone's data,
  which would likely be a job of its own that a request asks for.
