# Overnight Learning controls

Open **Learning** in Studio to allow overnight practice, set weekly run and token limits, and inspect current eligibility. Overnight practice starts off. The local control panel evaluates the 1:00–7:00 a.m. window in America/New_York, including daylight-saving changes. The weekly meter starts on Monday in the same time zone.

An active Studio job takes priority. Both limits and both current-week measured counts must be available before the eligibility checks can pass. A reached limit blocks eligibility. `kerf learn runtime` shows the same local configuration, with Studio job activity unknown outside the Studio process.

Studio stores the settings in the local practice workspace. The expected local meter receipt, `practice/learning-usage.json`, has an Eastern `week_start` date, a `runs_started` count and a measured `tokens` count. Only the current week's valid counts qualify. Missing, stale and partial evidence stays unknown. The future local runner owns metering, launch-time reservations, isolation, reporting and undo.
