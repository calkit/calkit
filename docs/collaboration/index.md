# Collaboration

<!-- TODO: needs human review -->

Everyone works on the same project wherever they prefer:
on their own machine, in the Calkit hub, on Overleaf, or in Word.
What they contribute ends up in the project.
This page walks through common ways of working with people,
by what you want from them.

Anything someone has to do, e.g., review a draft or try another fit,
is a **to-do** on the hub.
Requesting something of someone gives them the access it needs,
and it waits on your **To-do** page until it's done.

## Let anyone suggest changes from a link

Open a document in the hub, select **Edit**,
and copy the page's address.
Anyone you send it to, e.g., in a GitHub discussion,
lands in the editor, with a preview that rebuilds as they type.
They don't need an account to try it.

When they select **Submit suggestion**, they're asked to sign in with
GitHub, and come back to their edits.
Their changes go in their own fork, as a pull request,
which shows up on the project's To-do page,
where you see the document with their changes tracked,
accept or dismiss each one, and select **Mark done**, which merges it,
or **Close**, or review it on GitHub.

This works on any public project unless you turn it off;
see [below](#let-the-public-comment-or-suggest).

## Get a PI's comments on a draft

1. Open the document in the hub and select **Share**.
2. Enter their email in **To**, set **Access** to **Comment**,
   and, optionally, add a message saying what you'd like.
   Their name and a due date are under **More options**.
3. Select **Send**, or **Create link** to send it yourself.

They're emailed a link of their own,
which opens the document with commenting on.
They don't make an account or type their name.
Their comments go straight into the document,
credited to them,
and show up on your To-do page to address.
When they're done, they select **Mark done**,
which closes the to-do.

Anyone holding that link can comment as them,
so it expires after 30 days by default,
and you can revoke it from the project's Collaborators page.

## Get comments from someone you don't know well

Share the document as above, but leave **To** empty,
which makes a link anyone can use, and send it however you like,
e.g., to a seminar audience or a mailing list.
They can give a name, which shows as not signed in,
and an email, which only you see.

Their comments wait on the hub, out of your project,
until you accept them.
Open the document to see them, marked "Pending review",
and select **Accept**, **Reject**, or **Accept all**.
Accepting writes them into the document;
rejecting removes them, so they never enter the project's history.

To skip the review for someone you trust,
turn on **Comments do not require approval**, under **More options**.

## Have someone suggest changes to a document

Share the document with **Access** set to **Suggest changes**.
They edit it in the hub,
and their saves go in a suggestion of their own,
which they submit when they're done,
as a pull request for you to review and merge,
from its to-do on the hub or on GitHub.

<!-- TODO: needs human review -->

Their suggestion goes on a branch in your project's repo,
where your GitHub Actions run on it as on your own.
For someone you trust less, turn on **Require GitHub sign-in**,
and it comes from their own fork instead,
as any outsider's pull request does, without your repo's secrets.
Only admins can leave it off.
A link that lets someone change anything expires,
after 30 days unless you say otherwise, in case it leaks.

Admins can set **Access** to **Edit directly** instead,
so their saves go straight into the project,
e.g., for a co-author writing a section.

A to-do can be about something that doesn't exist yet,
e.g., "Write the conclusion" for a section of `paper/paper.tex`,
in which case it gives access to the document it'll be in.

## Ask someone to change the analysis

On the project's To-do page, select **New request**,
give it a title saying what to try, e.g., "Try a quadratic fit",
and set **Path** to the script, notebook, or folder involved.
Send it to whoever does the analysis by their Calkit username.
A request can be for anything, e.g., a review, some writing,
or a new figure.

They see it on their To-do page,
where either of you can reply,
e.g., to ask which data to use.
It shows as **Awaiting input** while it's your turn to answer,
and they mark it **Done** once they've pushed the change.

Someone reading the paper can also comment where the result shows up,
e.g., on a figure's caption or a sentence with a number,
which the project's writers see on their To-do pages,
and with `calkit list comments` on their machine.

To note something for yourself, select **New to-do** instead.
It's yours unless you name someone else,
and it's added to the project's GitHub issues too.

## Work with a co-author on their own machine

On the project's Collaborators page, select **Invite**,
enter their email or Calkit username,
and set **Role** to **Write (collaborator)**.
Select **Add GitHub collaborator** instead to add them to the
project's GitHub repo directly.
Members of an organization get access to its projects through their
role in it.

They clone the project to their machine with:

```sh
calkit clone {owner}/{project}
```

They save and push their work with `calkit save`,
and get others' changes with `calkit sync`,
as described in [version control](../version-control.md).
To get your review first, they can push a branch and open a pull
request, which shows up as a suggestion on the project's To-do page.

Comments live in the documents' source files,
so they come along with the project.
List the open ones with:

```sh
calkit list comments --unresolved
```

Add one with `calkit new comment`,
or comment in VS Code with the Calkit extension.

## Keep writing in Overleaf or Word

Co-authors who prefer Overleaf can keep writing there:
the project's LaTeX documents [sync with Overleaf](../overleaf.md).
For reviewers who prefer Word,
[export a LaTeX document to Word](../tutorials/latex-word.md)
and bring their tracked changes back.

## Keep track of what's waiting on you

Your **To-do** page, in the hub's header,
lists to-dos across all your projects:

- **For you**: what's waiting on you,
  e.g., a review you were asked for, comments to address,
  or suggestions to review, soonest due first.
- **Sent**: what you asked others for,
  with what's come back, e.g., "4 back, 2 open".

They're on a board, with lanes for **Backlog**, **Ready**,
**In progress**, **Awaiting input**, and **Done**,
which shows what was done lately, e.g., in the past 2 weeks.
Drag one to another lane to move it, or show them as a list.
Open one to reply, mark it **Done**,
**Remind** whoever it's waiting on,
copy its link again, or go where it's done.
A comment's to-do opens its document on that comment,
and is done once the comment is resolved.

A project's To-do page lists the project's to-dos,
with its GitHub issues among them:
closing one in either place closes the other,
and replies made in either show in both.
Its Collaborators page lists who has access and the links you've sent,
which you can revoke.

## Let the public comment or suggest

On a public project, anyone can comment or suggest changes by signing
in with GitHub, as they could open a pull request on GitHub.
Their changes go in their own fork,
so your GitHub Actions treat them like any outsider's pull request,
without your repo's secrets,
and their comments wait for your review.

To limit that, set **Open to public** on the project's Collaborators
page to **Comments** or **Off**.

## Access levels

- **Read**: view a private project.
- **Write**: edit the project, and make requests.
- **Admin**: also invite people, give edit access,
  and take suggestions from people not signed in.
- **Owner**: full control of the project.

A request gives access to only what it's about,
e.g., one document and the files in its folder,
so you don't need to give someone access to the whole project
to get their help on part of it.
On a private project, it also lets them read the rest.

## What runs where

Comments waiting for your review never enter the project's history,
or run in its GitHub Actions, until you accept them.
The hub writes comments into the source so nothing in one runs,
e.g., a Quarto comment's inline code.

Suggestions from someone you sent a request go on a branch in your repo,
which Calkit's GitHub App pushes,
so they need no GitHub account.
Once submitted, your GitHub Actions run them with your repo's secrets,
so only ask people you trust with that to suggest changes.
