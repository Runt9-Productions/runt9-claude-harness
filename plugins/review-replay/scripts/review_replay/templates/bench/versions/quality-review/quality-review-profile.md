# Quality review profile

<!--
Fill in every part marked FILL IN, and delete its marker. The version refuses to run while one is left. Comments like
this one, whose opening and closing marks stand on lines of their own, are for you: the reviewer never sees them.

Leave out every rule that was first written because of one of the pull requests under test, here and in the documents
you name. It gives that pull request's answer away, and the score then says nothing about a change the reviewer has not
been told about.
-->

Facts about this repository that `/quality-review` needs. The method lives in the skill and the agent; nothing here
repeats it.

## What this is

<FILL IN: two or three sentences. What the product is and its language, how the code is organised, and what costs its
owner most, such as code that is hard to extend or a screen that breaks unnoticed.>

## Output

Root: `.claude/output/quality-review`, or the same path under the home directory where git does not ignore that one.

## Rule documents

<!--
One row per document that says how code here should be written. "Covers" tells the reviewer when to read it ("files
under `server/` only", "every comment"), and the Document cell can limit it to some sections. Leave out documents about
anything but code: the reviewer splits each one into single rules and tries every rule.

A path inside the repository is read from the replay, which holds the reviewed commit with the bench's [setup] paths
laid over it. So name a document written since in [setup], or the reviewer gets the old one or none.

A path outside the repository, such as `~/.claude/skills/<name>/SKILL.md`, goes in backticks as the first thing in its
Document cell, starting with `~/` or `/`. The reviewer has nobody to let it read outside the repository, so before the
review the version copies the file to `.claude/quality-review-rules/<short name>.md` in the replay, which git ignores,
and points this row at the copy. A file that is missing fails the version before the review starts. The short name may
hold only letters, digits, `.`, `_` and `-`.

Keep the `ruling` row only if you keep the section it names.
-->

Where two disagree, the one higher in this table wins.

| Short name | Document | Covers |
|---|---|---|
| `ruling` | "Owner's rulings" below | everything |
| <FILL IN: a short name> | <FILL IN: its path, and the sections to read if not all> | <FILL IN: which files> |

## Owner's rulings

<!--
What the people who own this code keep asking for in review and no document says. Write each as a rule with its reason,
general enough to settle a case nobody has seen yet. With none, delete this section and its row above. Rulings are the
likeliest place for a rule that came from a pull request under test.
-->

Only rules missing from, or stricter than, the documents above. Where one of those disagrees with a line here, this
line wins.

- <FILL IN: one ruling a line>

## Severity calibration

<FILL IN: what else the owner would hold up a merge for here, or would wave through, added to the lines below. Then
delete this marker.>

- **High**: breaks the direction of dependencies; puts state in the wrong owner or lifetime; a second implementation of
  something the repository already has; a type, layer or mechanism that should not exist; a shape that later code will
  copy; a caller obligation that fails silently when forgotten.
- **Normal**: a written rule broken where it makes the code harder to change or read; a misleading name; a function or
  class doing two jobs; logic in a poor but harmless place.
- **Minor**: a written rule broken, or a reader slowed down, on a line or two, with an obvious local fix.

## Inventory

<FILL IN: the patterns below are for Kotlin. Keep them or write your language's, then delete this marker.>

How the inventory script recognises declarations. It reads line by line, and each line is tried against `type`, then
`function`, then `property`. A unit runs from its declaration's line to the next one's.

<!--
One `key: value` a line, with one space after the colon and no quotes around the value. Patterns are Python regular
expressions.

- `extensions`: the endings of the source files, without dots, separated by spaces. Files with any other ending are
  listed and shown to the reviewer, but hold no units.
- `tests`: searched anywhere in a file's path from the repository's root. Files that match are tests, whose uses of a
  name are counted apart from production's.
- `type`, `function`, `property`: matched from the start of a line, indentation included, so begin with `\s*` where a
  declaration may be indented. Each needs a group `(?P<name>...)` around the declared name. Leave out one of these
  three where your language has no use for it. `type` is for classes, interfaces and the like, and is compared only with
  other types.

Allow for whatever may stand before the keyword (annotations, `public`, `export`, `async`), and follow the keyword with
`\s+`, so that a longer word starting with it, such as `variable` or `classify`, is not taken for it. Keep local
variables out: each would be a unit and would end the one around it. Below, `property` allows one level of indentation,
or any for a `const`, and at one level it needs an annotation, a modifier or a declared type, since a local variable in
a top-level function stands at that level too and seldom has any of them. A field with none of them is missed, and its
lines join the unit above. Fields declared on a class's own line belong to that class.

The version refuses a pull request where these match nothing in the changed files. It cannot tell when they miss only
some, so after the first run compare `inventory.txt` with the diff. It is in the replay, under
`.claude/output/quality-review/`.
-->

```text
extensions: kt kts
tests: (?:^|/)src/\w*[tT]est\w*/|Tests?\.kt$
type: \s*(?:@[\w.:]+(?:\([^)]*\))?\s+)*(?:[a-z]+\s+)*?(?:class|interface|object|typealias)\s+(?P<name>\w+)
function: \s*(?:@[\w.:]+(?:\([^)]*\))?\s+)*(?:[a-z]+\s+)*?fun\s+(?:<[^>]+>\s*)?(?:[\w.<>?*, ]+\.)?(?P<name>\w+|`[^`]+`)\s*\(
property: (?!(?: {4}|\t)(?:val|var)\s+\w+\b\s*(?:=|by\b|$))(?: {4}|\t|\s+(?=(?:[a-z]+\s+)*const\s))?(?:@[\w.:]+(?:\([^)]*\))?\s+)*(?:[a-z]+\s+)*?(?:val|var)\s+(?:<[^>]+>\s*)?(?:[\w.<>?*, ]+\.)?(?P<name>\w+)
```

## Sweeps

<FILL IN: the patterns below are for Kotlin. Keep them or write your language's, and add one for each rule above whose
breach has a telltale look. Then delete this marker.>

Patterns that pull up the added lines where a rule is most likely to be broken. A match is a place to look, never a
finding by itself, and a rule with no sweep here still needs a search of its own.

<!--
One `name: pattern` a line. The name says what the lines have in common, and holds no colon. Each pattern is a Python
regular expression searched in lines of the form `path:line:text`, so `^[^:]+:\d+:` stands for the start of the text,
and `^[^:]*\.kt:` limits a sweep to some files. Only the first 40 lines of each are shown, so keep a pattern narrow.
-->

```text
conditions with three or more terms: (&&|\|\|).*(&&|\|\|)
calls nested in calls: \w\([^()]*\w\([^()]*\w\(|\w\(\w+\([^()]+\)[^()]*\)
defaults that hide absence: \?:|OrNull\b|OrDefault\b|getOrElse|orEmpty\(
nullable types and casts: \w\?(\s*[=,){]|$)|!!|\bas\??\s+[A-Z]|lateinit
number division: [\w)\]]\s+[/%]\s+[\w(]
bare booleans and nulls as arguments: [(,]\s*(true|false|null)\s*[,)]
bare numbers: [(=<>*+,/-]\s*-?(?!0\b|1\b|0f\b|1f\b)\d[\d_.]*[fL]?\b
strings used as values: (==|!=|->|\[|\()\s*"[\w.-]+"|"[\w.-]+"\s*(->|to\b)
branches per type: \bwhen\s*\(|\bwhen\s*\{|\bis\s+[A-Z]\w*\s*(->|&&|\)|,)
hand kept lists: \b(listOf|setOf|mapOf|arrayOf|mutableListOf|mutableMapOf)\(\s*\S*$|\b(listOf|setOf|mapOf)\([^)]*,[^)]*,
single letter names: \b(val|var|fun)\s+[a-z]\b|\{\s*\(?[a-z]\b(\s*,\s*\w+)*\)?\s*->|[(,]\s*[a-z]:
vague names: \b(class|object|interface|fun|val|var)\s+\w*(Helper|Util|Utils|Manager|Data|Info|Wrapper|Handler|Processor|[Ff]iltered|[Rr]esult|[Tt]emp|[Tt]mp)\b
comments: ^[^:]+:\d+:\s*(//|/\*|\*)|\s//\s
comments that splice with a dash: (//|\*).*(\s[-\u2013\u2014]\s|\u2014|\s--\s)
comments that tell history: (//|\*).*\b(used to|previously|formerly|originally|no longer|instead of|now|was|were|because)\b
todos and commented out code: \b(TODO|FIXME|HACK|XXX)\b|//\s*(val|var|fun|if|return|for|\w+\()
hand built collections and loops: \b(mutableListOf|mutableMapOf|mutableSetOf|ArrayList|HashMap)\b|\bfor\s*\(
state held in an object: \bvar\s|\b(private\s+)?val\s+\w+\s*(:[^=]+)?=\s*(mutable|Mutable|HashMap|ArrayList|ConcurrentHashMap)
timing and thread obligations: runBlocking|\blaunch\b|\basync\b|\bdelay\(|\bsleep\(|withContext|\.join\(|\.await\(|synchronized
logging: \b(log|logger)\b.*\(|println\(
expression bodies: \bfun\b.*\)\s*(:\s*[\w<>?, ]+)?\s*=
suppressed warnings: @Suppress|@file:Suppress
```
