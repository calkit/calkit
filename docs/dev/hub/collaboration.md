# Design notes: collaboration

<!-- prettier-ignore -->
!!! note
    This document was drafted by Anthropic's Claude Code from discussions
    with Pete.
    It's the design the collaboration work was rebuilt on,
    replacing the branch's `CollabRequest` and `ChangeSet` models.
    Not built yet: GitHub webhooks,
    so issues and pull requests are read when a project's todos are
    listed, and an issue's comments when its todo is opened,
    and comments made outside the hub becoming todos.

<!-- TODO: needs human review -->

How people work together on a project through the hub,
so a project lead who knows Git can get comments, edits, and analysis work
from collaborators who don't,
and everyone has one list of what's waiting on them.
Not user-facing; see [collaboration](../../collaboration/index.md) for that.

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
  e.g., a PI asked to review a draft,
  who should be able to open a link, do the work, submit, and move on,
  without making an account.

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
  A todo is assigned to one person, or the project's writers,
  since several assignees leave it unclear whose it is.
- **No sign-up in the way.**
  Someone sent a link does what's asked without making an account,
  which they're offered afterward, never required to.

## Model

A todo is something someone has to do,
like a GitHub issue and pull request flattened into one thing:
a plain ask, a comment to address, or suggested changes to review.
Access is separate:
sending a todo grants what doing it needs.

### `Todo`

- `id`, `project_id`, `number`, numbered per project, e.g., `#12`.
- `title`, `body`, `due`.
- Target: `target_kind`, `target_path`, `target_key`,
  addressed as [named entities](../named-entities.md) are,
  all optional and not checked against the project,
  since what a todo is about may not exist yet, e.g.,
  "write the conclusion" targets section `conclusion` of
  `paper/paper.tex`, "fix the fit" targets stage `fit`,
  and a plain project todo has no target.
- `kind`, saying what it carries, if anything:
  - None: just the ask, e.g., "review the intro" or "try another fit".
  - `comment`: a comment on a document or PDF,
    with its `path`, `anchor`, e.g., its line and highlighted text,
    or its place in a PDF, and `comment_state`:
    `pending` on the hub, `in_source` once written into it,
    with the comment's ID there, or `rejected`.
  - `suggestion`: suggested changes on a branch or in a fork,
    with its `repo`, `branch`, `pr_number`, `commit_shas`,
    whether it saves `direct`ly to the default branch,
    and `suggestion_state`:
    `draft`, `submitted`, `merged`, or `closed`.
- `parent_id`: the todo it answers,
  e.g., a PI's comment answering the ask to review a draft.
- Creator: `created_by_user_id`,
  or, for someone without an account, the `link_id` they came through,
  whose recipient it's credited to,
  or a `guest_name`, `guest_email`, and `secret_hash`,
  for someone answering a link anyone can.
- `assignee_user_id`: one person, or none for the project's writers,
  or `assignee_email`, for someone without an account,
  claimed when they sign up with it.
- `waiting_on`: `assignee` or `creator`,
  whose turn it is in its conversation.
- `status`: `open`, `done`, or `dismissed`.
- `stage`: `backlog`, `ready`, or `in_progress`,
  how far along it is while open, for a board's lanes.
- `issue_number`: the GitHub issue it's mirrored to.
  A plain todo made on the hub is made there too,
  and an issue made there is a todo here,
  each closed with the other.
  What an issue has no place for, e.g., its stage,
  is kept in a comment at the end of the issue's body,
  which GitHub doesn't show.

Every comment is a todo until resolved,
including those made outside the hub, e.g., on a machine or in Overleaf,
which the hub finds in the project's documents when they're pushed,
since the source is their record.
A comment worth keeping with nothing left to do is resolved,
which keeps it in the source, marked resolved, and off everyone's list;
one not worth keeping is deleted.
A comment todo stays the same todo for its whole life:
pending on the hub, if from someone untrusted,
then in the source, once accepted, or straight away if trusted,
still open, as something to address,
and done once resolved there, or dismissed if rejected.
A suggestion is done once merged, or dismissed once closed.

### `TodoReply`

Conversation on a todo: a question, an answer, or "Done".
A reply never becomes a todo itself,
though one could be made from it.
Anything someone else has to act on is a todo of its own,
e.g., a comment on a document, which is about the document, not the ask.
A comment todo's replies are its thread:
written into the source with it when it's accepted,
or there already, once it is.

### Access

- **`UserProjectAccess`**, as now, for the whole project,
  e.g., an invited collaborator's write access,
  or read access a link grants when used.
  It could gain an `expires`, checked where project access is computed.
- **`ProjectPartAccess`**, for part of a project:
  a target, as a todo's,
  an `action`: `view`, `comment`, `suggest`, or `edit`,
  whether comments are `trusted`, i.e., committed straight in,
  whether suggestions go `in_fork`, which needs GitHub sign-in,
  an optional `expires`, the `todo_id` that granted it,
  and either a `user_id` or a `link_id`.
  A user's, kept by using a link signed in, has that link's `via_link_id`,
  so revoking the link takes it too.
  A target that doesn't exist yet is granted on what encloses it,
  e.g., a section's document.
  It's a table of its own, since `UserProjectAccess` is one row per user
  and project, looked up by that pair,
  and caches what GitHub grants,
  so rows for parts would break its lookups,
  or leak into project-wide checks.
- **`ProjectAccessLink`**, a secret link:
  `token_hash`, to look it up, and `token_encrypted`,
  so whoever made it can copy it again,
  `identity`: anyone with it, any Calkit account,
  or the recipient's verified email,
  a recipient's `name` and `email`, for a personal link,
  `expires`, `max_uses`, `use_count`, `revoked`,
  and the access it gives:
  a `UserProjectAccess` role once used,
  or the `ProjectPartAccess` rows pointing to it.
  Using one counts once against `max_uses`, under a row lock.
  Revoking one stops it and removes what users kept by using it,
  but not a role it was made to grant.

### `Project.public_collab`

`off`, `comment`, or `suggest`:
whether anyone who can read the project and signs in with GitHub
can make todos on it without being asked,
commenting, staged, or suggesting changes in their fork.
`suggest` by default, since anyone can open a pull request from a fork
on GitHub anyway,
and it lets a link to a public project's editor work for whoever
follows it:
they edit before signing in, and sign in to submit.

## Personal links

A link made for one person, e.g., a PI asked to review a draft:

1. The lead enters their name and email,
   which the hub keeps with the link, not in its URL,
   and emails it to them, by default,
   so having it roughly means having that inbox.
2. They open it, landing on what they were asked to do,
   e.g., the section to review,
   with no sign-up and no name to type.
3. Their comments are trusted, going straight into the source.
   Their edits are a suggestion, unless an admin let them edit directly,
   since those would run in CI with the project's secrets.
4. They select **Submit** and are done,
   and are offered an account to keep what they did, never required to.

A personal link has one recipient, expires by default,
and can be revoked, since anyone holding it can act as them.

## Credit

- A signed-in user with a verified email is a commit's author.
- A personal link's recipient, vouched for by the lead,
  is credited with a `Co-authored-by: Name <email>` trailer,
  which GitHub shows on the commit,
  linking whichever account has that email.
  Their email is in history for good,
  so it's public on a public project,
  and a mistyped one credits someone else.
- Someone answering a link anyone can answer is credited with a
  `Suggested-by: Name` trailer, marked "not signed in",
  since anyone could give that name,
  and their email, if given, is kept on the hub.

## Views

- **For you**: open todos assigned to the user,
  or to the writers of a project they write to,
  and waiting on the assignee,
  or created by them and waiting on them,
  soonest due first, then the latest.
- **Sent**: todos the user created, assigned to someone else,
  with each one's status, due date, how long it's waited,
  and what came back, e.g., "4 comments",
  since a lead's progress often hinges on others' replies,
  and they're the one who follows up.
  **Remind** emails or notifies the assignee again.
- **Board**, the default: the same todos in lanes:
  Backlog, Ready, and In progress, by its stage;
  Awaiting input, open and waiting on the creator, e.g., for an answer;
  and Done, for those done lately, e.g., in the past 2 weeks.
  Dragging one to another lane sets its stage, whose turn it is,
  or its status.
  A reply from whoever it's waiting on passes the turn back.

## Flows

1. **Lead asks a PI to review a draft.**
   A todo assigned to the PI, or to a personal link for them,
   targeting the section, with a due date,
   granting trusted comments on the document.
   Each comment they make is a comment todo,
   whose parent is the ask, assigned to the lead.
   Submitting replies "Done" to the ask and closes it,
   and the comments show up in the lead's For you,
   to address and resolve.
2. **Lead asks someone untrusted for comments.**
   As above, but through a link anyone can answer,
   so their comments are pending until the lead accepts them,
   writing them into the source in one commit per file,
   or rejects them, deleting them.
3. **Lead asks for suggested changes.**
   A todo granting suggest on its target.
   Their edits are a suggestion todo, answering it,
   submitted as a pull request, which a writer merges or closes.
4. **Admin asks for edits.**
   As above, granting edit, so the suggestion saves straight to the
   default branch.
5. **Lead asks a writer to write something.**
   A todo targeting what may not exist yet,
   e.g., the paper's conclusion, granting edit on its document,
   done once they've written it.
6. **Writer asks for analysis work.**
   A todo assigned to whoever does the analysis,
   targeting a figure, stage, or script, saying what to try,
   Waiting while they ask questions,
   and done once they've pushed the change.
7. **Lead makes a todo.**
   Assigned to themselves, or someone else,
   on the project or any part of it.
8. **Admin invites someone to collaborate.**
   A link, or a direct grant, of a `UserProjectAccess` role,
   with no todo.
9. **Owner opens a project to the public.**
   With `public_collab` on, a visitor's comments and suggestions are todos
   assigned to the writers, staged or in their fork.
10. **Someone suggests changes unasked.**
    A suggestion todo assigned to the writers, in their fork.
11. **Writer comments.**
    Committed straight into the source, as a comment todo,
    done once resolved.
12. **Issue or pull request made on GitHub.**
    A plain or suggestion todo assigned to the writers,
    with its comments as replies,
    kept up to date by the GitHub App's webhooks.
13. **Someone follows a link to a public project's editor.**
    They edit, with the preview rebuilding, before signing in,
    then sign in with GitHub to submit,
    which makes a suggestion todo in their fork, as in 10.

## Where records live

For now, todos and their replies are kept in the hub's database.
Later, trusted and accepted ones could be written into the project as Git
refs, as git-bug does, rather than tracked files,
so they're distributed with every clone,
change nothing in the working tree,
and can be left out of a public mirror.
Anything untrusted and unaccepted stays on the hub.

Moving a todo on the board changes only the hub's record,
and its GitHub issue's, if it has one; nothing is committed.
Planned, not built:

- A comment on something with no source to hold it, e.g., a figure,
  is kept in the project under `.calkit/comments`,
  as a document's comments are kept in its source.
- `calkit list todos` lists what's open, unresolved comments included,
  and something like `calkit update comment --resolve --id ...` resolves
  one from a machine.
- Someday, plain todos might be kept in the project too,
  e.g., in `TODO.md` files.

Whether these are tracked files or Git refs is open.

## Security

- A link's token is after the "#" in its URL,
  and the frontend sends it to the API in a header,
  so it's in neither server's logs.
- Only admins grant edits, access to a whole private project,
  or, by a link, suggestions outside a fork
  or comments from someone not signed in that skip review.
- The hub writes comments into the source with Calkit's own comment
  writers, escaping what would run, e.g., a Quarto comment's backticks,
  which knitr and Jupyter run even escaped.
- A branch in the project's repo runs in its CI
  with a token that can write to it once its pull request is open,
  so only someone sent a link by an admin, or a writer, makes one.
  The public suggest in forks, as does anyone whose access says so,
  and a link that lets its holder change anything always expires.

## Visibility

Todos follow the project, as GitHub issues and pull requests do:
on a public project, anyone can see them and their replies,
and on a private one, anyone who can read it,
or the part a todo is on.
What's pending on the hub, e.g., an untrusted person's comment,
is seen only by whoever made it and the project's writers,
until accepted.

## Later

- A `Session`: a stretch of work on a machine or in the hub,
  possibly by several people, with its coding agents and terminals,
  holding any number of suggestions.
- Running a stage on someone's data, as a job a todo asks for.

<!-- TODO: needs human review -->

- Todos and comments kept in the project's repo,
  without a diff for whoever pulls, e.g., with git-bug or Git objects of
  our own, rather than tracked files.
- A todo's priority, to sort a board's lanes by,
  which are sorted by due date, then latest updated.
