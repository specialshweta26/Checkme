# Support ticket triage

Route tickets with explicit categories without a model call.

## How it runs

Map the category to a queue and flag critical tickets. Unrecognized values go to manual review.

## Try it

Run [the offline simulator](../README.md) from the repository root. Inspect the sample [input and API fixtures](fixture.json) and compare with the [expected result](result.json). The simulator exercises the saved steps with synthetic data. It never activates a schedule or sends a request.

## Expected outcome

T-12 is urgent and assigned to On-call. No notification is sent.

## Adapt it in Checkme

Import [workflow.json](workflow.json) from Workflows. Use the input object for a manual test. Replace the queue mapping and add an approved connector to notify the owner.
