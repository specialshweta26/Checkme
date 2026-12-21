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

## Cost savings and Optimize

Quality → Cost savings shows account-wide execution attempts, including retries, since this release. The chart covers the latest 5,000 attempts in the selected UTC period. The run ledger in Postgres contains model names, counts, costs, mode and hashed comparison groups. It stores no prompts or answers. A separate usage meter still enforces existing budgets.

Select Optimize only after checking Compare only results. It keeps the workflow confidence threshold. For event jobs a complete, unredacted, explicit condition can skip an agent on a negative prediction at or above 99% confidence. Incomplete or uncertain inputs fall through to normal triage. Eligible single-message inbox cards use a 98% threshold. Self-mail, long messages and known senders retain existing checks. No mail is sent or deleted by a shortcut. Preview classification runs the current policy on a transient copy and can use provider credits.

Scheduled shortcuts accept exact, bounded integer arithmetic instructions such as “Calculate 735 × 735”. For a public JSON condition, use an instruction such as “Only if JSON https://example.org/status field state equals down, report an outage”. The worker reads a public HTTPS source with IP pinning, no cookies, credentials or redirects. A known mismatch skips the agent. Missing evidence or network errors use normal execution. Free-form prompts alone cannot suppress a schedule. Optimize omits optional shadow quality reviews.

LLM estimates use per-call input, cached input and output at configured MODEL_PRICES, with standard short-context defaults for gpt-6-luna and gpt-5.4-nano. Decisions is priced separately from generation. E2B measures elapsed execution time from a confirmed sandbox handle to the end of the attempt. The default desktop price is $0.000148/s for eight vCPUs and eight GiB. Set E2B_USD_PER_SECOND for custom templates. Unknown rates show partial results. Shared idle time, sandbox startup before a handle is returned, fees, provider discounts and unreported tokens are outside this attribution. These are usage estimates, not provider invoices.

Net savings uses the mean earlier standard LLM and attributed E2B cost for matching work in the same account and reporting window, less optimized LLM, Decisions and E2B costs. Comparison-only Decisions charges are excluded from the reference. Scheduled work is grouped by routine, instruction and trigger route. Event work is grouped by automation and agent, inbox work by connector and triage tier, and workflows by ID and definition. Different inputs can cost different amounts. Missing matches do not generate savings. Compare real outcomes before widening rollout.

### Local event filters and workflow routing

Optimize checks simple field conditions such as `Only when status is urgent` against the original record. A definite mismatch skips processing. Matching events continue through normal execution safeguards. Missing fields, mixed results and changed conditions fall back to normal evaluation.

For structured workflows, use `Route by field issue.team` to match a JSON value to one unique branch name, ignoring case. The support template can also route clear single-topic requests locally. Ambiguous requests retain model routing. Eligible draft-only support steps use a short tool-free generation with normal execution as fallback.

The recent costs view includes routing charges in each workflow total. Adding the routing line to the total would count those charges twice. Compare only keeps the original execution path.
