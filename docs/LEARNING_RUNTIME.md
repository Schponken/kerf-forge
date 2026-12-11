# Overnight Learning controls

Open **Learning** in Studio to allow overnight practice, set weekly run and token limits, and inspect current eligibility. Overnight practice starts off. The local control panel evaluates the 1:00–7:00 a.m. window in America/New_York, including daylight-saving changes. The weekly meter starts on Monday in the same time zone.

An active Studio job takes priority. Both limits and both current-week measured counts must be available before the eligibility checks can pass. A reached limit blocks eligibility. `kerf learn runtime` shows the same local configuration, with Studio job activity unknown outside the Studio process.

## Local run accounting

In **Learning**, use **Start local meter** to establish the accounting start. Enter measured opening counts, including confirmed zeros, when available. Unknown opening counts hold eligibility for the rest of that Eastern week. The report shows when tracking began, and the next week starts within tracked accounting.

The equivalent command is `kerf learn runtime --initialize-meter`, with optional `--opening-runs` and `--opening-tokens`. Existing valid current-week totals from `practice/learning-usage.json` are retained. The receipt uses an Eastern `week_start`, a `runs_started` count and a measured `tokens` count. A metered first reservation can import those totals automatically. Recover invalid existing accounting before enrollment.

Each reservation uses one local run slot and accounts for the attempt's maximum token budget against the remaining weekly allowance. Only one reservation can be active. When the attempt finishes, the ledger records the measured total and whether it completed, failed, or was interrupted. Missing final measurements hold additional reservations until reconciled. If measured usage exceeds the reservation, the report includes the actual value and blocks more reservations for that week.

The weekly report counts local attempts in the Eastern week in which they were reserved. Legacy totals supply the opening usage without inventing individual outcomes. `kerf learn run` explains the execution prerequisite. A provider adapter with hard token, filesystem and foreground-job controls is still required.
