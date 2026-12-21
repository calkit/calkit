# Collaboration

<!-- TODO: needs human review -->

Calkit enables multiple modes of collaboration to support different
roles, access needs, and skill sets.
Everyone works on the same project, wherever they prefer to work:
on their own machine, in the Calkit hub, on Overleaf, or in Word,
and what they contribute ends up in the project's repo.

## Personas

- **Lead**: Does most of the analysis and writing. Requests contributions from
  others on the team.
- **Co-lead**: Similar to the lead, sharing the analysis and writing,
  but may want their changes reviewed before they go in.
- **Writer**: Doesn't do much analysis work, but will make significant writing
  and editing contributions to documents.
- **Reviewer**: Mostly provides comments and minor edits to documents.

Leads and co-leads are often "hackers" who work on their own machines,
in an editor like VS Code, with the project cloned.
Writers may do the same, but most prefer to work in the browser.
Reviewers usually only need a link.

## Workflows

For much of the project, the lead will be pushing directly to the main
branch.
The co-lead may do the same, or might work through pull requests to get
a review before merging.
They typically will not use a fork for this.
Writers might be given access to only a document.
Reviewers are asked to comment on a document,
and need no access to the rest of the project,
nor, on a public project, an account.

| Persona  | Access                             | Works                      | Their changes go                           |
| -------- | ---------------------------------- | -------------------------- | ------------------------------------------ |
| Lead     | Owner or admin                     | This machine, the hub      | Straight to the main branch                |
| Co-lead  | Write or admin                     | This machine, the hub      | Main branch, or a pull request             |
| Writer   | Write, or a request for a document | The hub, Overleaf, or Word | Main branch, or a suggestion to review     |
| Reviewer | A request to comment or suggest    | The hub                    | Comments or a suggestion for you to accept |

## Giving people access

On the hub, a project's **Collaboration** page lists who has access and
what's been asked of whom.
People get one of four access levels:

- **Read**: view a private project.
- **Write**: edit the project, and ask others for feedback.
- **Admin**: also invite people and ask for edits.
- **Owner**: full control of the project.

To give someone access, select **Invite**,
which asks them to view or edit the whole project.
Send it to a Calkit user, who's notified,
or to an email, or make a link to send yourself.
They get access once they accept.
Select **Add GitHub collaborator** to add someone to the project's
GitHub repo directly.
Members of an organization get access to its projects through their
role in it.

You don't need to give someone access to the whole project
to get their feedback on part of it.
Ask them for it instead, as described below.

## Working on your own machine

Leads, co-leads, and anyone else who wants to
clone the project and work on it locally:

```sh
calkit clone {owner}/{project}
```

Commit and push with `calkit save`, and get others' changes with
`calkit sync`,
as described in [version control](version-control.md).
Pushing straight to the main branch is fine for most work.
To get a co-lead's review first, push a branch and open a pull request,
which the project's Collaboration page lists as a suggestion.

Comments live in the documents' source files,
so they come along with the project.
List the open threads with:

```sh
calkit list comments --unresolved
```

Add one with `calkit new comment`,
or comment in VS Code with the Calkit extension.
Comments others made in the hub are committed into the source once
accepted, so they show up after you sync.

## Working in the browser

Writers, and anyone else who'd rather not clone the project,
can edit documents in the hub.
Open a document from the project's **Documents** page and select its
edit button.

Collaborators who can write to the project are editing:
their saves go straight to the main branch.
Everyone else is suggesting:
their saves go in a suggestion of their own,
which they submit when they're done,
as a pull request for the project's writers to review and merge.
Writers can switch to suggesting from the editor's toolbar,
e.g., to get a lead's review of a big rewrite.
See [documents](documents/index.md#editing-and-suggesting) for more.

Writers who prefer Overleaf can keep writing there:
the project's LaTeX documents [sync with Overleaf](overleaf.md).
For reviewers who prefer Word,
[export a LaTeX document to Word](tutorials/latex-word.md)
and bring their tracked changes back.

## Asking for feedback

To ask someone to comment on, suggest changes to, or edit something,
select **Share** in a document's viewer or editor,
**New request** on the project's Collaboration page,
or **Ask for feedback** on your own Collaboration page.
Choose what to ask for:

- **Comment**: they read the document and comment on it.
- **Suggest changes**: they edit it, and submit their changes for you to
  review.
- **Edit directly**: their saves go straight to the main branch.
  Only admins can ask for this.
- **View**: they read it.

A request can be for the whole project, one document,
which includes the files in its folder, or a path.
Add a message saying what you'd like, and, optionally,
a due date, which orders their list, and an expiry date,
after which the request stops working.

Send it to a Calkit user, who's notified on the hub and by email,
to an email, which gets a link,
or make a link to send yourself.
Choose who can answer it:

- **Anyone with link**: on a public project, anyone, without signing in,
  only to comment or view.
  They can give a name, which shows as not signed in,
  and an email, which only you see.
  This is the easiest way to get a busy PI's comments.
- **Signed in**: anyone with a Calkit account.
- **Verified email**: someone signed in with the email you sent it to.

On a public project, someone asked to comment or suggest
by either of the last two can start before signing in,
and signs in, or makes an account, when they send their work.

You can copy a request's link again from the Collaboration page,
cancel a request, which can't be undone,
or mark it completed.

## Reviewing what comes back

Comments from someone who can't write to the project
wait on the hub, out of your project, until you accept them.
Open the document to see them, marked "Pending review",
and select **Accept**, **Reject**, or **Accept all**.
Accepting writes them into the document's source in one commit,
crediting whoever made them;
rejecting deletes them, so they never enter the project's history.

Suggested changes come back as pull requests.
Review and merge them on GitHub, or close them.
A merged or closed suggestion is done.

A request sent to one person is completed when they submit their
suggestion, or once you accept their comments.
A link anyone can answer is completed once you accept something from it,
though its link keeps working for anyone else you sent it to.

## Your Collaboration page

Your **Collaboration** page, in the hub's header,
lists what's waiting on you across all your projects, first:

- requests sent to you, soonest due first,
- others' suggestions to review, and
- documents with comments to review,

then the requests you sent,
each with how many suggestions and comments it brought back.
Select one to open it where you act on it,
e.g., a document's viewer to accept its comments.
Filter to what's **For you** or **Sent**,
and to what's **Active** or **Done**.
A request sent to you can be accepted and opened, marked **Done**,
or declined.

## Asking for changes to the analysis

Writers and reviewers often want to try something different in the
analysis, e.g., another fit, a new figure, or a different threshold.

Someone who can write to the project can send a request to a lead,
or whoever does the analysis,
for the script, notebook, or folder involved:
ask them to suggest changes to it, or, as an admin, to edit it,
and say what to try in the message.
It's listed on their Collaboration page, soonest due first,
for them to open, mark done, or decline.

Reviewers, who can't send requests,
can comment on the document where the result shows up,
e.g., on a figure's caption or a sentence with a number,
which the lead sees once the comment is accepted,
and in `calkit list comments` on their machine.

Replying to a request, and a board of everyone's requests,
aren't supported yet.

## Opening a project to the public

On a public project, people suggest changes without being asked
by signing in with GitHub.
Their changes go in their own fork,
so your GitHub Actions treat them like any outsider's pull request,
without your repo's secrets.

To let anyone who can read the project comment or suggest changes,
set **Open to public** on its Collaboration page to **Comments** or
**Suggestions**.
They still sign in with GitHub, and their work goes in their own forks.

## What runs where

Comments from someone who can't write to the project never enter the
project's history, or run in its GitHub Actions, until you accept them.
The hub writes them into the source so that nothing in a comment runs,
e.g., a Quarto comment's inline code.

Suggestions answering a request you sent go on a branch in your repo,
which Calkit's GitHub App pushes,
so those people need no GitHub account.
Once submitted, your GitHub Actions run them with your repo's secrets,
so only send such requests to people you trust with that.
