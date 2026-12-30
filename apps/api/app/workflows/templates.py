"""Ready-made workflows for repetitive work (docs/AGENT_BUILDER.md "Templates").

Every step runs as the user's Chief by default with the role written here, so a template never uses up the agent
limit. Templates draft and report. Anything they would send or change goes through the normal approval cards."""

from __future__ import annotations

import copy
from .fulfilment_template import TEMPLATE as FULFILMENT
from .template_library import FINANCE, HR, IT, LIBRARY, MARKETING, OPERATIONS, SALES, SECURITY, SUPPORT

CATEGORIES = (SALES, SUPPORT, OPERATIONS, FINANCE, MARKETING, HR, IT, SECURITY)

_NO_SEND = "Draft only: don't send, post or change anything."

TEMPLATES: list[dict] = [
    # ------------------------------------------------------------------ Marketing
    {
        "key": "content_calendar",
        "category": "Marketing",
        "name": "Content calendar",
        "summary": "Researches what your audience cares about this week and plans the next two weeks of posts.",
        "options": {"memory": True},
        "mode": "sequential",
        "trigger": {"type": "schedule", "schedule": {"kind": "weekly", "weekday": 0, "at": "09:00"}},
        "needs": ["web search", "memory of your brand and audience"],
        "sample_input": "B2B SaaS for warehouse teams. Audience: operations managers. Channels: LinkedIn, blog, newsletter.",
        "steps": [
            {
                "name": "Research trends",
                "role": "Marketing researcher.",
                "instruction": "Using the input and what you remember about the business, search the web for this week's news, "
                "questions and trends the audience cares about. List 8-10 topic ideas, each with one source link and why it matters.",
            },
            {
                "name": "Plan the calendar",
                "role": "Content strategist.",
                "instruction": "Turn the topic ideas into a two-week content calendar as a table: date, channel, topic, angle, "
                "format, call to action. Balance channels and avoid repeating an angle.",
            },
            {
                "name": "Review",
                "role": "Marketing lead who checks plans before they go out.",
                "instruction": "Check the calendar for gaps, weak angles and claims that need a source. Return the final calendar "
                "table followed by at most 5 short notes. " + _NO_SEND,
            },
        ],
    },
    {
        "key": "social_posts",
        "category": "Marketing",
        "name": "Social post drafting",
        "summary": "Writes a LinkedIn post, an X thread and an Instagram caption at the same time, then an editor makes them consistent.",
        "mode": "parallel",
        "trigger": {"type": "manual"},
        "needs": ["memory of your brand voice"],
        "sample_input": "We just shipped offline mode for our mobile picking app. Pickers keep working when Wi-Fi drops; data syncs when back online.",
        "steps": [
            {"name": "LinkedIn", "role": "LinkedIn copywriter.", "instruction": "Write one LinkedIn post (120-200 words) about the input: a hook line, the problem, what changed, a clear call to action, 3 hashtags."},
            {"name": "X thread", "role": "X (Twitter) copywriter.", "instruction": "Write an X thread of 3-5 posts, each under 270 characters, about the input. The first post must work on its own."},
            {"name": "Instagram", "role": "Instagram copywriter.", "instruction": "Write an Instagram caption (under 120 words) and a one-line image idea about the input. Add 5 relevant hashtags."},
        ],
        "merge": {
            "role": "Social media editor.",
            "instruction": "Make the drafts consistent in facts and voice, fix anything unclear, and return each final draft under its "
            "channel heading. " + _NO_SEND,
        },
    },
    {
        "key": "competitor_watch",
        "category": "Marketing",
        "name": "Competitor watch",
        "summary": "Checks competitors' product news, pricing and press every week and tells you what changed and what to do.",
        "options": {"memory": True},
        "mode": "parallel",
        "trigger": {"type": "schedule", "schedule": {"kind": "weekly", "weekday": 0, "at": "08:00"}},
        "needs": ["web search", "memory of last week's findings"],
        "sample_input": "Competitors: Linear, Asana, Monday.com. We sell a project tool for agencies.",
        "steps": [
            {"name": "Product changes", "role": "Product analyst.", "instruction": "For each competitor in the input, find product launches, feature changes and changelog entries from the last 7 days. Cite a link for each."},
            {"name": "Pricing", "role": "Pricing analyst.", "instruction": "For each competitor in the input, check the public pricing page and note plans, prices and limits. Say what changed if you remember earlier prices."},
            {"name": "News and hiring", "role": "Market news scout.", "instruction": "For each competitor in the input, find press coverage, funding, partnerships and notable job postings from the last 7 days. Cite a link for each."},
        ],
        "merge": {
            "role": "Competitive intelligence lead.",
            "instruction": "Write a one-page brief: the 3 changes that matter most, a table per competitor, and 3 recommended responses. "
            "Remember the prices and launches you found so next week's run can compare.",
        },
    },
    {
        "key": "lead_enrichment",
        "category": SALES,
        "name": "Lead enrichment",
        "summary": "When a new lead arrives, researches the company and person, scores the fit, and writes a CRM note.",
        "mode": "sequential",
        "trigger": {"type": "webhook"},
        "needs": ["web search", "your CRM through Composio (optional)"],
        "sample_input": '{"name": "Priya Shah", "email": "priya@acme-logistics.com", "company": "Acme Logistics", "message": "Interested in a demo"}',
        "steps": [
            {"name": "Research", "role": "Sales researcher.", "instruction": "From the lead in the input, find the company's website, size, industry, location and recent news, and the person's role. Cite links. Say what you couldn't find."},
            {"name": "Qualify", "role": "Sales development rep.", "instruction": "Score the lead's fit from 1 to 5 against what you remember about our ideal customer, with the reasons, the likely need, and the best next step."},
            {"name": "CRM note", "role": "Sales operations.", "instruction": "Write a short CRM note: summary, fit score, key facts with links, suggested first message (3 sentences). " + _NO_SEND},
        ],
    },
    # ------------------------------------------------------------------ HR
    {
        "key": "resume_screening",
        "category": "HR",
        "name": "Résumé screening",
        "summary": "Pulls the must-haves from a job description, scores each résumé against them, and writes a shortlist note.",
        "mode": "sequential",
        "trigger": {"type": "manual"},
        "needs": ["the job description and résumés pasted in, or attached files"],
        "sample_input": "JOB: Senior backend engineer, Python, Postgres, 5+ years, owns services end to end.\n\nRESUME 1: ...\n\nRESUME 2: ...",
        "steps": [
            {"name": "Requirements", "role": "Recruiter.", "instruction": "From the job description in the input, list the must-have and nice-to-have requirements as two short lists. Ignore anything about age, gender, nationality, religion, family or other protected traits."},
            {"name": "Score candidates", "role": "Fair, structured screener.", "instruction": "Score each résumé in the run input against every requirement (meets / partly / no, with the evidence quoted). Judge only skills and experience. Give each candidate a total and flag anything to verify in interview."},
            {"name": "Shortlist note", "role": "Hiring coordinator.", "instruction": "Write a shortlist note for the hiring manager: a ranked table, a two-line reason for each candidate, and suggested interview questions for the top ones. A person makes the decision. " + _NO_SEND},
        ],
    },
    {
        "key": "onboarding_checklist",
        "category": "HR",
        "name": "Onboarding checklist",
        "summary": "When someone is hired, builds their first-two-weeks plan, a task checklist by owner, and a welcome note.",
        "mode": "sequential",
        "trigger": {"type": "webhook"},
        "needs": ["memory of your onboarding policies (optional)"],
        "sample_input": '{"name": "Arjun Mehta", "role": "Customer success manager", "start_date": "2027-01-04", "manager": "Dana", "location": "Remote"}',
        "steps": [
            {"name": "Plan", "role": "HR onboarding specialist.", "instruction": "From the new hire in the input and what you remember about our policies, outline days 1, 2-5 and 6-10: goals, meetings and training."},
            {"name": "Checklist", "role": "People operations.", "instruction": "Turn the plan into a checklist grouped by owner (HR, IT, manager, new hire), each item with a due date relative to the start date. Include accounts, equipment, paperwork and introductions."},
            {"name": "Welcome note", "role": "Friendly HR partner.", "instruction": "Write a warm welcome email to the new hire with their first-day details and the checklist items they own. " + _NO_SEND},
        ],
    },
    {
        "key": "policy_answers",
        "category": "HR",
        "name": "Policy questions",
        "summary": "Answers employees' HR policy questions from your handbook, says which section it used, and says when to ask HR.",
        "mode": "single",
        "trigger": {"type": "manual"},
        "needs": ["your handbook in memory or a connected drive"],
        "sample_input": "How many days of parental leave do I get, and do I need to tell my manager in advance?",
        "steps": [
            {"name": "Answer", "role": "HR policy assistant.", "instruction": "Answer the question in the input from the company's own policies: search them with org_knowledge first when a knowledge base is linked, otherwise use memory, a connected drive or files. Quote the section you relied on and cite its file path and page. If the policies don't cover it or it's a personal case (pay, health, a complaint), say so and point to HR. Never guess."},
        ],
    },
    # ------------------------------------------------------------------ Operations
    {
        "key": "kpi_digest",
        "category": FINANCE,
        "name": "Daily KPI digest",
        "summary": "Each weekday morning, collects sales, support and finance numbers in parallel and writes one digest.",
        "options": {"memory": True},
        "mode": "parallel",
        "trigger": {"type": "schedule", "schedule": {"kind": "weekdays", "at": "08:30"}},
        "needs": ["your sheets, CRM, help desk or accounting tool through Composio or MCP"],
        "sample_input": "Targets: 40 orders/day, first response under 2h, cash on hand above $200k.",
        "steps": [
            {"name": "Sales", "role": "Sales analyst.", "instruction": "Using the connected tools, report yesterday's sales numbers (orders, revenue, pipeline changes) against the targets in the input. Say which source you used. If no source is connected, say exactly what's missing."},
            {"name": "Support", "role": "Support analyst.", "instruction": "Using the connected tools, report yesterday's support numbers (new, solved and open tickets, first response time) against the targets in the input. Say which source you used, or what's missing."},
            {"name": "Finance", "role": "Finance analyst.", "instruction": "Using the connected tools, report cash, invoices due and overdue, and notable spend against the targets in the input. Say which source you used, or what's missing."},
        ],
        "merge": {
            "role": "Chief of staff.",
            "instruction": "Write a digest that takes 60 seconds to read: a headline, a table of each KPI with target and status (on track / watch / off track), the 3 things that need attention today, and which numbers couldn't be read.",
        },
    },
    {
        "key": "invoice_po_reconciliation",
        "category": FINANCE,
        "name": "Invoice and PO reconciliation",
        "summary": "Matches invoices to purchase orders line by line and lists every mismatch to resolve.",
        "mode": "sequential",
        "trigger": {"type": "manual"},
        "needs": ["invoices and POs pasted in, attached, or in a connected mailbox or drive"],
        "sample_input": "PO-1001: 100 x Widget A @ 2.50; 20 x Widget B @ 10.00\nINV-77 (ref PO-1001): 100 x Widget A @ 2.60; 20 x Widget B @ 10.00",
        "steps": [
            {"name": "Extract", "role": "Accounts payable clerk.", "instruction": "Extract every PO and invoice in the input into tables: document number, vendor, date, PO reference, and line items (item, quantity, unit price, total). Copy figures exactly and don't round."},
            {"name": "Match", "role": "Reconciliation analyst.", "instruction": "Match each invoice to its PO and compare line by line: quantity, unit price, totals, tax, missing or extra lines. Mark each line matched or mismatched, with the difference."},
            {"name": "Exceptions", "role": "AP lead.", "instruction": "Report: invoices fully matched (ready to approve), exceptions with the exact difference and a suggested action, and documents with no match. " + _NO_SEND},
        ],
    },
    {
        "key": "vendor_followups",
        "category": "Operations",
        "name": "Vendor follow-ups",
        "summary": "Every weekday, finds vendor threads waiting on a reply and drafts one polite follow-up per vendor (only if any are overdue).",
        "options": {"memory": True},
        "mode": "sequential",
        "trigger": {"type": "schedule", "schedule": {"kind": "weekdays", "at": "10:00"}},
        "needs": ["Gmail or Outlook connected"],
        "sample_input": "Waiting on: Acme Metals (quote for 500 brackets, asked 9 days ago), Northwind Freight (delivery date for PO-4471, 5 days), Globex Paper (corrected invoice INV-3302, 4 days). Contoso Tools replied yesterday.",
        "steps": [
            {
                "name": "Find overdue",
                "role": "Procurement coordinator.",
                "instruction": "Find vendor threads where we're waiting on them (quote, delivery date, invoice, documents) and they haven't replied in 3+ business days: search the connected mailbox, or use the list in the input if there is one. Skip any your notes say were already chased today.",
                "output_schema": {
                    "type": "object",
                    "required": ["overdue"],
                    "properties": {
                        "overdue": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["vendor", "waiting_for"],
                                "properties": {"vendor": {"type": "string"}, "subject": {"type": "string"}, "waiting_for": {"type": "string"}, "days_waiting": {"type": "number"}},
                            },
                        }
                    },
                },
                "retry": {"attempts": 2, "backoff_s": 5},
            },
            {
                "name": "Draft follow-ups",
                "role": "Polite, firm procurement coordinator.",
                "instruction": "Draft a short follow-up (under 80 words) to the vendor in the item that restates what we need and by when. " + _NO_SEND,
                "condition": {"type": "field", "path": "overdue", "op": "not_empty"},
                "for_each": {"from": "previous", "path": "overdue", "max": 10, "concurrency": 3},
            },
        ],
    },
    # ------------------------------------------------------------------ Support
    {
        "key": "ticket_triage",
        "category": "Support",
        "name": "Ticket triage",
        "summary": "Classifies each new ticket by type, urgency and product area, and says which queue or person should take it.",
        "mode": "sequential",
        "trigger": {"type": "webhook"},
        "needs": ["your help desk sending a webhook (optional: connect it to apply the result)"],
        "sample_input": '{"subject": "Can\'t log in since this morning", "body": "All 40 of our users get an error 500 on login.", "customer": "Northwind (Enterprise)"}',
        "steps": [
            {"name": "Classify", "role": "Support triage specialist.", "instruction": "Classify the ticket in the input: type (bug, question, billing, feature request, account), urgency (P1-P4, with the reason), product area, sentiment, and customer tier if given."},
            {"name": "Route", "role": "Support team lead.", "instruction": "Pick the queue or team for the ticket and give a one-line handover summary, the first thing to check, and whether it needs a reply within 1 hour. Return it as a short structured block."},
        ],
    },
    {
        "key": "kb_reply",
        "category": "Support",
        "name": "Reply from knowledge base",
        "summary": "Finds the relevant help articles, drafts a reply that cites them, and checks it before a person sends it.",
        "mode": "sequential",
        "trigger": {"type": "webhook"},
        "needs": ["your help center (public URL, connected drive or memory)"],
        "sample_input": '{"subject": "How do I export my data?", "body": "I need a CSV of all orders from last year.", "help_center": "https://support.example.com"}',
        "steps": [
            {"name": "Find articles", "role": "Support knowledge specialist.", "instruction": "Find the help-center articles or saved knowledge that answer the ticket in the input: search org_knowledge first when a knowledge base is linked. List each with its link or file path and the exact passage that applies. Say if nothing covers it."},
            {"name": "Draft reply", "role": "Friendly support agent.", "instruction": "Draft a reply to the customer using only the passages found: clear steps, links to the articles, under 150 words. If the knowledge base doesn't cover it, draft a holding reply and say a specialist will follow up."},
            {"name": "Check", "role": "Support QA reviewer.", "instruction": "Check the draft against the passages: is every claim supported, is the tone right, is anything promised that we can't do? Return the final reply, then a one-line QA note. " + _NO_SEND},
        ],
    },
    {
        "key": "escalation_routing",
        "category": "Support",
        "name": "Escalation routing",
        "summary": "Checks severity, account value and history at the same time, then decides whether and where to escalate.",
        "mode": "parallel",
        "trigger": {"type": "webhook"},
        "needs": ["your help desk and CRM through Composio (optional)"],
        "sample_input": '{"ticket": "Payments failing for all EU customers", "customer": "Contoso", "plan": "Enterprise", "opened_hours_ago": 3}',
        "steps": [
            {"name": "Severity", "role": "Incident analyst.", "instruction": "Judge the technical severity of the issue in the input: scope (how many users), impact (blocked, degraded, cosmetic), workaround, and whether it looks like an outage."},
            {"name": "Account value", "role": "Account manager.", "instruction": "From the input and any connected CRM, judge the customer's value and risk: plan, contract or renewal timing, and strategic importance. Say what you couldn't verify."},
            {"name": "History", "role": "Support historian.", "instruction": "From memory and any connected help desk, find related past tickets or incidents for this customer or issue and whether earlier promises were made."},
        ],
        "merge": {
            "role": "Escalation manager.",
            "instruction": "Decide: escalate now / watch / handle normally. Name the team (engineering on-call, account manager, support lead), the reason, the SLA, and a two-line internal summary to post. " + _NO_SEND,
        },
    },
    {
        "key": "support_router",
        "category": "Support",
        "name": "Support request router",
        "summary": "Reads an incoming request and sends it to the one specialist that fits: billing, technical or sales.",
        "mode": "router",
        "trigger": {"type": "webhook"},
        "needs": ["your help desk or a form sending a webhook (optional)"],
        "sample_input": '{"from": "dana@example.com", "subject": "Charged twice this month", "body": "My card shows two charges of $49 on 3 December."}',
        "steps": [
            {"name": "Billing", "role": "Billing support specialist.", "instruction": "Handle a billing request: find what the customer is asking about (charge, refund, invoice, plan), list what to check in the billing system, and draft a reply. " + _NO_SEND},
            {"name": "Technical", "role": "Technical support engineer.", "instruction": "Handle a technical problem: restate it, list likely causes and the first diagnostic steps, and draft a reply asking only for what's missing. " + _NO_SEND},
            {"name": "Sales", "role": "Sales development rep.", "instruction": "Handle a sales or pricing question: summarise the need, suggest the plan that fits, and draft a friendly reply offering a call. " + _NO_SEND},
        ],
        "merge": {
            "instruction": "Billing: charges, refunds, invoices, plan changes. Technical: errors, bugs, how-to, integrations. Sales: pricing, demos, new purchases, upgrades for new teams.",
        },
    },
    {
        "key": "research_brief",
        "category": "Marketing",
        "name": "Research brief",
        "summary": "A supervisor splits a research question across a web researcher, an analyst and a writer, then delivers one brief.",
        "mode": "supervisor",
        "trigger": {"type": "manual"},
        "needs": ["web search"],
        "sample_input": "Should a 20-person logistics software company launch a free tier? Look at what three competitors do.",
        "steps": [
            {"name": "Researcher", "role": "Web researcher who always cites sources.", "instruction": "Find facts on the web for the task you are given. Return bullet points, each with its source link."},
            {"name": "Analyst", "role": "Business analyst.", "instruction": "Analyse the material you are given: compare options, list pros, cons and risks, and give a recommendation with the reasoning."},
            {"name": "Writer", "role": "Concise business writer.", "instruction": "Write the section you are asked for in plain language, with headings and short paragraphs."},
        ],
        "merge": {
            "role": "Research lead.",
            "instruction": "Answer the question in the input with a one-page brief: summary, findings with sources, recommendation and open questions. Use the researcher for facts first, then the analyst, then the writer if useful.",
        },
    },
    {
        "key": "request_desk",
        "category": "Support",
        "name": "Request desk",
        "summary": "Sorts each request, takes the path that fits, checks the draft and leaves you one reply to approve.",
        "mode": "flow",
        "trigger": {"type": "manual"},
        "needs": ["a request to work on"],
        "sample_input": "I was charged twice for my order last week and the second charge still hasn't been returned.",
        "steps": [
            {
                "id": "sort",
                "name": "Sort the request",
                "type": "switch",
                "config": {
                    "instruction": "By what the person needs first.",
                    "cases": [
                        {"id": "money", "name": "Payment", "when": "Charges, invoices, refunds and prices"},
                        {"id": "problem", "name": "Problem", "when": "Something is broken, late or missing"},
                        {"id": "question", "name": "Question", "when": "Anything else, such as how something works"},
                    ],
                },
                "after": [{"from": "trigger"}],
            },
            {
                "id": "pay",
                "name": "Payment reply",
                "role": "Careful accounts assistant.",
                "instruction": "Draft a reply about the payment matter. Say what must be checked first and never promise a refund. " + _NO_SEND,
                "after": [{"from": "sort", "port": "money"}],
            },
            {
                "id": "fix",
                "name": "Problem reply",
                "role": "Patient support agent.",
                "instruction": "Work out the likely cause, then draft a reply with clear steps to try and what to send back if they don't help. " + _NO_SEND,
                "after": [{"from": "sort", "port": "problem"}],
            },
            {
                "id": "answer",
                "name": "Answer",
                "role": "Helpful support agent.",
                "instruction": "Answer the question from what you know about the business and its documents. Say plainly what you couldn't find. " + _NO_SEND,
                "after": [{"from": "sort", "port": "question"}],
            },
            {
                "id": "check",
                "name": "Check the reply",
                "role": "Support lead.",
                "instruction": "Check the draft for tone, promises and anything unsupported. Return the final reply, then one line on what the user should verify. " + _NO_SEND,
                "after": [{"from": "pay"}, {"from": "fix"}, {"from": "answer"}],
            },
        ],
    },
]

TEMPLATES.append(FULFILMENT)
TEMPLATES[:0] = LIBRARY  # built from exact steps, so first in the gallery
_BY_KEY = {t["key"]: t for t in TEMPLATES}


def get_template(key: str) -> dict | None:
    t = _BY_KEY.get((key or "").strip())
    return copy.deepcopy(t) if t else None


def _chain(t: dict) -> list[str]:
    names = [s["name"] for s in t["steps"]]
    if t["mode"] == "parallel":
        return names + ["Merge"]
    if t["mode"] == "router":
        return ["Router"] + names
    if t["mode"] == "supervisor":
        return ["Supervisor"] + names
    return names


def catalogue() -> list[dict]:
    """Templates for the gallery (without step text, which the editor shows after the template is used)."""
    out = []
    for t in TEMPLATES:
        out.append(
            {
                "key": t["key"],
                "category": t["category"],
                "name": t["name"],
                "summary": t["summary"],
                "mode": t["mode"],
                "trigger": t["trigger"].get("type", "manual"),
                "needs": list(t.get("needs") or []),
                "sample_input": t.get("sample_input", ""),
                "steps": _chain(t),
                "apps": list(dict.fromkeys(s["app"] for s in t["steps"] if s.get("app"))),
            }
        )
    return out
