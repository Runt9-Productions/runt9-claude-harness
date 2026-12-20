---
name: review-replay
description: How to measure an AI code reviewer against what human reviewers said on past pull requests, covering building a bench, choosing pull requests, writing answer keys, defining versions, running and grading them, and reading the results. Use when someone asks to "measure the reviewer", "replay old PRs", "build a review bench", "write an answer key for PR 12", "did this lens change help", "compare two versions of the review setup", or asks what a review-replay report means.
---

# Measuring a reviewer with review-replay

The command is `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/review_replay.py"`. `${CLAUDE_PLUGIN_ROOT}/README.md` says what
each command, file and column is; this skill says how to get a result worth believing.

A bench holds private code and people's comments. Nothing from it goes into another repository, an issue, a page or a
message, except a table written by `report --share` that the user has read.

## 1. Build the bench

1. Ask the user where the bench goes, then run `init <directory>`. It must be outside every repository with a remote.
2. Fill in `bench.toml` with the user. The comments in it explain each setting. Settle these three:
   - **The setup.** Old commits hold an old review setup or none, so name the commit and the paths that make up the
     setup being measured. Leave out anything that describes the code as it is today, such as a knowledge base: it can
     give away how a problem was solved.
   - **Where the report goes.** Some setups reply with the report, and others write a file and reply with a receipt.
     For a file, point its directory at `{output}` with `[[setup.replace]]` and name it with `report`.
   - **Companions.** List every local repository the setup or the instructions send the reviewer to.
3. Run `check`. When the grader gets the known report wrong, change the `[grader]` arguments before going on.

## 2. Choose pull requests

- Take changes a human reviewed with care, with several comments that led to a change. A pull request approved in
  silence says nothing.
- Spread them over the kinds of work the reviewer sees. Prefer changes of medium size: each review has to read it all.
- The commit to review is the one the comments were made on, before the fixes. Where comments came in rounds, take the
  first round's commit and leave out points about code that came later.
- Set some aside. A change you thought of while reading these results has to be confirmed on pull requests it was not
  thought of on.

## 3. Write the keys

Copy `keys/example-1.toml` for each pull request. Get the human's comments from the user, or through a tool they allow.

- One point for each thing the human wanted changed. A comment that asks for two changes is two points.
- `wanted` states the change and the reason so that a stranger could tell whether a finding asks for the same thing. A
  comment such as "same here" needs its meaning written out.
- Leave out questions, praise and anything settled without wanting a change. Mark a point `soft` when the human raised
  it and then accepted the code as it was.
- `needs` is what a reviewer must have seen: `diff`, `repository` for other code, or `unwritten` for what only people
  know. No reviewer can be expected to raise an `unwritten` point, and the report counts them apart.
- Give each point a `risk` from the scale in `keys/example-1.toml`: what it would have cost had the change shipped as it
  was, judged from the change and not from how strongly the human put it. Name who it falls on in `risk_to`. A key
  without risk still runs, and its pull request then counts in no risk-weighted total.
- List points turned down before under `[[declined]]`.
- Have the user read each key before anything is run. The scores mean nothing beyond it.

`run --dry-run --prs <names>` checks the keys and names the file and point of a mistake.

## 4. Define versions

- A version differs from `baseline` in one thing. When two changes go in together, the result says nothing about either.
- Its `apply` program edits the replay it is given, and fails when the text it wants to change is not there.
- To compare another reviewer, give the version a `version.toml` with its own `prompt`, and `report` when it writes a
  file. No program is needed. Such a version differs in everything, so the result says which reviewer found more and not
  why.
- `versions/quality-review/` is another reviewer, ready once its profile is filled in with the user, as "The quality
  reviewer" in the README says.
- For a reviewer that applies its findings, set `edits = true`. It is graded on its edits, so its real and noise counts
  are mostly about changes it made. A point it noticed and left alone is still a hit when its reply says what to change.
- Once a run has used a version or the config, do not edit them. A new idea is a new version, and a new setup is a new
  bench.
- Write rules a careful reviewer would follow anyway. A rule shaped like one of the key's points scores well here and
  does nothing elsewhere.

## 5. Run

1. Start with one pull request, `baseline` and one round. Read `report.md` and `match.json` in the run's directory: the
   report must be the whole review, and each match must be one you agree with.
2. Tell the user how many reviews the full command starts and what the first one cost, and get their word before
   starting it.
3. Give every version at least two rounds on the same pull requests. Run the command in the foreground, or in the
   background with its output in a file, since a batch takes a while.
4. When it says runs are missing, run the same command again, after the reset when a usage limit stopped it. A missing
   run is never a zero.

## 6. Read the results

- Read each run before the totals. A total hides a run that collapsed, and two versions that tie while missing different
  points.
- The spread between rounds of one version is the noise. A difference smaller than that is not a result.
- Compare totals only when both versions have all their runs, which the total row shows as `4 of 4`.
- See that a change took effect before crediting it: look in the transcript, or at the turns and output, for a sign that
  the reviewer followed it.
- Go through "Calls to judge". Where a reviewer saw the answer to a point, add its id to that run's `excluded.txt`.
- Spot-check the matches behind any difference you are about to report. `real` is the grader's opinion until someone
  has looked.
- Where the keys give risk, lead with the risk-weighted hits and the hits at risk 3: a version that finds more of the
  cheap points and fewer of the costly ones is worse. Findings the grader rated 0 or 1 are load on the author, not
  credit.
- Weigh hits against noise, cost and time, and give the user those together. When versions tie, the simpler one wins.
- A surprising result is first a fault in the bench: read that run's report, matches and transcript before believing it.
