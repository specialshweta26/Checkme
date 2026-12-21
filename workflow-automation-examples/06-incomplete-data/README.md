# Stop on incomplete data

Prevent a partial response from producing a misleading total.

## How it runs

The first step compares the declared row count with the actual count. A mismatch stops the dependent calculation.

## Try it

Run [the offline simulator](../README.md) from the repository root. Inspect the sample [input and API fixtures](fixture.json) and compare with the [expected result](result.json). The simulator exercises the saved steps with synthetic data. It never activates a schedule or sends a request.

## Expected outcome

The first step fails and the total is skipped. This is a passing negative test.

## Adapt it in Checkme

Import [workflow.json](workflow.json) from Workflows. Run with the fixture input, then add a third number and run again to see the successful path.
