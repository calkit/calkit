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

Someone with a link anyone can answer needn't sign in:
their change set is theirs by a secret their browser keeps,
and the name and email they give go in a `Suggested-by` trailer
in each commit message, not the commit's author,
since GitHub credits a commit to whichever account has its author email.
Only a verified email is used as the author.

## Collaboration requests

A `CollabRequest` asks someone to work on part of a project:

- Action: comment, suggest, or edit.
- Target: a kind, e.g., project, document, path, section, figure,
  release, stage, reference, or dataset,
  with a path and, inside it, a key, e.g., a section's label.
  A document's request covers the files in its folder, e.g., what it
  includes.
- Recipient: a Calkit user, an email, or anyone with the link.
- Identity: anyone with the link, a Calkit account
  (with the recipient's verified email, if one is given),
  or a GitHub account.
- Due date, which orders a recipient's list,
  and expiry, which stops the request working.

A request is pending until accepted, then in progress until completed,
or else cancelled by whoever asked, or declined.
Accepting one grants what it asks, e.g., reading a private project to
comment on it, and only ever adds to someone's access.
Requests sent to someone are their to-do list across projects,
soonest due first, since reviews, e.g., a PI's,
are often what holds research up.
A request is answered in any number of change sets,
each linked to it, so it's known which link or ask a change came from.
One sent to someone is completed when their change set is submitted,
or, for an edit, saved; a link for anyone stays open.
Its status is checked on every save,
so cancelling or expiring one stops its change sets saving.

## Later

- A `Session`: a stretch of work on a machine or in the hub,
  possibly by several people, with its coding agents and terminals,
  holding any number of change sets.
- Requests for more kinds of work, e.g., reviewing a release,
  writing a section, or adding rows to a dataset,
  and perhaps running a stage on someone's data,
  which would likely be a job of its own that a request asks for.
- Enforcing a comment request's changes are only comments.
