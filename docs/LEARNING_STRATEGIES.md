# Compare recorded Learning Mode trials

Use `kerf learn compare baseline.json alternative.json` to compare two completed, independently recorded runs for the same project and scenario. Each input points to a frozen project diary JSON file from the corresponding run. Keep the engine revision, model, review and engineering checks, and all but one strategy setting fixed. Use evidence with distinct project commits, sessions and review records. Project context and settings are operator declarations.

## Prepare two independent diaries

1. Use two isolated worktrees based on the same engine revision. Use the same fresh project name in each, absent from the shared starting revision. Start with matching design inputs and checks and record independent project commits in each worktree.
2. Log only the measured sessions for that trial with `kerf diary <project> --log-session <session.jsonl>`. Then run `kerf diary <project>` in each worktree and save its JSON as a separate frozen snapshot.
3. Put each trial's JSON description beside its snapshot. Cumulative before/after diaries from the same worktree share project commits and are reported as incomparable.

Each trial input uses this shape, here with synthetic values.

```json
{
  "context": {
    "project": "example_fixture",
    "category": "fixtures",
    "scenario": "align a small bracket",
    "engine": "engine-revision",
    "model": "recorded-model",
    "checks": "same-approved-checks"
  },
  "settings": {"review_order": "early", "intake": "guided"},
  "diary": "baseline-diary.json"
}
```

The diary path is relative to the trial file. The comparison uses these diary fields.

- Measured input, output, cache write and cache read tokens from recorded sessions with the declared model and a positive message count. The token difference compares the sum of all four categories.
- Number of recorded independent review commits. A completed review must have a recorded verdict. An alternative that ends in a failed review cannot be proposed.
- Number of recorded findings assigned to detail or final review. The diary infers the stage from git history, so the count measures recorded late findings.

For comparable exam evidence, each trial can optionally include `"exam_score": {"series": "fixture-rubric", "matched": 3, "total": 4}` using an aggregate receipt for the same rubric. Provide only the aggregate and a shared, non-sensitive series label.

The receipt includes the context, settings, aggregate evidence, diary digests and recommendation under `.cache/learning-strategies/`. Positive differences show regressions. A comparison with a regression, a tie, or insufficient evidence retains the baseline value in the recommendation. An improvement is proposed for review. Worker settings and any trial execution remain under owner control.

For proven parts or assemblies, use the [existing reviewed module library](MODULES.md). A design still needs its own engineering checks and review.
