# Helping people understand a project

<!-- prettier-ignore -->
!!! note
    This document was drafted by Anthropic's Claude Code from a discussion
    with Pete.

<!-- TODO: needs human review -->

What someone needs from a paper is to know what it claims,
whether they believe it, and whether it applies to their own work.
This is the reasoning behind how Calkit helps with that (#2450),
and behind the
[guide to understanding a paper](../tutorials/understanding-a-paper.md).
Full references are in `references.bib`.

## Depth comes in passes

Reading goes from a skim to the source,
and most readers should be able to stop early.

- Keshav's three passes for a paper
  ([2007](https://doi.org/10.1145/1273445.1273458))
  have been extended to code and data
  ([Nüst et al., 2018](https://doi.org/10.48550/arXiv.1806.09525)):
  skim, run it as given, then read the code,
  starting from what makes the figures and tracing back to the data.
- Nearly everyone starts with the abstract,
  but the order after that varies
  ([Shiely et al., 2024](https://doi.org/10.1371/journal.pone.0297034)).
  So every view should lead to the others,
  rather than assuming one path.

`calkit describe project` (#2255) is the skim.
`calkit show question` and `calkit describe file` go deeper.

## Start from one result, not the whole graph

An overview of a project works when it fits on a screen.
A pipeline graph often doesn't.
For large graphs, van Ham and Perer
([2009](https://doi.org/10.1109/TVCG.2009.108))
suggest starting from one node, showing its context,
and expanding on demand.
So tracing starts from a figure or value and goes upstream,
with what's nearest first.

## Guess first, then look

Rating your own understanding doesn't work well:
people overrate it until they have to explain something
([Rozenblit and Keil, 2002](https://doi.org/10.1207/s15516709cog2605_1)).
Prediction is a better test.
In a study of explanations of AI models,
how good users thought an explanation was
didn't predict whether it helped them
([Hase and Bansal, 2020](https://doi.org/10.18653/v1/2020.acl-main.491)).

Guessing also helps people learn, with limits:

- It helps with what was guessed at (g = 0.54), but not the rest (g = 0.04)
  ([St. Hilaire et al., 2024](https://doi.org/10.3758/s13423-023-02353-8)).
  A worksheet has to cover the claims that matter.
- Predicting data on a chart before seeing it improved recall,
  though only modestly
  ([Kim et al., 2017](https://doi.org/10.1145/3025453.3025592)).

This is why `calkit show question` has `--hide-answer`.
It's an option rather than the default,
since most of the time people want the answer.
A guess goes in `hypothesis`, so there's no new field to learn.

## Agents draft, people sign off

Two ways to make the worksheet both work:
people write their own questions, or an agent extracts them.
Writing them took longer, and people remembered no more than from
answering given ones
([Weinstein et al., 2010](https://doi.org/10.1037/a0020992)),
so an agent's draft is a reasonable default,
as long as the person still does the answering.

Agents aren't reliable enough to do more than draft:

- At their best, larger models found about 80% of a paper's claims,
  but only 60--70% of what they called claims were
  ([Javaji et al., 2025](https://doi.org/10.48550/arXiv.2506.08235)).
- Their summaries overgeneralize more than people's
  ([Peters and Chin-Yee, 2025](https://doi.org/10.1098/rsos.241776)).
- The best agent reproduced 38% of machine learning papers
  within a compute budget, even with code, data, and weights available
  ([Salunkhe et al., 2026](https://doi.org/10.48550/arXiv.2609.28850)).

So the `understand-paper` skill cites where the paper supports each answer,
never signs off,
and offers to hide its answers until the reader has guessed.
Deciding before seeing an AI's answer reduces overreliance on it,
though people like it less
([Buçinca et al., 2021](https://doi.org/10.1145/3449287)),
which is another reason to keep it optional.

People checking an AI's analysis look at both what it did
and whether the data makes sense
([Gu et al., 2024](https://doi.org/10.1145/3613904.3642497)).
These roughly match verification and validation,
which questions already record separately.

We tried the skill's drafting step once, on one paper.
Every number in the answers was in the paper,
and the agent noticed that the abstract claimed more than a table showed.
It also left out some robustness checks, which it listed.
One trial doesn't say how often it's right,
so people still need to check the draft.

## Running it is a check on the mechanics

Independent execution checks that code runs and gives the same outputs,
not that it's right
([Nüst and Eglen, 2021](https://doi.org/10.12688/f1000research.51738.1)).
So the guide treats reproducing a result as a step, not the goal.

Whether a result depends on the choices behind it is a separate question,
which multiverse analysis answers
([Steegen et al., 2016](https://doi.org/10.1177/1745691616658637)),
as does a specification curve
([Simonsohn et al., 2020](https://doi.org/10.1038/s41562-020-0912-z)).
Papers can let readers explore the alternatives themselves
([Dragicevic et al., 2019](https://doi.org/10.1145/3290605.3300295)).
Calkit needs nothing new for the analysis itself:
`iterate_over` and `parameters` run the combinations,
and a conditional answer says what they mean.

## Not known yet

None of the work above tested a whole project, i.e., a paper with its code,
data, and pipeline.
The way to find out is to time people answering the same questions about one,
with and without these views,
and score their answers.
