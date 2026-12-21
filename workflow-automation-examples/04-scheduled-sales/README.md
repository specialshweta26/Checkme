# Scheduled sales summary

Calculate sales metrics from a small sample each morning.

## How it runs

Read the first five public carts and calculate the sample count, gross value and average.

## Try it

Run [the offline simulator](../README.md) from the repository root. Inspect the sample [input and API fixtures](fixture.json) and compare with the [expected result](result.json). The simulator exercises the saved steps with synthetic data. It never activates a schedule or sends a request.

## Expected outcome

The two fixture rows total $350 and average $175.

## Adapt it in Checkme

Import [workflow.json](workflow.json) from Workflows. Check the account time zone before enabling the 09:00 daily schedule. Replace the sample API with a date-filtered source before treating results as daily revenue.
