# Workflow automation examples

Each folder contains a Checkme workflow export, a synthetic fixture, expected results and a guide. Start with a manual run and review the steps before enabling any scheduled or event trigger.

| Example | What it demonstrates |
| --- | --- |
| [Retail fulfilment](01-retail-fulfilment/) | Join three API responses, flag shortages, review two batches, verify changes |
| [Invoice reconciliation](02-invoice-reconciliation/) | Compare integer amounts and detect duplicates |
| [Support triage](03-support-triage/) | Route by category and urgency |
| [Scheduled sales](04-scheduled-sales/) | Calculate a daily sample summary |
| [Webhook alert](05-webhook-alert/) | Validate an event and apply a threshold |
| [Incomplete data](06-incomplete-data/) | Stop dependent steps on a missing record |

## Reproduce all six simulations

From the repository root with the Checkme backend environment installed, run

```sh
apps/api/.venv/bin/python workflow-automation-examples/simulate.py
```

The runner imports and validates each workflow, uses the real step engine and restricted Python subprocess, replaces network responses with fixture data and applies test decisions locally. No provider key, external write or live computer session is required. The last example deliberately fails its first step. PASS means the failure and skipped calculation matched the saved result. Use `--update` only to regenerate expected files after reviewing a deliberate change.

## Run in Checkme

1. Open Workflows, choose Import and select one folder's workflow.json.
2. Review the endpoints, scripts, trigger and write destinations. For input-driven examples, copy the input value from fixture.json into the run input field.
3. Use Run now. Live runs contact the configured services. Fixtures and their review decisions only apply inside simulate.py.
4. Review write requests from run history. Check response codes and fresh data before considering a change persistent. An uncertain write requires checking the destination to avoid duplicate effects.

The simulation checks the workflow logic. It does not test scheduler delivery, webhook signatures, production credentials, concurrency or provider availability. Keep secrets in connectors and out of exported JSON. Public API data is stored with the run. Use field filtering or pagination for large datasets. The Python step has no imports or network access and has separate input, output, time and memory limits.
