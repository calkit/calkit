# Design principles

<!-- prettier-ignore -->
!!! note
    This document was drafted by Anthropic's Claude Code from Pete's notes.

<!-- TODO: needs human review -->

## Reuse without losing the trail

<!-- TODO: needs human review -->

Reproducibility is necessary, but it isn't the main problem.
What a project makes, e.g., figures, tables, and values,
makes its way out into the world:
into presentations, documents, emails, and Slack,
and into other people's work.
On the way, each copy loses where it came from,
so nobody can tell whether it's out of date,
update it when the analysis changes,
or follow it back to how it was made.

Calkit's main job is to let people reuse what a project makes anywhere,
while every copy keeps a trail back to where it was made:
how, from what, and at which commit,
whether it's still current,
and how to make it again.

This is where Calkit differs from literate programming.
A notebook keeps a result next to its code by putting them in one file.
Calkit lets each part be worked on in its own tool and context,
and reused in other documents,
without breaking the link between a copy and where it came from.

### The copy carries the trail

<!-- TODO: needs human review -->

People rarely keep research in one repo.
More often it's a distributed monolith:
an analysis repo, a paper on Overleaf, a deck on someone's laptop,
a figure in another group's docs,
each its own piece but all one body of work.
A composite, e.g., a deck, a paper, or a document,
gets sent out of orbit, so to speak:
emailed, copied into another project, opened by someone who has only it.
So the trail has to travel with the copy,
and Calkit should be able to do a lot with only the composite:
find the projects its components came from,
say which are out of date,
and run their pipelines to update them.

- **Anything taken out of context keeps a reference to where it was made,**
  whether a composite or one figure or value sent out on its own,
  so it can be synced,
  a fix made at its origin can be traced to every copy it hasn't reached,
  and someone holding only the copy can find the context behind what it
  means.
- **Every component has one origin, and can be used in many places.**
  A composite records the origin of each component it shows,
  as hub, owner, project, and path,
  since one deck or paper can draw from several projects.
  Each format keeps it where it can,
  e.g., a hidden tag on a PowerPoint shape;
  an image sent on its own can carry a kit.
- **A composite has at most one home,**
  the project that tracks it, e.g., exports or syncs it,
  and it records that home too,
  as a project records the Overleaf project or deck it connects to.
  The link is kept on both sides.
- **The pointer in the copy is the record;**
  an index of where each component is used,
  e.g., on the hub, is built from those pointers as Calkit sees them,
  so it can be rebuilt and never decides anything.
- **An origin is found from what's at hand**:
  a clone of its project on this machine, then the hub.
  With neither, the copy still says where it came from and at which
  version, just not whether that's still current.

## For people, with agents as helpers

A project is a place where people do research together,
and agents are helpers in it, not its audience.
Anyone involved should be able to tap in:

- **To contribute,**
  from the tools they already use,
  e.g., a PI commenting in the browser,
  a coauthor editing in Word or Overleaf,
  or a student running a stage on a cluster,
  without needing to learn Git.
- **To get value out,**
  by following a result back until they understand it,
  reusing it with its context,
  or picking the project up for the next question.

Being able to see how results were made is there so people can understand,
steer, and judge the work.
Agents can take over drudgery and help people understand,
but judgment stays with people.
Research made by agents only for other agents would leave people out of
their own work.

## Everything travels with the project

A project's parts are coupled:
data, environments, the pipeline, outputs, the writing,
and the conversations about them.
A change to one ripples through the rest,
so they belong in the project, versioned together.

The status quo spreads them across systems that don't keep them:
environments set up by hand on one machine,
outputs left as artifacts on a CI service,
reviews in GitHub or Overleaf comments,
and analysis treated as a product separate from the writing it supports.
Each split is a place where the chain from data to paper breaks,
and each hop between systems slows iteration.

So:

- **Config lives in the project**
  and says what a machine must provide,
  rather than relying on how a machine happens to be set up.
  Only what truly differs per machine,
  e.g., where its external storage is,
  is set per machine,
  and the project says what it needs.
- **Outputs are versioned with the project**
  and pushed to durable storage,
  not left in a cache, a CI run, or someone's downloads folder.
  A cache on an external drive is fine.
  An output that only exists there isn't.
- **CI is a place to run the pipeline, not to keep its outputs.**
  Code is what makes the outputs,
  so they're parts of the same system and viewed together.
  CI services like Buildkite or GitHub Actions can run stages,
  but their outputs go back into the project,
  rather than staying as artifacts on the service,
  where they expire and are cut off from the code that made them.
- **Conversations about the work**,
  e.g., comments and issues,
  sync into the project rather than living only in a service.
- **Analysis and writing are one project**,
  so a figure in a paper leads back to the code and data that made it.

<!-- TODO: needs human review -->

## Easy views on complete information

A paper is lossy compression:
the PDF keeps the argument and drops how each result was made.
A compendium of everything with no structure loses nothing,
but is hard to understand.
The status quo is the first,
and information is lost at each step from data to paper.

Calkit keeps all of it,
with views on top that are easy to understand,
following Shneiderman's
[visual information-seeking mantra](https://www.cs.umd.edu/~ben/papers/Shneiderman1996eyes.pdf):
overview first, zoom and filter, then details on demand,
e.g., a paper's figures,
then the stages behind one of them,
then the exact command, inputs, and commit.

The structure for those views comes from the connections researchers
define,
e.g., a stage's inputs and outputs,
or where a figure was imported from,
so nobody, person or agent, has to take in the whole project to work on
part of it.

Literate programming documents, e.g., notebooks,
work well as modules with limited context,
e.g., one that makes a single figure.
As the container for everything,
they give one monolithic view with all of its context at once.
So Calkit keeps the parts modular,
e.g., a notebook, its data, and the paper as separate files,
each worked on in its own tool,
and keeps all the information by connecting them.

## Cohesion and modularity without fragmentation

Keeping parts together doesn't mean one tool or one service.
Parts stay modular:
they can be stored in different places, run on different machines,
and use whatever tools fit,
e.g., Git, DVC, Overleaf, or an HPC cluster.
What Calkit avoids is fragmentation,
meaning parts that can't find each other,
or that live somewhere that won't last.
Every part is reached from the project,
e.g., a file by its path in the project wherever it's stored,
and stays usable without Calkit,
e.g., as a plain DVC remote.

Separating coupled parts reduces what people see at once,
not what they have to keep in sync.
The coupling moves into people's heads and manual transfers,
which is where outputs go stale.
So focus comes from views, not distance.
Subprojects are the main way to get it:
a paper, a study, or a set of decisions can be its own subproject,
e.g., a paper as a subproject of the software it reports on,
worked on, run, and reviewed on its own,
with views and CI that only show that part,
so neither people nor agents need the whole project in mind at once.
Subprojects have to be cheap to create and use,
or people will reach for separate repos instead.
The goal is to keep what people hold in mind small enough
that one project, however big, stays manageable,
so a split is only made for a real separation.

These are the real separations,
and those parts live in separate projects that stay connected:

- **Visibility:**
  a paper often stays private until submission while its software is public.
- **Access:**
  coauthors may edit the paper but shouldn't push to the software.
- **Lifecycle:**
  paper drafts shouldn't mix with the software's release history.

A connected project pins the other at exact commits
and imports its outputs with where they came from,
so staleness shows across projects as it does within one.

<!-- TODO: needs human review -->

## Working with fragmentation

People split work up to keep what they have to hold in mind small:
a new repo for a paper,
plots made from downloaded copies,
a figure committed to another repo's docs by hand.
Calkit works with that tendency rather than trying to correct it.
Some splits land in the wrong place,
but they felt right to the people who made them,
and merging everything first is a bigger ask than anyone will take on.

What Calkit does is keep the pieces tied together,
with the channels of information between them open, unimpeded,
and easy to understand and use:

- **Connecting comes first.**
  A project links to the pipeline, repo, or project where something was
  made, as it is,
  without the other side adopting Calkit.
- **A connected result can be followed back**
  to how and at which commit it was made,
  what changed since,
  whether it's out of date,
  and how to rerun it,
  without relearning the other project.
- **Rerunning updates every copy,**
  e.g., a figure in another repo's docs or on Overleaf,
  so nobody transfers it by hand.
- **Each project stays small.**
  People work with only the context they need,
  and the connections carry the rest.

<!-- TODO: needs human review -->

## The project is the source of truth

People stay in control of their projects in their own repos.
A change is applied by committing it to the project and pushing,
not by editing a record on the Calkit Hub.
The hub's database is an index:
when a project is pushed,
the hub reads what it declares,
e.g., its questions, datasets, publications, and subprojects,
so they can be searched across projects.
Only what's declared is indexed,
not files found by looking, e.g., an image that looks like a figure.
Nobody edits the index directly,
and it never holds the only copy.

This can make some things slower,
e.g., a new subproject shows up on the hub once its superproject is
pushed,
but it keeps control distributed.
Centralizing scientific research in one service is a risk,
whether that's the Calkit Hub,
or GitHub, which already hosts much of it.

The hub does connect what a project can't define and share,
e.g., people, their accounts on external services,
and the credentials the hub uses on their behalf.
So collaborators stay on the hub,
while comments and issues still kept there or on GitHub are moving into
projects (#2223).

## Integration by default

People do the best they can with the tools they have.
They pick the best place for code, the best writing tool,
and the best pipeline runner,
and connecting them comes last,
so it's done by hand, if at all.
Calkit has to make integration so painless that it happens by default:

- **People keep their tools.**
  Calkit connects the code host, writing tool, and runner people already
  use, from inside them,
  e.g., the browser extension on Overleaf or the GitHub Action,
  rather than asking anyone to switch.
- **Integration is a side effect of what people already do.**
  Saving, pushing, and running record what was made and where it came
  from, with no separate step to import or promote it.
  Capturing is cheap by default,
  and what's cited, e.g., by an answer or an accepted change,
  is what's kept.
- **Extra steps are counted.**
  A feature should add no steps over working by hand,
  after a one-time setup.
  When something has to be asked,
  it's asked once, when the answer pays off.
- **Established tools show through; new ones stay underneath.**
  <!-- TODO: needs human review -->
  When people already use a tool, e.g., uv, Conda, or renv,
  its environment kind keeps its name and its own files,
  so they can bring what they know and have into a project.
  A tool few people use yet, e.g., mip for MATLAB packages,
  is something Calkit uses to do a job,
  so it's hidden under a kind named for what people do know,
  e.g., `matlab`, and can be swapped out later.

<!-- TODO: needs human review -->

## The pipeline contract

What the pipeline makes has to be reproducible,
so whatever a stage runs is managed:
its environment, the apps it needs from the system,
and a record of the versions that made each output.
Anything outside the pipeline is a throwaway and needs none of that,
e.g., a `.docx` made from the CLI to send a coauthor for comments.
Supporting something as a stage is what commits Calkit to making it
reproducible.

Who's responsible for a requirement depends on who chose it:

- **What Calkit chooses, Calkit manages.**
  When a stage's kind, one of its parameters,
  or its environment's kind sets the app it runs,
  e.g., Word for a `word-to-pdf` stage or Conda for a `conda` environment,
  that app is a requirement without being declared,
  and Calkit checks it and offers to install it.
- **What the user writes into a command, the user declares.**
  When an app is named in a command stage's arguments,
  e.g., `--engine word`,
  Calkit can't know it's needed,
  so the stage or its environment declares it.
