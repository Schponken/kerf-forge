# Learning Mode private exam

The owner provides a separate private `kerf-exam` checkout outside the Kerf repository. Keep the checkout accessible to the grader operator and outside any practice worker's workspace or credentials. The command only uses the local directory the operator passes in.

- `kerf learn exam` prints setup instructions.
- `kerf learn exam --private-set /path/to/kerf-exam` reads the current rubric and reports whether an attempt is due and the comparable score history.
- `kerf learn exam --private-set /path/to/kerf-exam --submission submission.json` grades results already produced by the operator. The submission path is relative to the private checkout.

## Private files

The private checkout's `exam.json` defines a revision, an interval in days and the grader's independent expected Boolean outcomes. This example uses synthetic case names.

```json
{
  "revision": "sample-1",
  "interval_days": 7,
  "expected": {"case-a": true, "case-b": false}
}
```

A submission includes the actual result of each case, an attempt ID, the current revision and an ISO 8601 completion timestamp with a time zone.

```json
{
  "attempt_id": "example-attempt",
  "revision": "sample-1",
  "completed_at": "2026-12-11T20:00:00Z",
  "results": {"case-a": true, "case-b": true}
}
```

The example earns one match out of two. Each observed result is compared with its expected outcome. A complete submission has exactly one Boolean result for every configured case. A different revision, missing results, or a completion time in the future prevents recording a score. Retrying the same attempt with the same evidence retains its existing score. A changed rubric needs a new revision, and the report compares results only against the current rubric.

The aggregate score history stays in `.kerf-exam-scores.sqlite3` in the private checkout. It records completion times, scores and internal identifiers for deduplication and comparison. Case text, expected values and per-case results stay in the source files. The grader reports totals and computes the next due time from the latest comparable completion time, including when results arrive late. Scheduling and exam execution require separate authorization.
