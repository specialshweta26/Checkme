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
- `generate_video`: says that no video provider has been chosen yet and offers an image instead.
- Both are in the `media` tool group (`app/agent/tool_scope.py`) and in the task catalog.

## Providers

- `app/media/providers.py` defines the contract: `ImageProvider` and `VideoProvider`, each with `estimate(request)`
  and `generate(request)`, returning the bytes and the cost.
- **OpenAI Images** is the image provider (the user's choice, December 2026):
  - The model is `IMAGE_MODEL`, `gpt-image-1` by default.
  - Which models a key can use depends on the account: GPT Image needs a verified organization, and older models get
    retired. If the key can't use the configured model, the call tries `gpt-image-1.5`, `gpt-image-1`,
    `gpt-image-1-mini` and `dall-e-3` in turn. A model that only answers with a link is downloaded. If none works,
    the error names each model's refusal.
- **Video**: none yet. To add one (OpenAI Sora, Google Veo, fal.ai, Runway), write a class with `estimate` and
  `generate`, and return it from `video_provider()`. The tools, approval, metering and attachments stay the same.

## Whose key

- If the user saved an OpenAI key on the Models page (`app/model_keys`), that key pays. The newest key that hasn't
  failed its check is used.
- The user's key always goes to OpenAI's own address (or the address saved with it), never to an `OPENAI_BASE_URL`
  proxy set for Lumio's key.
- Otherwise Lumio's `OPENAI_API_KEY` pays (or `IMAGE_API_KEY`, sent to `IMAGE_BASE_URL` when set).
- If the user's key can't use any image model (its project has no image access), Lumio's key pays instead, and the
  reply says so.
- The approval card says which one is paying.

## Cost, budget and approval

- **Price**: each request is priced before it runs, from list prices in `IMAGE_PRICES` (USD per image).
  - gpt-image-1, square: low $0.011, medium $0.042, high $0.167.
  - gpt-image-1, portrait or landscape: low $0.016, medium $0.063, high $0.25.
  - DALL-E 3: $0.04 to $0.12.
  - An unknown model is priced like the most expensive known one, so approval errs on the safe side.
- **Approval**: a request above `MEDIA_APPROVAL_USD` ($0.10 by default) puts an approval card in the chat, showing the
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
| `IMAGE_MODEL` | `gpt-image-1` | OpenAI Images model (`gpt-image-1-mini` is cheaper) |
| `IMAGE_API_KEY` | (empty: `OPENAI_API_KEY`) | Lumio's key for images |
| `IMAGE_BASE_URL` | (empty: the SDK's address, which follows `OPENAI_BASE_URL`) | Set `https://api.openai.com/v1` when `OPENAI_BASE_URL` is a proxy without image models |
| `MEDIA_APPROVAL_USD` | `0.10` | Requests priced above this ask the user first |
