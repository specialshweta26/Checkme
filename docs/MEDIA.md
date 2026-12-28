# Image and video generation

An agent can make an image when the user asks ("draw a poster for the bake sale"). The image is saved as an attachment
of the chat and shown inline, open, under the reply. Code: `apps/api/app/media/`.

## Tools

- `generate_image(prompt, size, quality)`:
  - size: `1024x1024` (square), `1024x1536` (portrait) or `1536x1024` (landscape). The older DALL-E sizes map to the
    nearest one.
  - quality: `low`, `medium` (the default) or `high`.
  - Returns the file name, model, cost and who paid. The model is told not to paste a link, because the image is
    already attached.
- `generate_video(prompt, seconds, shape)`: 3 to 15 seconds, landscape or portrait, 720p with sound. It takes a few
  minutes; the reply says how long it has been going, and stopping the reply stops the wait.
- Both are in the `media` tool group (`app/agent/tool_scope.py`) and in the task catalog.

## Services

| Service | Images | Video |
|---|---|---|
| OpenAI | GPT Image (needs a verified organization) | none: Sora was shut down on 24 September 2026 |
| Google Gemini | Nano Banana | Gemini Omni |
| xAI | Grok Imagine | Grok Imagine Video |

Each is a class in `app/media/providers.py` with `estimate` and `generate`, and a row in `IMAGE` or `VIDEO`.

## Models

No model name is relied on (`app/media/models.py`). The key's own model list is read (kept for an hour) and its newest
model of the right family is used, then its next ones if that is refused. `DEFAULTS` only fill in when the list can't be
read. This matters because the names Lumio used until 28 December 2026 (`gpt-image-1`, `gpt-image-1.5`,
`gpt-image-1-mini`, `dall-e-3`) had all been shut down by OpenAI, which broke every image.

## Whose key

Set up in **Models and keys → Images, video and voice** (`/models#media`), where **Try it** makes one small image.
`app/media/sources.py` decides the order:

1. the key and model the user picked there (`users.assistant_prefs["media"]`);
2. their other keys that can do it;
3. for images, Lumio's `OPENAI_API_KEY` (or `IMAGE_API_KEY`). It pays only if the user has no such key, or their keys
   have no image model. An empty account or a refused prompt is reported instead.

A user's key goes only to its own service (or the address saved with it), never to an `OPENAI_BASE_URL` proxy set for
Lumio's key, and never to the link of a finished file elsewhere. A key that costs more than what was approved is skipped.

## Cost, budget and approval

- **Price**: each request is priced before it runs, from list prices in `IMAGE_PRICES` (USD per image).
  - GPT Image 2.6, square: low $0.025, medium $0.044, high $0.053. Gemini: $0.034 or $0.051. xAI: $0.04.
  - Video, per second: Gemini $0.07, xAI from $0.02.
  - An unknown model is priced like the most expensive known one, so approval errs on the safe side.
- **Approval**: the approved request is run by `media/tools.run_confirmed`. A request above `MEDIA_APPROVAL_USD` ($0.10 by default) puts an approval card in the chat, showing the
  prompt, size, quality, cost and who pays.
  - The approval covers that exact request, once.
  - An unattended run that the user set up (a schedule, a trigger) approves its own spend, but only until third-party
    content (mail, web pages) enters the turn. The same rule applies to its other actions.
- **Budget**: an agent that is over its daily or monthly budget (`docs/BUDGETS.md`) is refused before anything is
  generated.
- **Metering**: the cost is counted in dollars as usage kind `media:usd` (Lumio's key) or `media:usd:own` (the user's
  key), through `app/agent/meter.py`.
  - Both kinds count toward the agent's budgets.
  - Only `media:usd` counts toward the user's daily cap (`DAILY_USER_BUDGET_USD`), because the user's own key isn't
    Lumio's spend.
  - Both show on the usage page.
  - A failed call isn't counted.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `IMAGE_MODEL` | (empty: the newest) | OpenAI image model to prefer on Lumio's key |
| `IMAGE_API_KEY` | (empty: `OPENAI_API_KEY`) | Lumio's key for images |
| `IMAGE_BASE_URL` | (empty: the SDK's address, which follows `OPENAI_BASE_URL`) | Set `https://api.openai.com/v1` when `OPENAI_BASE_URL` is a proxy without image models |
| `MEDIA_APPROVAL_USD` | `0.10` | Requests priced above this ask the user first |
