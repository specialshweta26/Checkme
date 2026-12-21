# Watches: agents that wake on events

A routine runs on a clock. A **watch** wakes an agent when something changes.

| Watch | Trigger | Fires when |
| --- | --- | --- |
| Page (`trigger_type="page"`) | A public https page, checked every 15 min to 24 h (default 1 h) | The page changes. If you give a phrase, it fires only when that phrase newly appears. |
| Inbox (`trigger_type="inbox"`) | A number N | More than N inbox cards are waiting. It fires once per crossing and re-arms when the count drops back. |

## How it works

- `apps/api/app/automations/watches.py` runs on the worker (`start_watches()` in `main.py`) and checks due watches every 60 s.
- A check is a plain HTTP fetch or a count query, so it makes **no model call**. The first page check only records a baseline.
- When a watch fires it queues one job through `service.queue_event`. The job runs as the watch's agent, with that agent's skills and Vault scope. The lines added and removed are wrapped as untrusted data, and sensitive actions still ask first.
- Every address is checked to be public (`validate_public_url`) when the watch is saved, before each fetch, and after redirects. Private, loopback, link-local and plain-http addresses are refused.
- State such as the baseline hash, last check, last change, error and fire count lives in `automations.state` (JSONB). The check interval lives in `automations.every_minutes`.

## API

- `POST /api/automations/watches` with `{trigger_type, name, trigger, condition, every_minutes, action, agent_id}`
- `POST /api/automations/{id}/check` runs the check now.
- List, pause and delete use the existing automation routes. `serialize_automation` adds a `watch` block.
- Agents can create watches from chat with the `create_automation` tool (`trigger_type` page or inbox).

## UI

- **Agent Routines panel** (the clock button): a compact Watches section for that agent.
- **Profile → Routines → Watches tab** (`/routines?tab=watches`): every watch, with an agent picker.

Tests: `apps/api/tests/test_watches.py`.

## Structured sources

Open **Routines → Watches → Add a watch** and select a source. An agent can also create a public feed or linked Google watch from chat. Enter provider secrets only in the form. Each watch belongs to one user and agent and requires approval for sensitive actions.

### Connecting a source

- **Google Sheets** uses a linked account, spreadsheet ID, A1 range including headers and a stable key column. Grant the optional read scopes with the Google link in the form. Keep each watched range to 100 data rows, with unique headers. Checkme requests a Drive file notification channel and rereads the range when notified.
- **Gmail** uses a linked mailbox and Gmail search expression. Match on id, from, subject or snippet. For native push, configure GMAIL_WATCH_TOPIC as projects/PROJECT/topics/TOPIC in the Google OAuth project, grant gmail-api-push@system.gserviceaccount.com publisher access, and set GMAIL_WATCH_PUSH_EMAIL to the verified Pub/Sub push service account on both services. Use authenticated push with the exact public /api/webhooks/google/gmail URL as endpoint and audience. Alternatively a trusted relay can send the Pub/Sub envelope with X-Checkme-Secret matching GMAIL_WATCH_PUSH_SECRET. Without configuration the worker polls. Gmail watch registration is mailbox-wide. Check for other applications using the same Gmail project before enabling it.
- **Shopify orders** uses the store.myshopify.com domain, a read_orders Admin API token and the webhook signing secret. In Shopify register orders/create as JSON with the URL in setup. Checkme verifies the signature over the original bytes, store, topic and delivery ID. Rules use id, name, total_price and currency. Polling uses GraphQL and the newest 100 orders.
- **Google Drive** uses a folder ID and a linked Google email. Drive change notifications prompt a fresh listing of that folder. Rules can match id, name, mimeType, createdTime or webViewLink. Folder listings cover the latest 100 files. Enable the Drive and Sheets APIs in the Google project before linking. Registration and renewal happen in the worker. A failed registration leaves polling available. Google channels expire without renewal after disabling or deleting a watch.
- **Database** takes a read-only public HTTPS REST view, never a database password or arbitrary SQL. Set a stable primary key and publish insert events from the database webhook or an adapter. Keep the fallback view scoped to the intended data and at most 100 records.
- **API** accepts a JSON object or array. Set an optional dotted path to select the records and a stable key. For example, use shipment.id and a shipment.status changes rule. Use an optional bearer token, never include secrets in URLs.
- **Sales** compares the configured field to its previous positive value for the same key. For daily revenue, publish one finalized daily total per store with a stable store ID and a 20 percent drop condition. Avoid sending partial totals.
- **Multiple conditions** applies up to eight comparisons to one record using all or any. Join different systems in the source feed first. For example, use stock below 20 and velocity above 5.

### Delivery contract

Send a POST to the per-watch URL with X-Checkme-Secret and a unique Idempotency-Key. Send a single JSON object such as `{"record":{"id":"sku-7","stock":12,"velocity":8}}`. Send `{"refresh":true}` to request a source reread instead. Rotate lost credentials under Connection details. The setup test sends a real record, and replay uses the same delivery ID. Remove external sender registrations when retiring watches.

Pushes with data are evaluated immediately. Notifications with no data schedule a read on the existing worker. The first polling snapshot is a silent baseline. Later polling checks reconcile missed changes every 15 minutes to 24 hours. An unchanged record cannot fire twice. Thresholds rearm after clearing. Change and percentage comparisons use consecutive observations. New Gmail messages and Shopify orders use immutable IDs. One poll batches matches into one job. Keep record IDs and value types consistent across push and pull.

Checks run on the existing services with three concurrent reads per worker and at most 60 due sources per pass. The due index and skip-locked claims allow more replicas later. Responses are bounded to 512 KiB, incoming events to 64 KiB and watched records to 100 per read (50 Gmail). The recent delivery cache and record history each hold 256 keys per watch. Only fired deliveries have permanent deduplication while their jobs remain. These are snapshot comparisons, not a durable replay of every intermediate change. For bursty feeds, use durable source-side delivery with retries. Polling and source subscriptions consume API quotas, and jobs can consume model and sandbox credits.

### Shared source credentials

Set WATCH_ENCRYPTION_KEY to the same randomly generated secret on the web API and background worker. Keep it in the service secret store. The web process upgrades legacy encrypted feed and Shopify credentials in locked batches. Public feeds need no stored credential. A worker unable to read a protected feed refuses to call it. Preserve the shared key across deployments. Rotating it requires re-encryption under the new key. Google account tokens continue to use the existing connector key configuration.
