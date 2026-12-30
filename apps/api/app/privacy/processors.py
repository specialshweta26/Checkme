"""The outside companies this server can send personal data to (docs/PRIVACY.md "Who receives data").

Worked out from what is set up here, so the notice and the admin's contract list name the services really in use. A
service a person adds themselves (their own model key, a connected app) is their own choice and isn't listed by name.
"""

from __future__ import annotations

import os

from app.config import get_settings

# (company, what it does, what it receives, settings that mean it is in use)
KNOWN = [
    ("OpenAI", "AI models that read requests and write answers", "Messages, and the mail, files and app data a request needs", ("openai_api_key",)),
    ("Google", "Google sign-in, Gmail and Calendar", "Name, email address and the requests made for you", ("google_client_id",)),
    ("Microsoft", "Microsoft sign-in, Outlook and Calendar", "Name, email address and the requests made for you", ("microsoft_client_id",)),
    ("E2B", "The cloud computer agents work on", "Files and pages used in a task", ("e2b_api_key",)),
    ("Daytona", "The cloud computer agents work on", "Files and pages used in a task", ("daytona_api_key",)),
    ("Browserbase", "Cloud browser", "Pages opened for a task", ("browserbase_api_key",)),
    ("Steel", "Cloud browser", "Pages opened for a task", ("steel_api_key",)),
    ("Composio", "Connects outside apps", "Requests to the apps you connect and their answers", ("composio_api_key",)),
    ("Tavily", "Web search", "Search words", ("tavily_api_key",)),
    ("Brave Search", "Web search", "Search words", ("brave_search_api_key",)),
    ("Serper", "Web search", "Search words", ("serper_api_key",)),
    ("Exa", "Web search", "Search words", ("exa_api_key",)),
    ("Jina AI", "Reads web pages", "Addresses of pages opened for a task", ("browse_reader_url",)),
    ("Resend", "Sends account email", "Email address and the account message", ("resend_api_key",)),
    ("SendGrid (Twilio)", "Sends account email", "Email address and the account message", ("sendgrid_api_key",)),
    ("Twilio", "WhatsApp and phone messages", "Phone number and messages", ("twilio_account_sid",)),
    ("Meta (WhatsApp)", "WhatsApp messages", "Phone number and messages", ("whatsapp_access_token",)),
    ("Telegram", "Telegram messages", "Chat id and messages", ("telegram_bot_token",)),
    ("Slack", "Slack messages", "Slack id and messages", ("slack_bot_token",)),
    ("Discord", "Discord messages", "Discord id and messages", ("discord_bot_token",)),
    ("Stripe", "Payments", "Email address, plan and payment details", ("stripe_secret_key",)),
]


def in_use() -> list[dict]:
    s = get_settings()
    out = [{"name": n, "does": d, "receives": r} for n, d, r, keys in KNOWN if any(getattr(s, k, "") for k in keys)]
    if os.environ.get("RENDER"):
        out.insert(0, {"name": "Render", "does": "Runs Lumio's servers and database", "receives": "Everything stored in Lumio"})
    return out
