# Design notes: collaboration

<!-- prettier-ignore -->
!!! note
    This document was drafted by Anthropic's Claude Code from discussions
    with Pete.
    It's the design the collaboration work is being rebuilt on,
    replacing the branch's `CollabRequest` and `ChangeSet` models,
    so parts of it aren't built yet.

<!-- TODO: needs human review -->

How people work together on a project through the hub,
so a project lead who knows Git can get comments, edits, and analysis work
from collaborators who don't,
and everyone has one queue of what's waiting on them.
Not user-facing; see [collaboration](../../collaboration.md) for that.

## Personas

- **Lead**: does most of the analysis and writing,
  on their own machine with the project cloned,
  pushing straight to the main branch,
  and asks others for contributions.
- **Co-lead**: shares the analysis and writing,
  and may work through pull requests to get the lead's review first,
  but not in a fork.
- **Writer**: writes and edits documents, mostly in the browser,
  and may only have access to a document.
  Asks for changes to the analysis, e.g., another fit or figure.
- **Reviewer**: comments on documents, with minor edits,
  e.g., a PI asked to review a draft, who may not want an account.

## Principles

- **The project is the record.**
  Decisions and the conversation behind them help explain why a project
  is the way it is, so what's trusted or accepted goes in the project,
  distributed with every clone.
- **The hub brokers what isn't the project's yet.**
  What someone untrusted sends waits on the hub until a writer accepts it,
  so garbage never enters the project's history or runs in its CI,
  like a mail server holding mail until it's delivered.
- **Trust decides where things go.**
  A writer's work, or a trusted collaborator's, goes straight into the
  project; anyone else's is staged.
- **Private by choice.**
  Conversation can be left out of what's made public,
  without rewriting files.
- **One owner per piece of work.**
  Each request is assigned to one person, or the project's writers,
  since several assignees leave it unclear whose it is.

## Model

Three tables and a project setting.
A request is the unit of work: someone asks for something,
and a conversation follows.
A share link only grants access, and work done through it is requests.

### `ProjectRequest`

One piece of work on a project, e.g., an owner asking a PI to comment on a
draft, a writer asking the lead to try another fit, the lead's own to-do,
or a visitor's unasked comments, waiting on the writers.

- `id`, `project_id`, `number`, numbered per project, e.g., `#12`.
- Target: `target_kind`, `target_path`, `target_key`,
  addressed as [named entities](../named-entities.md) are,
  e.g., a document, a figure, a stage, or a comment by its ID.
- `title`, `due`.
- Requester: `created_by_user_id`,
  or, for someone not signed in, `guest_name`, `guest_email`,
  and `secret_hash`, until they claim it by signing in.
- `assignee_user_id`: one person, or none for the project's writers.
- `waiting_on`: `assignee` or `requester`, i.e., whose turn it is.
- `status`: `open`, `done`, or `dismissed`,
  e.g., declined, cancelled, or rejected.
- `link_id`: the share link it came through, if any,
  checked on every save, so revoking a link stops its requests.

A request's lane on a board follows from these:

- **Ready**: open and waiting on the assignee.
- **Waiting**: open and waiting on the requester, e.g., for an answer.
- **Done**: done or dismissed.

A reply from whoever it's waiting on passes the turn back,
so a request asking for input moves to Waiting,
and back to Ready once answered.
A request someone assigns themselves is a to-do.

### `RequestItem`

A request's timeline, appended to:

- `message`: the ask, a reply, or a note.
- `comment`: a comment on a document or PDF,
  with its `path`, `anchor`, e.g., its line and highlighted text,
  or its place in a PDF, and `decision`:
  `pending`, `accepted`, or `rejected`.
  Once in the source, it records the comment's ID there.
- `changes`: edits on a branch, or in a fork,
  with its `repo`, `branch`, `pr_number`, `commit_shas`,
  whether it saves `direct`ly to the default branch,
  and `decision`: `draft`, `submitted`, `merged`, or `closed`.
- `event`: e.g., accepted, reassigned, or resolved.

Each has an author, like a request's requester.

### `ShareLink`

A link's access, and nothing about work done through it:

- `token_hash`, to look it up, and `token_encrypted`,
  so whoever made it can copy it again.
- `action`: `view`, `comment`, `suggest`, or `edit`,
  and its target, as a request's.
- `identity`: anyone with it, any Calkit account,
  or the recipient's verified email.
- `trusted`: whether comments made through it go straight in.
- `recipient_email`, `recipient_name`, and `request_id`,
  for a request emailed to someone without an account.
- `expires`, `max_uses`, `use_count`, `revoked`.

Using a link, by joining a project or starting a request,
counts once against `max_uses`, under a row lock.
Access a link grants records which link it was.

### `Project.public_collab`

`off`, `comment`, or `suggest`:
whether anyone who can read the project and signs in with GitHub
can start a request, commenting or suggesting changes in their fork,
without being asked.

## Trust

- **Writers'** comments and edits go straight into the project,
  or in a suggestion, if they choose.
- **Trusted collaborators**, e.g., a PI,
  given a trusted link or request by an admin,
  and signed in or with a verified email,
  have their comments committed straight to the default branch,
  credited to them.
- **Everyone else's** comments are staged on the hub until a writer
  accepts them, which writes them into the source in one commit per file,
  or rejects them, which deletes them.
  Their edits are suggestions: a branch the hub's GitHub App pushes,
  for someone sent a link,
  or a fork of their own, for the public or someone suggesting unasked.

## Flows

1. **Owner asks for comments on a document.**
   A request assigned to the recipient, waiting on them,
   sent to a Calkit user, who's notified, to an email, which gets a link,
   or as a link anyone can answer, which starts a request per person,
   so no one sees another's unaccepted comments.
   They comment in the document viewer and send,
   which passes the turn to the owner,
   who accepts, rejects, or replies, passing it back.
2. **Owner asks for suggested changes.**
   As above, with a `changes` item,
   submitted as a pull request, which a writer merges or closes.
3. **Admin asks for edits.**
   As above, with a `changes` item saving straight to the default branch.
4. **Admin invites someone to collaborate.**
   A share link to view or edit the whole project,
   granting access when used, with no request.
5. **Someone signs in only to send.**
   On a public project, a link that needs an account
   can be answered before signing in;
   signing in claims the request and sends it.
6. **Owner opens a project to the public.**
   With `public_collab` on, a visitor starts a request
   assigned to the writers,
   commenting, staged, or suggesting changes in their fork.
7. **Someone suggests changes unasked.**
   A request assigned to the writers, with a `changes` item in their fork.
8. **Writer asks for analysis work.**
   A request assigned to whoever does the analysis,
   targeting a figure, stage, or script, saying what to try.
   It's their to-do, Waiting while they ask questions,
   and done once they've pushed the change.
9. **Lead makes a to-do.**
   A request assigned to themselves or someone else,
   on the project or any part of it.
10. **Comment becomes a to-do.**
    A request targeting a comment by its ID,
    done once the comment is resolved in the source.
11. **Writer comments.**
    Committed straight into the source, with no request,
    unless it asks someone to act, when it can become one.
12. **Pull request made elsewhere.**
    A request assigned to the writers, with a `changes` item,
    found when the project's requests are listed,
    or, better, from the GitHub App's webhooks.

## Queue

A user's Collaboration page is one list across projects:
open requests waiting on them first,
i.e., assigned to them, or to the writers of a project they write to,
and waiting on the assignee,
or requested by them and waiting on the requester,
soonest due first, then the latest,
then those waiting on others.
A board groups the same requests by lane.

## Where records live

For now, requests are kept in the hub's database.
Later, trusted and accepted requests, with their conversation,
could be written into the project as Git refs, as git-bug does,
rather than tracked files, so they're distributed with every clone,
change nothing in the working tree, and can be left out of a public mirror.
Anything untrusted and unaccepted stays on the hub.

## Security

These carry over from the branch's first models:

- A link's token is after the "#" in its URL,
  and the frontend sends it to the API in a header,
  so it's in neither server's logs.
- Only admins make links or requests that grant access, ask for edits,
  or are trusted.
- A commit is credited to someone only with a verified email,
  since GitHub credits a commit to whichever account has its author email.
  Otherwise a `Suggested-by` trailer names them,
  marked "not signed in" for a name anyone could give,
  and an unverified email never goes in a commit,
  since history, and every pull request's head on GitHub, is for good.
- The hub writes staged comments into the source with Calkit's own comment
  writers, escaping what would run, e.g., a Quarto comment's backticks,
  which knitr and Jupyter run even escaped.
- A branch in the project's repo runs in its CI
  with a token that can write to it once its pull request is open,
  so only a link someone was sent, or a writer, makes one.
  The public answer in forks.
- Sign-in is put off until sending,
  so a busy reviewer sees what's asked before making an account,
  and nothing they save runs in CI until its pull request is open.

## Open questions

- **Names**: `ProjectRequest` and `RequestItem`,
  since a bare `Request` collides with FastAPI's,
  shown in the UI as requests, or a to-do when assigned to oneself?
- **Trust**: an admin-only option on a link or a request,
  only for people signed in or with a verified email?
- **Records**: the hub's database for now, and Git refs later?

## Later

- A `Session`: a stretch of work on a machine or in the hub,
  possibly by several people, with its coding agents and terminals,
  holding any number of requests' changes.
- Running a stage on someone's data, as a job a request asks for.
