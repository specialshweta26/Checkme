# Service health event

Identify service incidents from incoming events.

## How it runs

Validate the fraction of failed requests and escalate at five percent or above.

## Try it

Run [the offline simulator](../README.md) from the repository root. Inspect the sample [input and API fixtures](fixture.json) and compare with the [expected result](result.json). The simulator exercises the saved steps with synthetic data. It never activates a schedule or sends a request.

## Expected outcome

An 8% error rate triggers escalation. The simulation tests the payload handler only.

## Adapt it in Checkme

Import [workflow.json](workflow.json) from Workflows. Test the input object manually first. Use Checkme’s generated webhook URL and secret for delivery and pass a unique X-Event-Id. Keep secrets out of this folder.
