<!-- TODO: needs human review -->

# Understanding a paper

A paper keeps the argument and leaves out most of how each result was made.
Reading it tells you what the authors concluded,
but not always whether you'd conclude the same,
or whether it holds for your own problem.

This guide goes from the abstract to the data in steps,
each deeper than the last, so you can stop when you know enough.
It extends the three-pass method for reading a paper
([Keshav, 2007](https://doi.org/10.1145/1273445.1273458))
and for reading the code and data behind one
([Nüst et al., 2018](https://doi.org/10.48550/arXiv.1806.09525)).
The result is a worksheet of questions and answers,
kept in a Calkit project next to the evidence for each.

| Step                                                                | Stop here if                             |
| ------------------------------------------------------------------- | ---------------------------------------- |
| 1. [Skim the paper](#1-skim-the-paper)                              | It isn't relevant to you                 |
| 2. [Write down questions and guesses](#2-write-down-your-questions) |                                          |
| 3. [Make it a Calkit project](#3-make-it-a-calkit-project)          |                                          |
| 4. [Reproduce the main results](#4-reproduce-the-main-results)      | You only need to know that it reproduces |
| 5. [Follow results back](#5-follow-results-back-to-the-data)        | You only need to know how it was done    |
| 6. [Test the decisions](#6-test-the-decisions)                      | You only need to know if it's robust     |
| 7. [Answer and sign off](#7-answer-and-sign-off)                    |                                          |

It works the same for a coauthor's paper,
or for one an AI agent mostly wrote.
If you're reviewing a paper for a journal, see
[peer reviewing a paper](peer-review.md) instead,
since the manuscript is confidential.

## 1. Skim the paper

Take five to ten minutes to read the title, abstract, headings, figures,
and conclusions.
Note where the code and data are, if they're available.
Then decide whether it's worth going on.

If it's already a Calkit project, get a copy and look at what's in it:

```sh
calkit clone someone/their-project
cd their-project
calkit list questions
calkit list figures
calkit status
```

`calkit list questions` leaves out the answers,
so you can still guess them in the next step.

## 2. Write down your questions

Before reading further, write down what you want to know,
and guess each answer.
Guessing first helps you learn the answer,
but only for what you guessed at
([St. Hilaire et al., 2024](https://doi.org/10.3758/s13423-023-02353-8)),
so make sure the main claims are covered.
Some good ones to start with:

- What's the main claim, and how big is the effect?
- How was it measured or calculated?
- Which decisions could change the answer,
  e.g., what was excluded, or which model was used?
- Where wouldn't it hold?

Calkit projects keep [questions](../questions.md) in `calkit.yaml`.
In your worksheet, use `hypothesis` for your guess:

```yaml
questions:
  - question: How much does the treatment help?
    hypothesis: By about 1 point.
  - question: Does the effect depend on which outliers are removed, or on
      adjusting for age?
    name: outliers
    hypothesis: No, but it shrinks without the adjustment.
```

### Having an agent draft them

An agent can draft the questions for you.
People remember about as much from answering someone else's questions as
from writing their own, which takes longer
([Weinstein et al., 2010](https://doi.org/10.1037/a0020992)).
What matters is that you answer them.

With the [Calkit agent plugin](../ai-tools.md), run
`/calkit:understand-paper`.
It adds the paper's main claims as questions,
with the authors' answers and where the paper supports each one.
To make your guess before seeing an answer, hide it:

```sh
calkit show question 1 --hide-answer
calkit update question 1 --hypothesis "By about 1 point."
calkit show question 1
```

Treat the draft as a starting point, and check it against the paper:

- **Are any claims missing, or not really the paper's?**
  Models do both
  ([Javaji et al., 2025](https://doi.org/10.48550/arXiv.2506.08235)).
- **Does the cited section support the answer?**
- **Is the answer broader than what the authors wrote?**
  Summaries from language models are more likely than people's to
  overgeneralize
  ([Peters and Chin-Yee, 2025](https://doi.org/10.1098/rsos.241776)).

## 3. Make it a Calkit project

If the paper isn't in a Calkit project yet, turn its code and data into one.
Then every result can be rerun, traced, and changed.

If the authors published a repo, fork and clone it,
so your changes are kept apart from their work:

```sh
git clone https://github.com/you/smith2026
cd smith2026
calkit init
```

Then either:

- **Have an agent convert it** with `/calkit:create-pipeline`.
- **Do it yourself**, following
  [converting an existing project](existing-project.md).
  This takes longer, but you'll learn how the analysis fits together.

If there's no code, you can write the main analysis yourself from the
methods section.
That's a good test of how well it's described,
but say it's a reimplementation,
since a difference could come from your code.

Record where the data came from, so results trace back to it:

```yaml
datasets:
  - path: data/trial.csv
    imported_from:
      doi: 10.5281/zenodo.1234567
```

<!-- prettier-ignore -->
!!! warning
    Check the licenses before making your copy public.
    Many journal PDFs can't be redistributed.

## 4. Reproduce the main results

Type the main numbers from the paper into a file,
along with where each one is:

```csv
name,value,where
effect,1.10,Table 2
```

```yaml
datasets:
  - path: data/reported.csv
    title: Values the paper reports
    imported_from:
      doi: 10.1000/smith2026
```

Decide how close is close enough.
Then add a stage that writes your values next to the reported ones,
e.g., to `results/reproduction.json`, and run everything:

```sh
calkit run
```

If a number doesn't match, that's worth a question of its own.

A matching number means the code does what it did for the authors,
not that it's right.
The next two steps are about that.

## 5. Follow results back to the data

Start from a figure or number you care about,
rather than reading the code from top to bottom:

```sh
calkit describe file figures/effect.png
```

This says which stage makes it, whether it's up to date,
and whether anything behind it has no known origin.
Open that stage's script,
then do the same for each of its inputs until you reach the raw data.

At each stage, ask two things:

1. **What does it do?**
   Does the code match what the paper says?
2. **Does its output make sense?**
   Look at the data itself, not only the code,
   e.g., how many rows were dropped, and whether the values are plausible.

## 6. Test the decisions

Most analyses involve choices that could reasonably have gone another way.
A multiverse analysis runs all the reasonable combinations
to see how much the conclusion depends on them
([Steegen et al., 2016](https://doi.org/10.1177/1745691616658637)).

[Iterating over parameters](../pipeline/index.md#iteration) does this
in a Calkit pipeline.
Add an argument to the script for each decision,
then list the options, including the one the authors chose:

```yaml
parameters:
  outlier-rules: [none, 3-sigma, iqr]

pipeline:
  stages:
    fit:
      kind: python-script
      script_path: scripts/fit.py
      environment: main
      args:
        - "--outliers={outliers}"
        - "--adjust-for-age={adjust}"
        - "--output=results/fits/{outliers}-{adjust}.json"
      iterate_over:
        - arg_name: outliers
          values:
            - parameter: outlier-rules
        - arg_name: adjust
          values: ["yes", "no"]
      inputs:
        - data/trial.csv
      outputs:
        - path: results/fits/{outliers}-{adjust}.json
          storage: git
    summarize:
      kind: python-script
      script_path: scripts/summarize.py
      environment: main
      inputs:
        - data/reported.csv
        - from_stage_outputs: fit
      outputs:
        - path: results/sensitivity.json
          storage: git
        - path: results/reproduction.json
          storage: git
```

This runs six fits.
`summarize` combines them, e.g., counting how many have a positive effect.
Then the question can pick its answer from the results:

```yaml
questions:
  - question: Does the effect depend on which outliers are removed, or on
      adjusting for age?
    name: outliers
    hypothesis: No, but it shrinks without the adjustment.
    approach: Refit with every combination of three outlier rules, with and
      without adjusting for age.
    answer:
      if n_positive == n_fits: "No: it's positive in all {n_fits} fits, from
        {lowest:.2f} to {highest:.2f}."
      else: "Yes: it's only positive in {n_positive} of {n_fits} fits."
    evidence:
      - kind: result
        path: results/sensitivity.json
        values:
          n_fits: n_fits
          n_positive: n_positive
          lowest: lowest
          highest: highest
```

Some tips:

- **Write the options and the answer's branches before running it,**
  so the results don't influence what counts as robust.
- **Only include options you could defend.**
  Adding bad ones makes a sound result look fragile
  ([Simonsohn et al., 2020](https://doi.org/10.1038/s41562-020-0912-z),
  describe how to choose them).
- **Guess before you look.**
  Predicting what happens when something changes is a good test of whether
  you understand it.
- **Robust doesn't mean right.**
  Every combination can share the same flaw, e.g., biased data.

## 7. Answer and sign off

Now go back to your worksheet.
Answer each question in your own words,
citing the evidence the pipeline made and where the paper discusses it:

```yaml
questions:
  - question: How much does the treatment help?
    hypothesis: By about 1 point.
    approach: Compare the two groups' means, adjusted for age, without
      outliers beyond 3 sigma.
    answer: By {effect:.2f} points; the paper reports {reported:.2f}.
    evidence:
      - kind: publication
        path: paper/smith2026.pdf
        section: "3.1"
      - kind: result
        path: results/reproduction.json
        values:
          effect: effect.reproduced
          reported: effect.reported
```

If you can't explain an answer without looking at the paper,
go back to the step that covers it.
People tend to think they understand something better than they do
until they try to explain it
([Rozenblit and Keil, 2002](https://doi.org/10.1207/s15516709cog2605_1)).

Then sign off on what you checked, whether you or an agent wrote the
answer:

```sh
calkit update question 1 --verify "fit.py matches the methods section."
calkit update question 1 --validate "Groups were randomized."
```

[Verifying](../questions.md#verifying-and-validating-answers) says the code
does what the approach says.
Validating says the answer is justified.
If you disagree with the authors, say so in the answer,
and leave what you couldn't settle unanswered,
with `notes` on what would settle it.

If something changes later, e.g., the authors fix a bug,
`calkit check questions` says which answers and sign-offs to look at again.
