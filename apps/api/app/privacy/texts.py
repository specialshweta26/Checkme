"""First drafts of the privacy notice and the terms (docs/PRIVACY.md "The notice").

They describe what the app does, so a lawyer has something true to start from. The admin edits them, and only what the
admin publishes is ever shown to people. ``TODO`` marks what only the company knows; a text that still has one can't be
published."""

from __future__ import annotations

TODO = "[TO COMPLETE"


def _or(value, what: str) -> str:
    return str(value).strip() if str(value or "").strip() else f"{TODO}: {what}]"


def privacy(cfg: dict, processors: list[dict]) -> str:
    company = _or(cfg.get("company"), "legal name of your company")
    contact = _or(cfg.get("contact_email"), "privacy contact email")
    person = _or(cfg.get("contact_name"), "name of the person who answers")
    phone = f", {cfg['contact_phone']}" if cfg.get("contact_phone") else ""
    who = "\n".join(f"- **{p['name']}**: {p['does'][0].lower() + p['does'][1:]}. Receives: {p['receives'][0].lower() + p['receives'][1:]}." for p in processors)
    days = int(cfg.get("log_days") or 400)
    return f"""# Privacy notice

{company} ("we") runs Lumio, an assistant that works for you. This notice says what personal data Lumio uses, why, and what you can do about it.

## What we use, and why

- **Your account** (name, email address, time zone, sign-in records): to let you in and keep your account safe.
- **What you write, say and upload** (messages, files, voice, goals, tasks, workflows): to answer you and do the work you ask for.
- **Data from apps you connect** (such as mail, calendar, documents and business systems): to answer from it, prepare drafts and do what you approve. You choose which apps to connect and can disconnect them at any time.
- **What Lumio remembers about you and people you mention**: so you don't have to repeat yourself. You can see and delete it under Memory.
- **Meeting recordings and transcripts**, only when you start one or send the notetaker: to write your notes.
- **Health and fitness numbers**, only when you connect them: for the goals and questions you use them for.
- **Use and security records** (features used, times, IP address): to run Lumio, prevent misuse and meet the law.

We use this data only with your consent, and only for these purposes.

## Who receives it

These companies process data for us:

{who or '- ' + TODO + ': the companies that process data for you]'}

Data can be processed outside India: {_or(cfg.get("regions"), "the countries where your servers and these companies process data")}. Apps you connect yourself also receive the requests you make through Lumio.

## How long we keep it

We keep your data while you have an account. When you delete your account we delete it, except a minimal security log (what happened, when and from which IP address, with your email address turned into a code) that we keep for {days} days.

## Your rights

You can, at any time:

- see and download your data, and delete your account, under **Your data**
- correct data, or ask us to, under **Your data → Privacy requests**
- withdraw your consent under **Your data**, as easily as you gave it. Lumio then stops working on your data; what was done before stays lawful
- name someone to use these rights for you if you die or can't act yourself
- complain to us, and we answer within {int(cfg.get("answer_days") or 30)} days

## Children

Lumio is for people aged 18 or over.

## If something goes wrong

If your personal data is involved in a breach, we tell you and the Data Protection Board of India without delay: what happened, what it can mean for you, what we are doing and what you can do.

## Contact

{person}, {company}, {_or(cfg.get("address"), "postal address")}. Email {contact}{phone}.

If you aren't satisfied with our answer, you can complain to the Data Protection Board of India.
"""


def terms(cfg: dict) -> str:
    company = _or(cfg.get("company"), "legal name of your company")
    return f"""# Terms of use

These terms are between you and {company} for the use of Lumio.

## Using Lumio

- You must be 18 or over.
- Keep your sign-in safe. You are responsible for what is done from your account.
- Connect only apps and data you are allowed to use. If you add other people's personal data, make sure you may.
- Don't use Lumio to break the law, harm people, send unwanted bulk messages, or get into systems that aren't yours.

## What Lumio does, and doesn't

- Lumio uses AI, which can be wrong. Check important answers before you rely on them.
- It doesn't give legal, medical or financial advice.
- Actions such as sending a message wait for your approval unless you chose otherwise. What you approve is done in your name.

## Ending

You can delete your account at any time. We can suspend an account that breaks these terms.

## Fees, liability and law

{TODO}: fees and refunds, limits of liability, governing law and courts. Ask your lawyer for this part]

## Contact

{company}, {_or(cfg.get("address"), "postal address")}. Email {_or(cfg.get("contact_email"), "contact email")}.
"""
