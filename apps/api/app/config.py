from __future__ import annotations

import os
from functools import lru_cache
from urllib.parse import quote_plus

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _env(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip().strip('"').strip("'")
        if value:
            return value
    return ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
        env_ignore_empty=True,
    )

    public_web_url: str = "http://localhost:3000"
    memoryx_url: str = "https://memoryx.onrender.com"  # what the connect form suggests; the user can type another
    # Local development only: a one-click "Local demo account" sign-in (POST /api/auth/dev/login) so the app can be
    # used and changed without Google or Microsoft. It has no password, and the API refuses it unless PUBLIC_WEB_URL
    # is a local address, so it can never be switched on in production by accident (docs/DESIGN.md "Sign-in").
    dev_login: bool = False
    microsoft_mail_push: bool = True  # new Outlook mail wakes the inbox check; needs an https public_web_url

    openai_api_key: str = ""
    decisions_enabled: bool = True
    decisions_daily_limit: int = 100
    decisions_rpm: int = 120
    openai_model: str = "gpt-6-luna"
    openai_embedding_model: str = "text-embedding-3-small"
    openai_reasoning_effort: str = "none"
    data_reasoning_effort: str = "medium"  # once a turn works with connector data (docs/LLD.md "Data turns"); "" turns it off
    # Model for background and routing calls (memory, skill matching, browser planning). Empty = OPENAI_MODEL.
    openai_small_model: str = ""
    embedding_dims: int = 1536

    gmail_watch_topic: str = ""
    gmail_watch_push_email: str = ""
    gmail_watch_push_secret: str = ""
    google_client_id: str = Field(default="", validation_alias=AliasChoices("GOOGLE_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_ID"))
    google_client_secret: str = Field(
        default="", validation_alias=AliasChoices("GOOGLE_CLIENT_SECRET", "GOOGLE_OAUTH_CLIENT_SECRET")
    )
    microsoft_client_id: str = Field(
        default="", validation_alias=AliasChoices("MICROSOFT_CLIENT_ID", "OUTLOOK_CLIENT_ID", "AZURE_CLIENT_ID")
    )
    microsoft_client_secret: str = Field(
        default="",
        validation_alias=AliasChoices("MICROSOFT_CLIENT_SECRET", "OUTLOOK_CLIENT_SECRET", "AZURE_CLIENT_SECRET"),
    )
    microsoft_tenant: str = "common"

    # Email and password sign-in, and enterprise SSO (docs/AUTH.md). Mail for verification and password reset goes
    # through Resend (RESEND_API_KEY) or SendGrid (SENDGRID_API_KEY), or SMTP; with none, email sign-up is hidden
    # (on a local server the links are written to the API log instead).
    email_login: bool = True
    mail_from: str = ""  # e.g. "Lumio <no-reply@yourdomain.com>", on a domain verified with the mail provider
    resend_api_key: str = ""
    sendgrid_api_key: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    # JSON list of OIDC connections: [{"id": "acme", "name": "Acme", "issuer": "https://acme.okta.com",
    # "client_id": "…", "client_secret": "…", "domains": ["acme.com"], "enforce": false}]
    sso_connections: str = ""
    # Who may create a new account (docs/ROLLOUT.md). open: anyone; invite: only SIGNUP_ALLOW; closed: no one.
    # People who already have an account always sign in. SSO connections are set by the operator, so they're exempt.
    signup_mode: str = "open"
    signup_allow: str = ""  # comma-separated emails and domains: "asha@x.com, acme.com"
    # Per-user cap on all model use in a UTC day (chat, tasks and background work); 0 = no cap. USD needs MODEL_PRICES.
    daily_user_budget_usd: float = 0.0
    daily_user_token_budget: int = 0
    budget_exempt: str = ""  # comma-separated emails with no daily cap (the owner, the team)
    # Paid plans through Stripe (docs/BILLING.md). Off until STRIPE_SECRET_KEY and STRIPE_PRICE_PRO are set.
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_pro: str = ""  # the Pro plan's recurring price id (price_…)
    plan_pro_token_budget: int = 0  # Pro's daily token cap; 0 = no cap
    plan_pro_budget_usd: float = 0.0
    admin_emails: str = ""  # comma-separated: who can open the admin console (docs/ADMIN.md)

    session_secret: str = "dev-only-change-me"
    token_encryption_key: str = ""
    watch_encryption_key: str = ""
    session_ttl_days: int = 14
    file_link_ttl_days: int = 90

    database_url: str = "postgresql+asyncpg://assistant:assistant@localhost:5432/assistant"
    database_hostport: str = ""
    postgres_user: str = "assistant"
    postgres_password: str = ""
    postgres_db: str = "assistant"
    redis_url: str = "redis://localhost:6379/0"

    file_storage: str = "s3"
    storage_disk_path: str = "/var/data/attachments"
    s3_endpoint_url: str = "http://localhost:9000"
    s3_public_endpoint_url: str = "http://localhost:9000"
    s3_bucket: str = "attachments"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    attachment_max_bytes: int = 25 * 1024 * 1024

    @property
    def use_disk_storage(self) -> bool:
        return (self.file_storage or "").strip().lower() in {"disk", "local", "fs", "filesystem"}

    allow_private_mcp_urls: bool = False

    @property
    def computer_backend(self) -> str:
        """Which sandbox backs the agent's computer: "e2b", "daytona", or "" when neither is configured."""
        wanted = (self.computer_provider or "").strip().lower()
        if wanted == "daytona" and self.daytona_api_key:
            return "daytona"
        if wanted == "e2b" and self.e2b_api_key:
            return "e2b"
        if self.e2b_api_key:
            return "e2b"
        if self.daytona_api_key:
            return "daytona"
        return ""

    daytona_api_key: str = ""
    daytona_api_url: str = "https://app.daytona.io/api"
    daytona_target: str = "us"
    # The agent's computer: "e2b" (E2B Desktop sandbox, default whenever E2B_API_KEY is set) or "daytona" (fallback).
    computer_provider: str = ""
    e2b_api_key: str = ""
    e2b_usd_per_second: float = 0.
    e2b_template: str = ""  # empty = E2B's public "desktop" template
    # Your own always-on server for scheduled and event jobs (apps/runner, docs/SERVER_RUNNER.md). When set, those
    # jobs run on it; a job moves to E2B only for desktop-only steps, sites that block the headless browser, or
    # when the server is down or full.
    server_runner_url: str = ""
    server_runner_token: str = ""
    server_runner_jobs: bool = True
    # Cloud shell toolchain (docs/COMPUTER.md). Every agent's shell runs on the cloud computer; missing runtimes and
    # CLIs (node/npm, pnpm, yarn, python/pip, git, gh, vercel, render, uv, ...) are installed on demand in user space.
    computer_toolchain_env: bool = True  # PATH/npm prefix prelude on every cloud shell command (~/.npm-global, ~/.local)
    computer_auto_install: bool = True  # exit 127 for a known tool: install it and retry the command once
    computer_install_timeout_s: int = 600
    computer_node_major: int = 22  # Node.js LTS line installed from nodejs.org when node is missing
    # user_computer_shell (the user's own machine) is only offered when a local computer is connected. When it is
    # called anyway without one, the command is re-run on the cloud computer (it never touches the user's machine).
    local_shell_fallback_to_cloud: bool = True
    # Stop / interrupt (docs/LLD.md §7.9): a running chat turn or background job can be cancelled from the UI,
    # the API or WhatsApp "stop"; a new message while a turn runs interrupts it and redirects by default.
    chat_interrupt_on_new_message: bool = True
    # Teach-by-demonstration: one session lasts at most this long (seconds); the UI counts down and auto-saves.
    teach_max_seconds: int = 600
    # Spoken narration recorded while teaching is transcribed with this OpenAI model (segment timestamps
    # need whisper-1's verbose_json; other models fall back to one untimed segment).
    openai_transcribe_model: str = "whisper-1"
    teach_audio_max_bytes: int = 24 * 1024 * 1024
    # Seconds of inactivity before the sandbox pauses (Hobby plan max 3600, Pro max 86400). Each tool call extends it.
    e2b_sandbox_timeout: int = 3600
    # Web search order (comma list of stages or provider names). Default: paid APIs (Tavily first, then Brave API,
    # Serper, Exa - only the keyed ones run), then the computer browser, then keyless server engines (Brave,
    # DuckDuckGo, Wikipedia). Each stage has a time budget.
    search_order: str = "paid,browser,free"
    search_provider_timeout_s: float = 8.0  # each free engine
    search_free_timeout_s: float = 15.0  # all free engines together
    search_browser_timeout_s: float = 45.0  # browser stage when the computer is already running
    search_browser_cold_timeout_s: float = 120.0  # browser stage when it has to boot the computer first
    # auto: boot a stopped computer for search only when no paid provider is left; always; never
    search_browser_boot: str = "auto"
    search_paid_timeout_s: float = 20.0  # all paid providers together
    # Optional paid web search API keys. Tavily is the first-choice provider when configured.
    tavily_api_key: str = ""
    # Ask Tavily search for each result's page text too (include_raw_content), cached briefly so opening a result
    # is instant; and use Tavily Extract as a read-only step of the browsing ladder. Both need TAVILY_API_KEY.
    tavily_raw_content: bool = True
    # Fast answers (docs/LLD.md §7.7): quick web turns never wait on the cloud computer.
    fast_path_enabled: bool = True
    scenario_timeout_s: float = 300.0  # admin test scenarios: one question may take at most this long
    reply_target_s: float = 45.0  # a chat reply should be back within this; the admin "Reply times" counts those over
    # Paged tables from a connector (app/agent/tables.py): how much to read and how many pages at once.
    table_max_pages: int = 400
    table_max_rows: int = 100_000
    table_page_rows: int = 5000
    table_page_concurrency: int = 6  # 1 = one page after another
    catalog_cache_s: int = 600  # a gateway catalog search or action description, reused across turns; 0 = once per turn only
    action_memory_days: int = 14  # which gateway action answered which question, offered next time (agent/action_memory.py); 0 = off
    read_cache_s: int = 120  # keep a read-only tool result this long per user; 0 = off (app/agent/read_cache.py)
    # A read whose dates all lie before today (a closed day or period) is kept this long: it doesn't change, and asking
    # again only spends the source's data allowance. 0 = use READ_CACHE_S.
    read_cache_past_s: int = 6 * 3600
    voice_input: bool = True  # the chat's microphone button (app/voice/routes.py); needs OPENAI_API_KEY
    voice_output: bool = False  # offer Lumio's own OpenAI key for spoken replies too (docs/VOICE.md); it costs per answer
    voice_live_model: str = "gpt-live-1.2"  # live conversation, always on the user's own OpenAI key
    transcribe_model: str = "gpt-transcribe"  # falls back to the older model if the key can't use it
    prompt_cache_key: bool = True  # send OpenAI a per-agent prompt_cache_key, so the fixed prompt is read from cache
    stream_tokens: bool = True  # stream model tokens into the chat's working bubble (progress draft)
    tavily_include_answer: bool = True
    tavily_search_timeout_s: float = 10.0
    search_inline_pages: int = 3  # top web_search results that carry their page text
    search_inline_chars: int = 2500
    search_per_step: int = 8  # searches the agent may run at the same time; the rest wait until it has read these
    search_per_turn: int = 30  # searches in one reply; after that it answers from what it has
    search_cache_ttl_s: float = 120.0  # identical searches within this window reuse the result
    web_fetch_on_screen: bool = False  # true: paint every web_fetch on the live computer screen (old, slow)
    web_fetch_browser_fallback: str = "warm"  # warm | always | never: blocked pages in the computer browser
    web_fetch_quick_total_s: float = 12.0
    web_fetch_quick_step_s: float = 6.0
    web_read_max_pages: int = 5
    web_read_page_timeout_s: float = 10.0
    tavily_extract: bool = True
    brave_search_api_key: str = ""
    serper_api_key: str = ""
    exa_api_key: str = ""
    composio_api_key: str = ""

    # Resilient browsing (docs/BROWSING.md). Everything is optional; the defaults need no account.
    browser_locale: str = "en-IN"  # browser language (navigator.language, Accept-Language)
    browser_timezone: str = ""  # empty = the user's profile timezone (default Asia/Kolkata)
    browser_http2: bool = True  # real Chrome speaks HTTP/2; turning it off is a bot signal
    browser_channel: str = ""  # "" = bundled Chromium; "chrome" = install and use Google Chrome
    browser_challenge_wait_s: float = 15.0  # how long a passive JS bot check may take to clear by itself
    # Egress proxy for the computer browser and the server fetch, e.g. a residential/ISP proxy:
    # http://user:pass@host:port (also https:// or socks5://). Empty = direct.
    browser_proxy_url: str = ""
    browser_proxy_for_fetch: bool = True
    # Keep each user's browser cookies (encrypted, per user) so a recycled computer is a returning visitor.
    browser_profile_persist: bool = True
    # Optional hosted browser used when the site blocks ours: "browserbase" or "steel" (+ its API key).
    remote_browser_provider: str = ""
    remote_browser_use_proxy: bool = False  # the provider's own proxies (paid plans)
    browserbase_api_key: str = ""
    browserbase_project_id: str = ""
    steel_api_key: str = ""
    # Read-only alternates when a site blocks: mobile / AMP versions, a reader service, a web archive copy.
    browse_alternates: bool = True
    browse_reader_url: str = "https://r.jina.ai/"  # empty disables the reader step
    jina_api_key: str = ""  # optional, raises the reader's rate limit
    browse_archive: bool = True
    browse_step_timeout_s: float = 20.0  # each read-only ladder step
    browse_total_timeout_s: float = 60.0  # the whole read-only ladder for one URL
    browse_remote_timeout_s: float = 60.0  # one hosted-browser read

    # Fast browser (docs/BROWSING.md "Fast browser"). Each switch falls back to the older path on any error.
    browser_fast_rpc: bool = True  # cache "daemon ready" per sandbox, send commands inline, live frame off the hot path
    browser_ready_ttl_s: float = 600.0  # how long a healthy daemon is trusted without a health probe
    browser_smart_waits: bool = True  # DOM-quiet / load-state waits instead of fixed sleeps in the daemon
    browser_compact_snapshot: bool = True  # model sees the numbered tree, not the 150-element JSON list
    browser_fast_loop: bool = True  # browser_task: a small model plans batches of actions, escalates on failure
    browser_fast_model: str = ""  # model for routine browser steps; empty = OPENAI_SMALL_MODEL, then OPENAI_MODEL
    browser_escalate_model: str = ""  # model after repeated failures; empty = OPENAI_MODEL
    browser_fast_max_steps: int = 12  # model rounds per browser_task
    browser_replay: bool = True  # save successful browser_task runs and replay them without model calls
    big_table_rows: int = 20000  # a paged table bigger than this comes back as a sample first (docs/LLD.md "Big tables")
    table_file_rows: int = 3000  # a fetched table with more rows than this goes to a file on the computer
    background_loop: bool = True  # per-user goal check every 15 min (docs/GOALS.md "Background loop")
    lean_context: bool = True  # scope tool schemas to the turn, shorten old long history (docs/LLD.md "Lean context")
    mcp_session_reuse: bool = True  # keep one MCP session per connector for a whole turn (docs/LLD.md "MCP sessions per turn")
    data_integrity: bool = True  # refuse scaled, hidden or invented figures (agent/integrity.py)
    role_gate: bool = True  # specialists point out-of-role requests to the right agent (agents/role_gate.py)
    fact_check: bool = True  # figures in a reply from connector data must match it (agent/fact_check.py)
    mcp_tool_timeout_s: int = 600  # how long a connected MCP tool may take (slow dashboards and reports)
    first_turn_scout: bool = True  # gather account context before a new chat's first reply (app/agent/scout.py)
    tool_compression: bool = True  # compress tool output by content type before the model reads it (app/agent/compress)
    trim_old_pages: bool = True  # send only the latest page result in full to the model (long browser runs stay fast)
    # Operator-style browsing by sight (app/agent/vision_browser.py): on by default; the model defaults to OPENAI_MODEL.
    browser_vision: bool = True
    computer_use_model: str = ""
    # One-time: copy the old attached disk's files to R2 at startup, then the disk can be removed (app/ops/disk_backup.py).
    disk_backup: bool = False
    # On shutdown (a deploy), how long chat turns in flight may run on; keep below Render's max shutdown delay (300 s).
    shutdown_grace_s: float = 240.0
    # all | web | worker: which part of the app this process runs (see app/main.py lifespan).
    job_pool: str = "all"  # all, automation, interactive, connector, computer
    job_concurrency: int = 4
    workflow_concurrency: int = 2
    inbox_parallel_users: int = 8  # mailboxes one background process checks at once
    nudge_parallel_users: int = 8  # people one background process looks for reminders for at once
    daily_computer_seconds: int = 0
    pro_daily_computer_seconds: int = 0
    job_computer_limit: int = 0  # concurrent computer turns across replicas, zero disables
    job_computer_seconds: int = 0  # wall time from first computer call, zero disables
    db_pool_size: int = 20
    db_max_overflow: int = 20
    process_role: str = "all"
    # Per-user daily budget for background work (inbox triage, memory learning); 0 = no limit. USD needs MODEL_PRICES.
    daily_background_budget_usd: float = 0.0
    daily_background_token_budget: int = 0
    model_prices: str = ""  # JSON {"model": [input, output, cached input] USD per 1M tokens}; cost per turn in chat
    browser_run_log: bool = True  # keep each browser_task run's steps, reasons and screenshots for the user to replay
    downloads_to_desktop: bool = True  # a cloud-computer download is also saved to the paired desktop's Downloads folder
    browser_saved_logins: bool = True  # fill a site's saved sign-in as {{login_username}} / {{login_password}}
    browser_fill_variables: bool = True  # fill a saved run's variables from the user's message
    browser_heal: bool = True  # a replay step whose page changed is redone by the model; the fix waits for approval
    browser_direct_downloads: bool = True  # fetch file links with the session cookies instead of clicking through
    browser_teach_dom: bool = True  # teach mode also records selectors (not just screen coordinates)
    browser_prewarm: str = "computer"  # computer = boot/warm the browser when a turn needs it; warm = only if running; off
    browser_timing_logs: bool = True  # one log line per browser command and per fast-loop step (no typed values)

    # Optional: pin the Composio GitHub auth config used for Connect GitHub (docs/GITHUB.md). Leave empty to use the
    # first enabled GitHub auth config (Composio creates a managed one if none exists).
    composio_github_auth_config_id: str = ""
    # Optional GitHub token (no scopes needed) for browsing skill libraries: raises the anonymous limit of 60 reads
    # an hour per server to 5,000 (app/skills/library.py).
    skills_github_token: str = ""

    # WhatsApp channel (Meta WhatsApp Business Cloud API, docs/WHATSAPP.md). The channel is off unless the phone
    # number id, access token, app secret and verify token are all set.
    whatsapp_phone_number_id: str = ""
    whatsapp_access_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_business_number: str = ""  # E.164 digits of the business number, used for the wa.me link
    whatsapp_template_notify: str = ""  # approved template name for messages outside the 24h window
    whatsapp_template_lang: str = "en"
    whatsapp_graph_version: str = "v21.0"
    whatsapp_rate_limit_per_minute: int = 20
    # Inbound triage (docs/OPENHUMAN_PARITY.md group 4): a small model answers, briefs or skips channel messages and
    # automation events before the deep agent runs. Off = every message goes to the deep agent as raw text.
    inbound_triage: bool = True
    # No-progress breaker (group 4): warn after this many tool calls in a row bring nothing new, stop after 1.5x. 0 = off.
    no_progress_limit: int = 8
    # Rolling summary of long channel threads (group 4.3): older messages folded into a short summary on the thread.
    thread_summary: bool = True
    # A background worker that gives up in prose (no report_incomplete) still ends incomplete (group 4.2): one small-model
    # check on final replies with give-up wording.
    worker_gave_up_check: bool = True
    # Which WhatsApp provider runs the channel: "twilio" or "meta". Empty picks twilio when TWILIO_ACCOUNT_SID is
    # set, else meta. One shared business number serves every user; numbers are linked to accounts by code.
    whatsapp_provider: str = ""
    # Public base URL Twilio posts to (the web app, which proxies /api). Twilio signs this exact URL, so it must
    # match what is configured on the sender. Empty falls back to PUBLIC_WEB_URL.
    whatsapp_public_base_url: str = ""

    # WhatsApp via Twilio (docs/WHATSAPP.md). On when the account SID, auth token and WhatsApp number are set.
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""  # validates X-Twilio-Signature; also the REST fallback credential
    twilio_api_key_sid: str = ""  # preferred REST credential (SK...) with twilio_api_key_secret
    twilio_api_key_secret: str = ""
    twilio_whatsapp_number: str = ""  # "whatsapp:+14155238886" or "+14155238886"
    twilio_content_sid_approval: str = ""  # optional quick-reply Content template (HX...) for approvals
    twilio_content_sid_notify: str = ""  # optional approved Content template (HX...) for outside the 24h window
    twilio_status_callback: bool = False  # ask Twilio to post delivery status to /api/channels/whatsapp/twilio/status

    # Messaging channels (docs/CHANNELS.md). Each is off until its settings are set. One shared bot per platform
    # serves every user; accounts are linked with a one-time code.
    # Telegram: a bot from @BotFather. The webhook is registered on startup at PUBLIC_WEB_URL/api/channels/telegram/
    # webhook with TELEGRAM_WEBHOOK_SECRET as its secret token.
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_bot_username: str = ""  # for the t.me deep link; looked up with getMe when empty

    # Slack: a Slack app with a bot user. Events (message.im) go to PUBLIC_WEB_URL/api/channels/slack/events and
    # interactivity to .../slack/interactions, both signed with SLACK_SIGNING_SECRET. SLACK_BOT_TOKEN serves one
    # workspace; with SLACK_CLIENT_ID/SECRET any workspace can install it ("Add to Slack"), tokens stored encrypted.
    slack_signing_secret: str = ""
    slack_bot_token: str = ""
    slack_client_id: str = ""
    slack_client_secret: str = ""
    slack_app_id: str = ""  # for the "open the app" link

    # Discord: an application with a bot. Interactions (slash commands, buttons) go to PUBLIC_WEB_URL/api/channels/
    # discord/interactions, signed with the app's Ed25519 public key. Commands are registered on startup.
    discord_application_id: str = ""
    discord_public_key: str = ""
    discord_bot_token: str = ""

    # Native email channel: a dedicated Checkme mailbox (IMAP IDLE in, SMTP out). CHANNEL_EMAIL_ALLOWED_SENDERS is
    # required: addresses, "@domain" or "*"; empty drops every message. Senders must pass DKIM/DMARC unless
    # CHANNEL_EMAIL_REQUIRE_AUTH is false. Separate from SMTP_* (the mail Checkme itself sends).
    channel_email_address: str = ""
    channel_email_username: str = ""  # empty = the address
    channel_email_password: str = ""  # an app password for the mailbox
    channel_email_imap_host: str = ""
    channel_email_imap_port: int = 993
    channel_email_smtp_host: str = ""
    channel_email_smtp_port: int = 587  # 465 = implicit TLS, else STARTTLS
    channel_email_allowed_senders: str = ""
    channel_email_require_auth: bool = True
    channel_email_poll_s: int = 60  # only when the server has no IMAP IDLE

    # Microsoft Teams: an Azure Bot registration (Bot Framework). Messaging endpoint:
    # PUBLIC_WEB_URL/api/channels/teams/messages. TEAMS_TENANT_ID: single-tenant bots, and only that tenant may write.
    teams_app_id: str = ""
    teams_app_password: str = ""
    teams_tenant_id: str = ""

    # Signal: only through a signal-cli-rest-api the operator hosts and registers (normal or native mode).
    signal_api_url: str = ""
    signal_number: str = ""  # the registered number, E.164
    signal_api_token: str = ""  # optional bearer token for an API behind an authenticating proxy

    # Routing knobs, tuned by the routing eval.
    route_margin: float = 0.08
    max_tool_schemas: int = 12
    chat_rate_limit_per_minute: int = 30
    history_messages: int = 8  # the newest messages, always given with their tool records
    history_chars: int = 60_000  # a chat is given word for word up to this; its oldest half is then summarized (docs/CHAT.md)
    max_agent_steps: int = 20
    # What each model can do (tools, images, PDF, context size), from public catalogs (app/model_keys/capabilities.py).
    # Empty turns a source off; models it doesn't list are "unknown" and learned from their errors.
    model_catalog_url: str = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
    openrouter_catalog_url: str = "https://openrouter.ai/api/v1/models"
    agent_finish_check: bool = True
    # Image generation (docs/MEDIA.md): an OpenAI Images model to prefer on Lumio's key (empty = the newest one the
    # key can use), and the price above which a call asks the user first.
    image_model: str = ""
    # Lumio's own key for images, and its address. Empty = OPENAI_API_KEY, and the OpenAI SDK's address (which follows
    # OPENAI_BASE_URL). Set IMAGE_BASE_URL=https://api.openai.com/v1 when OPENAI_BASE_URL is a proxy without images.
    image_api_key: str = ""
    image_base_url: str = ""
    media_approval_usd: float = 0.10
    # Meeting bot (docs/MEETINGS.md "Bot"): runs in its own E2B sandbox; the longest it stays, and how long it waits to
    # be let in.
    meeting_bot_max_minutes: int = 120
    meeting_bot_admit_wait_s: int = 600  # compare a finished turn with the request (one small-model call, two if work is left)

    @model_validator(mode="after")
    def fill_oauth_from_environ(self):
        if not self.google_client_id:
            self.google_client_id = _env("GOOGLE_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_ID")
        if not self.google_client_secret:
            self.google_client_secret = _env("GOOGLE_CLIENT_SECRET", "GOOGLE_OAUTH_CLIENT_SECRET")
        if not self.microsoft_client_id:
            self.microsoft_client_id = _env("MICROSOFT_CLIENT_ID", "OUTLOOK_CLIENT_ID", "AZURE_CLIENT_ID")
        if not self.microsoft_client_secret:
            self.microsoft_client_secret = _env(
                "MICROSOFT_CLIENT_SECRET", "OUTLOOK_CLIENT_SECRET", "AZURE_CLIENT_SECRET"
            )
        if self.public_web_url:
            self.public_web_url = self.public_web_url.rstrip("/")
        return self

    @property
    def dev_login_enabled(self) -> bool:
        from urllib.parse import urlparse

        host = (urlparse(self.public_web_url).hostname or "").lower()
        local = host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".localhost")
        return bool(self.dev_login) and local

    @property
    def secure_cookies(self) -> bool:
        return self.public_web_url.startswith("https://")

    @property
    def async_database_url(self) -> str:
        from urllib.parse import urlparse

        hostport = (self.database_hostport or "").strip()
        for prefix in ("http://", "https://", "postgresql://", "postgres://", "postgresql+asyncpg://"):
            if hostport.lower().startswith(prefix):
                hostport = hostport[len(prefix) :].lstrip("/")
                break
        if "@" in hostport:
            hostport = hostport.rsplit("@", 1)[-1]
        hostport = hostport.split("/")[0].strip()
        if hostport:
            user = quote_plus(self.postgres_user or "assistant")
            password = quote_plus(self.postgres_password or "")
            db = quote_plus(self.postgres_db or "assistant")
            return f"postgresql+asyncpg://{user}:{password}@{hostport}/{db}"
        url = (self.database_url or "").strip()
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://") :]
        if url.startswith("postgresql://") and "+asyncpg" not in url:
            url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        host = (urlparse(url.replace("postgresql+asyncpg://", "postgresql://", 1)).hostname or "").lower()
        if os.environ.get("RENDER") and host in {"", "localhost", "127.0.0.1", "postgres", "postgresql"}:
            raise RuntimeError(
                "Render DATABASE_HOSTPORT is missing or still points at Docker. "
                "On checkme-api, set DATABASE_HOSTPORT from checkme-postgres (hostport) and remove any DATABASE_URL that uses host 'postgres'."
            )
        return url

    @property
    def database_host(self) -> str:
        from urllib.parse import urlparse

        raw = self.async_database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        parsed = urlparse(raw)
        host = parsed.hostname or ""
        port = parsed.port
        return f"{host}:{port}" if port else host


@lru_cache
def get_settings() -> Settings:
    return Settings()
