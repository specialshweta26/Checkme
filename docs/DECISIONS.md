# OpenAI Decisions in Checkme

Use Quality → OpenAI Decisions. Each account starts off. Test sample invoice sends one synthetic request even when off. Compare only sends excerpts from eligible real runs to OpenAI, including email and job content. Enable only for accounts allowed to share those data. URL and credential pattern removal is best effort. Do not put secrets in automation instructions. No prompts are stored in decision telemetry.

* Event and watch comparisons follow deterministic trigger checks. The event agent still applies the optional relevance condition. A shadow disagreement never discards a job.
* Scheduled work and events predict capabilities and urgency. The existing dispatcher, approval checks and isolated computer policy stay authoritative. Results of full agent runs can be scored for completion.
* Lightweight inbox triage compares reply, respond and discard. The existing generator retains summaries, drafts and key points. Classification uses text excerpts, including document descriptions. It does not upload attachment binaries.
* Use in workflows adds high-confidence AI judge and branch selection. Only listed branches are eligible. Confidence below 95%, large inputs, refusals, unsupported providers and failures use the original decider. Explicit comparisons stay local. Judge and router confidence are estimates. Review comparisons before enabling this mode.

The API and worker need the same Redis and provider configuration. Account mode lives in Redis and defaults off after eviction. Counters reset at UTC midnight. Cost assumes uncached input at $0.10 per million tokens. Check actual provider billing for adjustments. Activity counts include cache hits. Repeated answers are cached for five minutes per tenant, agent, provider key and request hash. Application storage contains typed answers in job metadata and aggregate counters in Redis.

Default limits on both services are DECISIONS_DAILY_LIMIT=100 attempts per user and DECISIONS_RPM=120 per provider key. Four requests can be in flight per process. The daily reservation includes retries and requests blocked by the minute limit. Limits use Redis and are operational controls, not billing guarantees. Set DECISIONS_ENABLED=false to disable all calls. Existing worker pools and database claims remain unchanged. No new Render service is needed.

Provider reference https://developers.openai.com/api/docs/guides/decisions

For a scoped trial, start with Decisions off and select a single watch in Quality. Compare only this watch uses a 30-minute Redis expiry and processes only the selected watch’s event triage. Choose Off to stop it early.
