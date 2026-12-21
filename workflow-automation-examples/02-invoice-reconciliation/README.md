# Invoice reconciliation

Catch duplicate invoices and price differences before payment.

## How it runs

Index purchase orders by ID, compare integer cents and flag repeated invoice IDs.

## Try it

Run [the offline simulator](../README.md) from the repository root. Inspect the sample [input and API fixtures](fixture.json) and compare with the [expected result](result.json). The simulator exercises the saved steps with synthetic data. It never activates a schedule or sends a request.

## Expected outcome

Invoice B differs by $20 and the second A is a duplicate. No payment is issued.

## Adapt it in Checkme

Import [workflow.json](workflow.json) from Workflows. Paste only the fixture input object into Run now. Use separate currency groups and persistent duplicate checks for production.
