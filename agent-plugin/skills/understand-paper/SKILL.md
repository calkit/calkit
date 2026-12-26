---
name: understand-paper
description: Help someone thoroughly understand a paper and the code and data
  behind it, by making it a Calkit project, drafting a worksheet of its main
  claims as questions with cited answers, reproducing results, and testing how
  much they depend on the decisions behind them, while the reader answers and
  signs off. Use when the user invokes `/calkit:understand-paper`, or asks for
  help understanding a paper, its repo, or an analysis an agent wrote, or to
  extract a paper's questions and answers. Not for a manuscript the user is
  peer reviewing, which is `review-paper`.
---

<!-- TODO: needs human review -->

# Understand a paper

The goal is for the user to understand the paper, not for you to. They should
end up able to say what it claims, whether they believe it, and where it
applies. The worksheet is the `questions` list in `calkit.yaml`. The user's
guide to the same steps is
<https://docs.calkit.org/tutorials/understanding-a-paper/>.

If the user is reviewing the manuscript for a journal, stop and use
`review-paper`, since it's confidential.

## Who does what

Done by Calkit, never by hand: running the analysis (`calkit run`), tracing a
file back (`calkit describe file`), and checking that evidence exists and is
current (`calkit check questions`).

Done by you: converting the code into a pipeline, drafting questions and the
authors' answers, adding stages, and explaining what the user asks about.

Done by the user: guessing, judging whether an answer holds, and signing off.
Never run `calkit update question --verify` or `--validate` on your own, and
never write the user's guess for them.

## Procedure

1. **Ask what they want from it**, unless they've said: whether to trust it,
   use it, or build on it, and how deep to go. Do only the steps that need.
   Trusting it needs steps 5 and 6.

2. **Get it into a Calkit project.** If it isn't one, work in a fork or a new
   folder, never the authors' repo, and use `create-pipeline`. Record where
   the paper and data came from with `imported_from`. Don't commit a
   journal's PDF to a public repo without checking its license. With no code,
   ask before writing a reimplementation, and call it one everywhere.

3. **Draft the worksheet**, unless the user would rather write their own, or
   the project already has questions. Read the full paper, not the abstract.
   Add three to eight questions covering its main claims, each with:

   - `question`: what the claim answers, without giving the answer away.
   - `approach`: one sentence on how the authors answered it.
   - `answer`: what the authors claim, no broader than they put it. Keep
     their population, conditions, uncertainty, and hedging. Say
     "The authors report ..." until it's been reproduced.
   - `evidence`: the paper, as `kind: publication` with the `section` that
     supports it. Reread that section to check that it does. If the project's
     pipeline already makes the numbers, cite those files too, and read the
     values into the answer with `{name}` placeholders. They're still what
     the authors report until step 5.

   If the paper disagrees with itself, e.g., the abstract with a table, or
   with its code, say so in `notes`.

   Leave `hypothesis` empty for the user's guess. If the authors stated one,
   put it in `notes`.

   Then add the questions the paper leaves open, e.g., a decision it doesn't
   justify, as a few more with no answer. Put the section that raises each
   one in its `notes`, with what would settle it.

   Tell the user what you left out and what you weren't sure about, so they
   can check for claims you missed or that don't belong. Name the topics, not
   the answers, since they haven't guessed yet.

4. **Let them guess first.** Tell them how many questions there are and offer
   to go through them one at a time with
   `calkit show question <n> --hide-answer`. Don't say what the answers are
   until they've guessed, or said they'd rather not. Save a guess as
   `hypothesis` in their words, then show the answer, and talk through any
   difference.

5. **Reproduce the main results.** Put the paper's numbers, with where each
   one is, in a file declared as a dataset with `imported_from`. Add a stage
   that writes the reproduced values beside them. Ask the user how close is
   close enough before running it. Then cite the output as evidence, and
   replace "The authors report" with the values, as `{name}` placeholders.
   Report what doesn't match as carefully as what does.

6. **Test the decisions.** List the choices that could have gone another way,
   from the code as well as the paper, since some are only in the code. Ask
   which are reasonable to vary. Add an argument for each, `iterate_over` the
   options, including the authors', and summarize them in one results file.
   Write the question with a conditional answer, and get the user's guess,
   before running it. Never drop a combination because of its result.

7. **Hand over.** Run `calkit check questions`. Tell the user which answers
   have evidence from the pipeline, which rest only on what the paper says,
   and what's still open. Don't give away answers
   they haven't guessed at yet. Point out what's worth reading themselves before
   signing off, e.g., the script and lines behind the main result.

When the user asks about something in the paper, answer that, with the
section or the file and line. If you're inferring, say so.

## Related

- `create-pipeline` and `add-pipeline-stage` for making and extending the
  pipeline.
- `check-questions` for judging whether the answers still follow later on.
- `review-paper` for peer review.
