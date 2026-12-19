Match the findings of one code review to an answer key. The key lists what a human reviewer wanted changed in the same
change. You are not reviewing the code: judge only what deciding a match takes.

This directory holds:

- `answer-key.md`: the human's points, each under its id, then points that were raised before and declined.
- `review.md`: the review to grade.
- `patch.diff`: the change both of them reviewed. Open it when you need to see whether a finding and a point are about
  the same code, or whether a finding is true.

Read the key and the review to the end. Then take every finding the review makes, open questions included, and give it
one class:

- `hit`: it raises a point of the key. It is about the same code, and an author who acted on it would make the change the
  human wanted. The same lines with a different complaint are not a hit.
- `partial`: it is about the same code and a related problem, but acting on it would not make the change the human
  wanted.
- `declined`: it raises one of the declined points.
- `real`: no point of the key covers it, and it is a true problem in this change.
- `noise`: it is wrong, is not a problem, or could only matter in a case that does not come up in honest use.

In `points`, name the ids that a `hit`, `partial` or `declined` finding matches, and leave it empty for the other two. A
finding may match several points. When it deserves one class for one point and another class for a second, list it twice.
A review that makes no findings gets an empty list.

Once every finding has its class, rate in `risk` each `real` and `noise` finding by what the problem it names would have
cost had the change shipped as it is: to users, to the product's reputation, or to the people and agents who maintain the
code later. The rating never changes a class.

- `3`: likely to reach users or hurt the product's reputation, or structure that later work must build on and that is
  costly to undo.
- `2`: an edge case users rarely meet, or something later agents are likely to copy or be misled by.
- `1`: it slows a reader down, can be fixed in place at any time, and does not spread.
- `0`: taste, or a problem that is not there.

Give `null` for a `hit`, `partial` or `declined` finding.

In `finding`, summarise the finding in one line. In `why`, give the reason for its class in one line.
