# Retail stock and fulfilment

Find shortages, suggest substitutes and verify simulated updates.

## How it runs

Three HTTP reads feed a saved Python join. Each cart is evaluated independently. The workflow reviews task creation and substitutions separately and compares a fresh read with each approved quantity.

## Try it

Run [the offline simulator](../README.md) from the repository root. Inspect the sample [input and API fixtures](fixture.json) and compare with the [expected result](result.json). The simulator exercises the saved steps with synthetic data. It never activates a schedule or sends a request.

## Expected outcome

Two carts total $1,550. One is ready and the other is short two units. The simulated update is acknowledged but the fresh GET still shows the original item. Zero persistent changes are verified.

## Adapt it in Checkme

Import [workflow.json](workflow.json) from Workflows. Running the imported workflow calls public DummyJSON and uses its current data. Inspect each batch before approving. For real inventory, add reservation logic and a connector with durable idempotency before enabling writes.

## Live validation on 21 December 2026

The deployed template ran with current public DummyJSON data on an existing Render worker. The account ledger recorded zero LLM, Decisions and E2B charges for all three segments separated by the two reviews. These measurements apply to the saved API and Code steps. Creating new workflows with AI can incur separate charges.

| Metric | Live result |
| --- | ---: |
| Carts / products / customers | 208 / 194 / 208 |
| Fulfilment ready / shortages | 166 / 42 |
| High value (can overlap both groups) | 135 |
| GET 200 / POST 201 / PATCH 200 | 45 / 42 / 42 |
| Fresh cart reads matching proposed changes | 0 of 42 |

DummyJSON simulated the updates. None persisted. The smaller, fixed offline fixture is intended for repeatable testing.
