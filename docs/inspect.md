# Compare two Inspect logs: is run B really worse than run A?

You ran the same [Inspect](https://inspect.aisi.org.uk) eval twice, for example before and after a
prompt change. The score went from 0.90 to 0.86. Is run B really worse, or is it noise?

`agentgate inspect-compare` answers that from the two log files. It pairs the runs sample by
sample, puts a 95% confidence interval on the difference and gives a verdict. It only reads the
logs: no agent or model is run, so it needs no API key and costs nothing.

AgentGate is a separate open-source tool, not part of Inspect. It mainly gates pull requests that
change an LLM agent, but this command works on its own.

> **Not released yet.** The command works from the next `agentgate-ci` release (after 0.3.1).
> Until then, install from a clone of this repository: `pip install -e ".[inspect]"`.

## Install and run

You need Python 3.12.

```bash
pip install "agentgate-ci[inspect]"
agentgate inspect-compare logs/baseline.eval logs/candidate.eval
```

The older or trusted run goes first. Both `.eval` and `.json` logs work.

| Option | Default | What |
|---|---|---|
| `--max-drop` | 0.05 | The drop in the mean score you accept, on the 0 to 1 scale |
| `--max-missing-rate` | 0.05 | Above this share of errored or unscored samples, on either side, there is no verdict |
| `--min-samples` | 10 | The fewest paired samples for a verdict |
| `--scorer`, `--key` | | Which score to compare, when the log has more than one |
| `--allow-partial` | off | Compare only the shared samples when the sample sets differ |
| `--format` | `md` | `md` or `json` |

## Try it without a model

The example writes two real Inspect logs with Inspect's `mockllm`: 40 additions, no API key, no
network. The baseline gets 36 right and the candidate 26. From a clone of this repository:

```bash
python examples/inspect/make_logs.py inspect-example
agentgate inspect-compare inspect-example/baseline.eval inspect-example/candidate.eval
```

The output (times and eval ids differ in every run):

```
❌ AgentGate: BLOCKED   Inspect logs, candidate vs baseline

The score fell by 0.250, more than the allowed 0.05, and the 95% CI `[−0.400, −0.100]` excludes 0

- Task: `additions` · dataset `additions` · scorer `match`
- Baseline: `mockllm/baseline` · created `2026-12-30T17:27:07+00:00` · commit unknown · eval `RLmHsSmcRfmUd7BBKTkJrA` · `inspect-example/baseline.eval`
- Candidate: `mockllm/candidate` · created `2026-12-30T17:27:09+00:00` · commit unknown · eval `NnZR86oiiSVonUHWwNVc6E` · `inspect-example/candidate.eval`

| Result               | Baseline | Candidate | Δ     | 95% CI         | n  |
|----------------------|----------|-----------|-------|----------------|----|
| scored on both sides | 0.90     | 0.65      | −0.25 | [−0.40, −0.10] | 40 |

| Samples   | Total | Matched | Unmatched | Errored | Unscored | Partial |
|-----------|-------|---------|-----------|---------|----------|---------|
| baseline  | 40    | 40      | 0         | 0       | 0        | 0       |
| candidate | 40    | 40      | 0         | 0       | 0        | 0       |

- Got worse: 11 samples: `add-03`, `add-08`, `add-09`, `add-13`, `add-18`, `add-24`, `add-25`, `add-27`, `add-30`, `add-36`, +1 more
- Got better: 1 sample: `add-14`
- Smallest drop this comparison would catch 80% of the time (normal approximation): 0.21

Method: paired bootstrap over samples (epochs averaged first), 95% CI, 10000 resamples, seed 20261127 · blocks when Δ < −0.05 and the CI is below 0
```

## A run with a real model

Does it hold up on logs from a real model? We changed one thing, the prompt, and asked
`llama3.1:8b` the same 200 maths questions twice. The baseline prompt asks it to solve the problem
step by step. The candidate asks for only the final answer, which is much faster.

| Result               | Step by step | Answer only | Δ      | 95% CI           | n   |
|----------------------|--------------|-------------|--------|------------------|-----|
| scored on both sides | 0.845        | 0.195       | −0.650 | [−0.715, −0.580] | 200 |

**Blocked.** 132 questions got worse and 2 got better; 37 were right in both runs and 29 wrong in
both. The answer-only run took 7 minutes instead of 118, but it lost most of the right answers. No
sample errored in either run.

- **Data:** 200 of the 1,319 questions in the [GSM8K](https://github.com/openai/grade-school-math)
  test split, picked with `random.Random(20261230).sample(range(1319), 200)`.
- **Model:** `llama3.1:8b` (4-bit, `Q4_K_M`) through Ollama on a laptop. Temperature 0, seed 1, at
  most 1,024 tokens, one run per prompt.
- **Prompts:** "Solve this maths problem step by step. End with one line 'ANSWER: \<number\>',
  digits only." and "Give only the final answer to this maths problem, with no steps or
  explanation. Reply with one line 'ANSWER: \<number\>', digits only." The question follows.
- **Scorer:** Inspect's `match(numeric=True)`. Four step-by-step answers hit the token limit and
  count as wrong.
- The questions, the prompts and the allowed drop (the default, 0.05) were fixed before the runs.

This is an easy case: nobody needs statistics to see a drop of 0.65. It shows that the command works
on logs from a real model, not that it catches small drops; for those, see the simulation under
[Limits](#limits). It is one model, one dataset and one run per prompt, so it doesn't say how much
step-by-step prompts help in general.

## Read the report

- **Verdict.** *Blocked*: the score fell by more than `--max-drop` and the whole interval is below
  0. *Passed with warnings*: it fell by more than that, but the interval includes 0, so it may be
  noise. With a few dozen samples this happens often when nothing has changed. *Passed*: the score didn't fall by more than that, which doesn't prove the runs are
  equal. *No verdict*: the data can't support an answer. The line under the verdict says why.
- **Δ and its interval.** Candidate minus baseline, so a minus sign means worse. `n` is the number
  of paired samples. With several epochs, each sample's epochs are averaged first, so 40 samples
  with 5 epochs count as 40, not 200.
- **Sample counts.** For each log: samples in both logs (matched), in this log only (unmatched),
  errored, without a usable score (unscored), and with only some epochs scored (partial).
- **Got worse / Got better.** The sample ids to open first in `inspect view`.
- **Smallest drop.** The drop a comparison like this would catch 80% of the time. If it is larger
  than the drop you care about, a pass says little: use more samples.

### Why not compare the two intervals from Inspect?

Inspect can report a confidence interval for each run (`ci()`, or `ci_wilson()`, which it
recommends for binary scores). Its docs suggest `ci()` for seeing whether two models' intervals
overlap. That is a useful first look, but each interval describes one run on its own. Both runs
answered the same questions, and some questions are hard for both. Comparing question by question
removes that shared part, so it can show a difference that overlapping intervals hide.

## What stops a comparison

A difference only means something when both logs measure the same thing. The command stops, lists
every reason and exits with 2 when:

- both files are the same run;
- the task or its version differs;
- the scorer, its options or its grader model differs. Inspect's model-graded scorers use the model
  under test when no grader is set, so two models then have two graders. Set one for both runs
  with `--model-role grader=...`;
- a log is unfinished, failed or has invalidated samples;
- a sample has the same id but a different input, choices or target;
- one log has samples the other doesn't. `--allow-partial` compares the shared ones and reports how
  many were left out.

Other differences don't stop it, but the report notes them: dataset name, task arguments, number of
epochs, Inspect version.

## Missing scores

A sample has no score when it errored, or when it ended without a usable one (unscored). That is
often not random: hard samples time out more. If they are just dropped, a run that crashes on its
hard samples looks better than it is. So:

- errored and unscored samples are counted separately for each log;
- if any score is missing, a second row shows the same comparison with missing scores counted as 0;
- there is no verdict if too many are missing on either side (`--max-missing-rate`), or if counting
  them as 0 would change the verdict.

The example has this trap too. With `--errors`, the candidate crashes on the 14 questions it got
wrong before. Inspect then reports an accuracy of 1.00 for it, over the 26 samples that finished,
against 0.90 for the baseline:

```bash
python examples/inspect/make_logs.py inspect-example --errors
agentgate inspect-compare inspect-example/baseline.eval inspect-example/candidate-errors.eval
```

There is no verdict here, because 14 of 40 samples errored.

## Exit codes and CI

| Code | Meaning |
|---|---|
| 0 | Passed, with or without warnings |
| 1 | Blocked |
| 2 | No verdict, logs that can't be compared, a wrong option, or an internal error |

A GitHub Actions step, after the step that runs your eval into `logs/candidate/`, with a baseline
log kept at `logs/baseline.eval`:

```yaml
- name: Compare with the baseline
  run: |
    pip install "agentgate-ci[inspect]"
    agentgate inspect-compare logs/baseline.eval logs/candidate/*.eval >> "$GITHUB_STEP_SUMMARY"
```

`logs/candidate/` must hold exactly one log. Codes 1 and 2 both fail the step. The report goes to
the job summary, and error messages go to the step's log.

## Limits

- **Scores from 0 to 1, higher is better.** Other ranges are refused. AgentGate can't tell when a
  0 to 1 score is better low, so don't use it on one.
- **Hidden graders.** A custom scorer that picks its own grader model may not record it in the log.
  AgentGate can't see a changed grader there.
- **One scorer at a time.** Run the command again for another one.
- **Small samples.** The interval is a percentile bootstrap, which is less reliable with few
  samples. If no sample changed, it is [0, 0]: that is little information, not proof that the runs
  are equal. The minimum of 10 is a floor, not a recommendation.
- **A pass on a small set proves little.** In a simulation (one epoch, right-or-wrong scores, 80%
  baseline accuracy, 2,000 trials per size), a real drop of 0.10 was blocked 19% of the time with 50
  samples, 61% with 200 and 96% with 500. With 50 samples it passed with no warning 29% of the time.
- **You choose the threshold.** 0.05 is a default, not a fact about your task. Set `--max-drop`
  before you look at the result.
- **Many comparisons, more false alarms.** Compare 20 candidates or 20 scorers and some may look
  worse by chance. AgentGate doesn't correct for this.
- **It explains nothing.** It says whether the score fell, not why. Read the samples that got worse.
