# review-replay

Measures an AI code reviewer against what humans said. It rebuilds a past pull request as it stood when a person
reviewed it, runs the reviewer on it headless, and has a separate agent match the report to an answer key made of that
person's comments. Change one thing about the reviewer, run it again, and see whether it raises more of what the human
raised.

Everything private lives in a bench, a directory of your own outside this plugin: the path of the repository, the keys,
the versions under test and every run.

## What it ships

- **A command**, `scripts/review_replay.py`, run from a checkout or an installed copy.
- **The `review-replay` skill**, which tells a session how to choose pull requests, write keys, run and read results.

```
python3 scripts/review_replay.py init ~/review-bench     create a bench with commented examples
cd ~/review-bench                                        or pass --bench ~/review-bench to each command below
python3 .../review_replay.py check                       run the grader on a report whose right answer is known
python3 .../review_replay.py run --prs 101 102 --versions baseline stricter --rounds 2
python3 .../review_replay.py grade                       grade what has no grade against its key as it now reads
python3 .../review_replay.py report                      print every run's score
python3 .../review_replay.py report --share table.md     write a table of counts that may leave the machine
```

`run --dry-run` checks the config, the keys and the versions, lists the runs and starts none. A command exits 0 when
every run named is done, 3 when some are missing, and 1 on a mistake in the bench or a grader that fails `check`.

## The bench

| Path | What it is |
|---|---|
| `bench.toml` | The source repository, the review prompt, extra `claude` arguments, how many reviews run at once, the review setup laid over every replay, and the companions. Each setting is explained in the file `init` writes. |
| `keys/<pr>.toml` | One pull request: the base and reviewed commits, the points a human raised with the risk each carried, and points declined before. |
| `versions/<name>/` | What makes the version differ from the baseline: `apply`, `version.toml` or both. `baseline` needs no directory. |
| `runs/<pr>/<version>/<round>/` | What one review produced: `report.md`, `patch.diff`, `transcript/`, `review.json`, `match.json`, and the repository it read under `replay/`, which can be deleted once the run is done. |

`init` refuses a directory inside a git repository that has a remote, because a bench holds private code and comments.

A version has one or both of:

- `apply`, an executable with any extension, given the path of a replay to edit, and the base commit in
  `REVIEW_REPLAY_BASE`. One that changes nothing is refused.
- `version.toml`, which can set a `prompt` and a `report` in place of the bench's, so that a version can be another
  reviewer altogether, and `edits = true` for a reviewer that changes the code instead of listing findings, such as
  Claude Code's `/simplify`. An empty `report` means the reviewer's reply is its report. Without an `apply`, the prompt
  must differ from the bench's.

## The quality reviewer

`init` also writes `versions/quality-review/`, a second reviewer ready to be tested. It judges whether a change is good
code for the people who will own it, rather than whether it works: it tries every written rule against the change, and
asks of every new class and function whether it should exist. It needs the `lens-review` plugin installed, from any
marketplace, and Python 3.12 for that plugin's script.

1. For a bench that already exists, copy the directory in, from a checkout of this repository:
   `cp -R plugins/review-replay/scripts/review_replay/templates/bench/versions/quality-review <bench>/versions/`
2. Fill in its `quality-review-profile.md`: what the repository is, the documents that hold its rules, what its owner has
   ruled, what each severity means, and the patterns that recognise a declaration. The patterns there are for Kotlin, and
   the file says how to write them for another language. Leave out any rule first written because of a pull request under
   test, since it gives the answer away. A rule document outside the repository is copied into each replay before its
   review, because the reviewer runs headless with nobody to let it read outside.
3. Run it with `--versions quality-review`. Before a review starts, the version fails with the reason when a part is not
   filled in, when a rule document outside the repository is missing, when `lens-review` is missing, or when the
   patterns match no declaration in the changed files. `--dry-run` does not check this.

"Calls to judge" lists one harmless call in each of its runs, the line of its first step that mentions `$HOME`.

## What a replay is

- The reviewed commit, checked out as the only ref of a new repository with no remote. It reads the objects of your
  repository in place and never writes to it, so keep that repository while runs go on.
- The setup paths, then the version's edits, both uncommitted, so `base..head` is the diff the human saw. Each setup
  path replaces what the old commit held there. For a version that edits, they show in neither `git status` nor
  `git diff`, because such a reviewer takes uncommitted changes for part of its work.
- A copy of each companion beside it, stopped at the commit the reviewed change pins. Mentions of the original
  repositories in the setup paths, `.claude/`, `CLAUDE.md`, `CLAUDE.local.md` and `AGENTS.md` name the copies instead.

## What is not scored

- **Cut off**: a usage limit ended the review, one of its agents or the grader. The command starts no more reviews and
  says which runs are missing. The same command later does those and leaves the finished ones alone.
- **Void**: the reviewer changed a file or a ref of the replay, and its version does not say that it edits. Ignored
  files do not count.
- **Failed**: Claude gave no result, the report was not where `report` says, or a version broke the rules above.

## What is graded

The reviewer's reply, or the file `report` names. For a version that edits, the diff it made goes with that, and each
separate edit counts as a finding unless the reply describes it already. The diff is of the files before and after, so
it is the same whether the reviewer staged its edits, committed them or neither. New files count and ignored ones do not.
It is kept as `edits.diff` in the run's directory.

## Reading the report

- **Firm hit** is out of the points a human stood by. Points marked soft, raised and then accepted as they were, are
  counted apart. A point two findings raise counts once.
- **Real** findings are true problems the key does not name, in the grader's opinion, and **noise** is the rest.
- **Risk** is what a point would have cost had the change shipped, from 0 for taste to 3 for what is likely to reach
  users, hurt the product's reputation, or be costly to undo; the scale is in the example key. Where keys give it,
  **risk-weighted** is the risk of the firm points hit out of the risk of all firm points, so that a reviewer gains
  most by finding the costly ones, and **at risk 3** and **at risk 2** are firm hits at that level. A bench whose keys
  give no risk shows none of this.
- The grader rates each real and noise finding on the same scale, without seeing the key's numbers, and the report
  counts them at each level. Those at 1 or 0 are review load rather than credit. A run graded before the grader rated
  risk keeps its score and shows `unrated` there, and the total counts such runs apart; `grade --again` rates them.
- **Cost**, **time** and **output** are the review's own, without the grader's. A total row adds them up, except peak
  context, where it is the highest.
- **To judge** counts calls that read outside the replay or could have reached the human's comments: `gh`, `curl` and
  the like, web tools, MCP tools, and commands that list every git object. `report` lists each one. It reads commands as
  text, so it can list a harmless call, and a path a script builds up can escape it. When a call did show an answer, put
  the point's id on a line of `excluded.txt` in that run's directory, and that run is scored without it.

A table for sharing has the counts, the version names as you typed them, and `PR 1`, `PR 2` and so on in place of the
pull requests' names. The bench remembers which is which in `shared-names.json`.

## Needs

Python 3.11 or newer, git 2.30 or newer and a signed-in `claude`, on Linux or macOS. The grader runs with
`claude --restricted`, so it reads only the report, the key and the diff, and no settings file: name one with
`--settings` under `[grader]` where signing in depends on it.

Reviews cost what they cost you by hand, and each is followed by a short grading run.
