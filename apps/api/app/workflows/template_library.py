"""Business templates built from exact steps: read rows from an app, filter, check, judge, act, and write the outcome back
(docs/AGENT_BUILDER.md "Templates").

An app is named the way people say it. A step uses the user's own connection of that name, or a marketplace they have
connected, and says so when there is neither (app/workflows/plugins.py app_scope). Every send or change still asks the
user first. Sheets are described by their columns, so any sheet with those columns works."""

from __future__ import annotations

_JSON = {"s": ["string", "null"], "n": ["number", "null"], "i": ["integer", "null"], "b": ["boolean", "null"]}
_PLAIN = {"s": "string", "n": "number", "i": "integer", "b": "boolean"}


def _fields(spec: str) -> list[tuple[str, str]]:
    """"row:i name paid:b" -> [("row", "i"), ("name", "s"), ("paid", "b")]"""
    return [(f.split(":")[0], (f.split(":") + ["s"])[1]) for f in spec.split()]


def rows(spec: str) -> dict:
    """The output of a step that reads rows."""
    props = {name: {"type": _JSON[kind]} for name, kind in _fields(spec)}
    return {"type": "object", "properties": {"rows": {"type": "array", "items": {"type": "object", "properties": props}}}, "required": ["rows"]}


def _after(after: str) -> list[dict]:
    """"read check:yes" -> what a step runs after."""
    return [{"from": a.split(":")[0], **({"port": a.split(":")[1]} if ":" in a else {})} for a in after.split()]


def app(sid: str, name: str, app: str, after: str, instruction: str, gives: str = "") -> dict:
    return {"id": sid, "name": name, "app": app, "after": _after(after), "instruction": instruction, **({"output_schema": rows(gives)} if gives else {})}


def agent(sid: str, name: str, after: str, instruction: str, gives: str = "") -> dict:
    return {"id": sid, "name": name, "after": _after(after), "instruction": instruction, **({"output_schema": rows(gives)} if gives else {})}


def prompt(sid: str, name: str, after: str, ask: str, fields: str = "", each: bool = False, pick: dict | None = None) -> dict:
    """``pick``: {field: [the only values it may have]}."""
    out = {k: {"type": _PLAIN[t], **({"enum": pick[k]} if pick and k in pick else {})} for k, t in _fields(fields)} if fields else {}
    return {"id": sid, "name": name, "type": "prompt", "after": _after(after), "config": {"prompt": ask, "each": each, **({"fields": out} if out else {})}}


def _cond(path: str, op: str, value=None) -> dict:
    return {"type": "field", "path": path, "op": op, **({} if value is None else {"value": value})}


def keep(sid: str, name: str, after: str, *where: tuple, sort: str = "", order: str = "asc", limit: int = 0) -> dict:
    return {"id": sid, "name": name, "type": "filter", "after": _after(after),
            "config": {"where": [_cond(*w) for w in where], "sort": sort, "order": order, "limit": limit}}  # fmt: skip


def split(sid: str, name: str, after: str, path: str, op: str, value=None) -> dict:
    """An If that sends every row its own way."""
    return {"id": sid, "name": name, "type": "if", "after": _after(after), "config": {"condition": _cond(path, op, value), "each": True}}


def choose(sid: str, name: str, after: str, path: str, op: str, value=None) -> dict:
    """An If for the whole run."""
    return {"id": sid, "name": name, "type": "if", "after": _after(after), "config": {"condition": _cond(path, op, value)}}


def new_only(sid: str, name: str, after: str, key: str) -> dict:
    return {"id": sid, "name": name, "type": "dedup", "after": _after(after), "config": {"from": "previous", "path": "rows", "key": key}}


def code(sid: str, name: str, after: str, text: str) -> dict:
    return {"id": sid, "name": name, "type": "code", "after": _after(after), "config": {"code": text.strip()}}


def daily(at: str) -> dict:
    return {"type": "schedule", "schedule": {"kind": "daily", "at": at}}


def weekdays(at: str) -> dict:
    return {"type": "schedule", "schedule": {"kind": "weekdays", "at": at}}


def weekly(day: int, at: str) -> dict:
    return {"type": "schedule", "schedule": {"kind": "weekly", "weekday": day, "at": at}}


def every(minutes: int) -> dict:
    return {"type": "schedule", "schedule": {"kind": "interval", "every_minutes": minutes}}


HOOK = {"type": "webhook"}
HAND = {"type": "manual"}


def make(key: str, category: str, name: str, summary: str, trigger: dict, needs: list[str], *steps: dict, sample: str = "") -> dict:
    return {"key": key, "category": category, "name": name, "summary": summary, "mode": "flow", "trigger": trigger, "needs": needs,
            "sample_input": sample, "steps": list(steps)}  # fmt: skip


CHECK_NUMBERS = """
# A number is usable with its country code: + and 10 to 15 digits.
out = []
for r in prev:
    raw = str(r.get("phone") or "").strip()
    digits = "".join(c for c in raw if c in "0123456789")
    ok = raw[:1] == "+" and 10 <= len(digits) <= 15
    out.append({**r, "phone": "+" + digits if ok else raw, "phone_ok": ok})
out
"""

DUE_DAYS = """
# Days past the due date: above 0 is overdue, 0 is today, below 0 is still to come.
out = []
for r in prev["rows"]:
    if r.get("due_date"):
        out.append({**r, "days_late": days_between(r["due_date"], today)})
out
"""

QUIET_DAYS = """
# Days since the last contact.
out = []
for r in prev["rows"]:
    if r.get("last_activity"):
        out.append({**r, "quiet_days": days_between(r["last_activity"], today)})
out
"""

DAYS_LEFT = """
# Days until the date, below 0 when it has passed.
out = []
for r in prev["rows"]:
    if r.get("date"):
        out.append({**r, "days_left": days_between(today, r["date"])})
out
"""

COMPARE_ACCESS = """
# Accounts with access whose owner isn't on the current staff list.
staff = {str(p.get("email") or "").strip().lower() for p in steps["Staff list"]["rows"]}
if not staff:
    raise ValueError("The staff list came back empty, so nobody can be compared with it.")
out = []
for a in steps["Accounts with access"]["rows"]:
    email = str(a.get("email") or "").strip().lower()
    if email not in staff:
        out.append({**a, "reason": "Not on the staff list" if email else "No email on the account"})
out
"""

MATCH_INVOICE = """
# The invoice against its purchase order.
inv = steps["Read the invoice"]
orders = [o for o in steps["Find the order"]["rows"] if str(o.get("po_number") or "").strip().lower() == str(inv.get("po_number") or "").strip().lower()]
problems = []
if not inv.get("po_number"):
    problems.append("The invoice has no order number")
elif not orders:
    problems.append("No order " + str(inv["po_number"]))
else:
    order = orders[0]
    if abs(float(order.get("total") or 0) - float(inv.get("total") or 0)) > 0.01:
        problems.append("Invoice total " + str(inv.get("total")) + ", order total " + str(order.get("total")))
    if order.get("invoiced"):
        problems.append("This order was already invoiced")
{**inv, "matches": not problems, "problems": problems}
"""

DAY_NUMBERS = """
# Today's figures next to the day before, with the change in percent.
rows = prev["rows"]
out = []
for r in rows:
    now, was = float(r.get("value") or 0), float(r.get("previous") or 0)
    out.append({"measure": r.get("measure"), "value": now, "previous": was, "change_pct": round((now - was) / was * 100, 1) if was else None})
out
"""

REORDER = """
# What to order: enough to cover the days until delivery plus the days of stock wanted.
out = []
for r in prev["rows"]:
    daily = float(r.get("sold_per_day") or 0)
    wanted = daily * (float(r.get("lead_days") or 0) + float(r.get("cover_days") or 0))
    have = float(r.get("in_stock") or 0) + float(r.get("on_order") or 0)
    if daily > 0 and have < wanted:
        out.append({**r, "order_quantity": round(wanted - have + 0.499)})
out
"""

SALES, SECURITY, SUPPORT, FINANCE, HR, IT, MARKETING, OPERATIONS = (
    "Sales and leads", "Security", "Support", "Finance", "HR", "IT", "Marketing", "Operations")  # fmt: skip

LIBRARY: list[dict] = [
    # ------------------------------------------------------------------ Sales and leads
    make(
        "lead_whatsapp_welcome", SALES, "WhatsApp welcome for new leads",
        "Reads new leads from a Google Sheet every evening, checks each number, sends a WhatsApp welcome and marks every row sent or not sent.",
        daily("18:15"), ["Google Sheets with columns name, phone, interest, status", "WhatsApp Business and an approved template"],
        app("read", "Read new leads", "Google Sheets", "trigger",
            "Open my leads sheet and return every row whose status is empty or Pending: row (the row number), name, phone, interest, status. Give phone "
            "with + and its country code; when the sheet leaves the code out, use the country my business is in.", "row:i name phone interest status"),
        keep("limit", "At most 50 a run", "read", ("phone", "not_empty"), limit=50),
        code("numbers", "Check the numbers", "limit", CHECK_NUMBERS),
        split("valid", "Number usable?", "numbers", "phone_ok", "==", True),
        prompt("write", "Write each message", "valid:yes",
               "Write a short, friendly WhatsApp welcome for this lead, using their name and what they were interested in. Two or three sentences and one "
               "easy question. No prices or promises.", "message", each=True),
        app("send", "Send on WhatsApp", "WhatsApp Business", "write",
            "Send each lead its message on its phone number, once. When the account needs an approved template for a first message, use the welcome "
            "template with the lead's name. Hand on every lead with sent true or false and the reason.", "row:i name phone sent:b reason"),
        app("mark", "Mark as sent", "Google Sheets", "send",
            "In my leads sheet, find each row by its row number and set status to Sent when sent is true, else to Failed, with today's date and the reason."),
        app("bad", "Mark as not sent", "Google Sheets", "valid:no",
            "In my leads sheet, find each row by its row number and set status to Check number. Change nothing else."),
    ),
    make(
        "lead_capture_score", SALES, "Capture, score and route leads",
        "Takes a lead from your form or ad, scores it, saves it in the CRM and tells the right salesperson when it is hot.",
        HOOK, ["Your form or ad tool, sending to this workflow's address", "HubSpot or another CRM", "Slack"],
        prompt("score", "Score the lead", "trigger",
               "Read this lead from our form. Score it 0-100 on fit and intent: a clear need, a company or budget, and a wish to talk soon score high. Take "
               "the contact details over exactly as given, empty when missing.", "name email phone company need score:i why"),
        app("save", "Save in the CRM", "HubSpot", "score",
            "Look the lead up by email, then by phone. Update that contact, or create one when there is none, with the details, the score and the reason."),
        choose("hot", "Hot lead?", "score", "score", ">=", 70),
        app("tell", "Tell sales", "Slack", "hot:yes",
            "Post in the sales channel: the lead's name, company, need, score and why, and that the first call should be today."),
        app("nurture", "Add to nurture list", "HubSpot", "hot:no", "Add this lead to the nurture list. Send nothing."),
        sample='{"name": "Asha Rao", "email": "asha@example.com", "company": "Rao Textiles", "message": "Need 200 uniforms by March, please call"}',
    ),
    make(
        "lead_research_sheet", SALES, "Research and enrich a lead list",
        "Works through a list of companies in a sheet, looks each one up on the web, scores the fit and writes the findings back.",
        weekdays("08:30"), ["Google Sheets with columns company, website, status", "Web search"],
        app("read", "Read companies", "Google Sheets", "trigger",
            "Open my prospects sheet and return the rows whose status is empty: row, company, website.", "row:i company website"),
        keep("few", "Ten a run", "read", ("company", "not_empty"), limit=10),
        {**agent("research", "Look each one up", "few",
                 "Look up this company on its website and the web: what it does, size, location and one recent piece of news with its link. Leave out what you can't find.",
                 ), "for_each": {"from": "previous", "max": 10},
         "output_schema": {"type": "object", "properties": {"row": {"type": "integer"}, "company": {"type": "string"}, "about": {"type": "string"},
                                                            "size": {"type": "string"}, "news": {"type": "string"}, "link": {"type": "string"}},
                           "required": ["row", "company", "about"]}},
        prompt("fit", "Score the fit", "research", "Score 0-100 how well this company fits a business like ours, going only by what is given, and say why in one sentence.",
               "score:i why", each=True),
        app("write", "Write it back", "Google Sheets", "fit",
            "In my prospects sheet, find each row by its row number and fill about, size, news, link, score and why. Set status to Researched."),
    ),
    make(
        "quiet_deals", SALES, "Wake up quiet deals",
        "Finds open deals nobody has touched for two weeks, writes a follow-up for each and leaves it as an email draft for the owner.",
        weekly(0, "09:00"), ["HubSpot or another CRM", "Gmail or Outlook"],
        app("read", "Read open deals", "HubSpot", "trigger",
            "Return all open deals: id, deal, contact, email, stage, amount, last_activity (the date as YYYY-MM-DD) and the last note.",
            "id deal contact email stage amount:n last_activity note"),
        code("days", "Count quiet days", "read", QUIET_DAYS),
        keep("quiet", "Quiet for 14 days", "days", ("quiet_days", ">=", 14), ("email", "not_empty"), sort="amount", order="desc", limit=20),
        prompt("write", "Write follow-ups", "quiet",
               "Write a short follow-up email for this deal that picks up from the last note and suggests one next step. Friendly, no pressure, no invented facts.",
               "subject body", each=True),
        app("draft", "Save as drafts", "Gmail", "write",
            "Save each follow-up as an email draft to the contact. Don't send. Then list the deals by amount with the days without contact and the draft's subject."),
    ),
    make(
        "appointment_reminders", SALES, "Appointment and demo reminders",
        "Reads tomorrow's bookings, reminds each customer and marks the ones without contact details for a call.",
        daily("17:00"), ["Google Calendar", "WhatsApp Business"],
        app("read", "Read tomorrow", "Google Calendar", "trigger",
            "Return tomorrow's customer appointments: id, name, time (as shown to the customer), service, phone with + and country code from the booking, empty when missing.",
            "id name time service phone"),
        split("has", "Has a number?", "read", "phone", "not_empty"),
        prompt("write", "Write reminders", "has:yes", "Write a one or two sentence reminder with the time and what it is for, and ask them to reply if they need to change it.",
               "message", each=True),
        app("send", "Send reminders", "WhatsApp Business", "write", "Send each customer their reminder once, then list who was reminded and any that failed."),
        prompt("call", "List for a call", "has:no", "Write a short list of customers to phone about tomorrow's appointment: name, time and service."),
    ),
    # ------------------------------------------------------------------ Security
    make(
        "security_alert_triage", SECURITY, "Security alert triage",
        "Takes an alert from your monitoring, gathers the context that decides it, closes clear false alarms and opens a ticket for the rest.",
        HOOK, ["Your SIEM or monitoring, sending to this workflow's address", "Jira", "Slack"],
        prompt("read", "Read the alert", "trigger", "Take out of this alert what an analyst needs. Leave a field empty when the alert doesn't have it.",
               "title source user device address file_hash time_seen raw_severity"),
        agent("context", "Gather context", "read",
              "For the user, device, address and file hash in this alert: look up what public threat sources say about the address and hash, and, with the tools you "
              "have, whose account it is and whether the same alert came before. Report each finding with its source. Only look things up; change nothing."),
        prompt("judge", "Decide", "context",
               "Decide how serious this alert is from the findings alone. Say false_alarm only when the findings clearly explain it as normal; when in doubt, needs_analyst.",
               "verdict severity summary next_step", pick={"verdict": ["false_alarm", "needs_analyst"], "severity": ["low", "medium", "high", "critical"]}),
        choose("real", "Needs a person?", "judge", "verdict", "==", "needs_analyst"),
        app("ticket", "Open a ticket", "Jira", "real:yes", "Open one security ticket with the summary, severity, evidence and next step. If an open ticket has the same title, add a comment there instead. Hand on its link."),
        app("tell", "Alert the team", "Slack", "ticket", "Post the severity, the summary, the next step and the ticket link in the security channel."),
        prompt("close", "Record the reason", "real:no", "Write one line on why this alert was closed as a false alarm, with the evidence that shows it."),
        sample='{"rule": "Login from new country", "user": "asha@example.com", "ip": "203.0.113.7", "severity": "medium", "time": "2026-01-10T03:12:00Z"}',
    ),
    make(
        "phishing_reports", SECURITY, "Reported phishing emails",
        "Checks emails staff report as suspicious, tells the reporter what to do and opens a ticket for real threats.",
        {"type": "mail", "sender": "phishing-reports"}, ["The mailbox staff report to", "Jira"],
        prompt("read", "Take it apart", "trigger", "From this reported email take the reporter, the claimed sender, the real sending address, the subject, every link and attachment name, and what it asks the reader to do. Links as text.",
               "reporter claimed_sender real_sender subject links attachments asks_for"),
        agent("check", "Check sender and links", "read",
              "Check the sender's domain and each link's domain: age, reputation and whether they belong to who the email claims to be. Use public lookups; never open the links, attachments or log in anywhere."),
        prompt("judge", "Decide", "check", "Is this email phishing, spam or safe? Go by the checks. When they don't settle it, say phishing.", "verdict why reply",
               pick={"verdict": ["phishing", "spam", "safe"]}),
        choose("bad", "Phishing?", "judge", "verdict", "==", "phishing"),
        app("ticket", "Open a ticket", "Jira", "bad:yes", "Open a phishing ticket with the reporter, sender, links as text, the reason and the steps: block the sender, search for other recipients, reset the password if someone clicked."),
        prompt("answer", "Write the reply", "bad:no", "Write a short thank-you to the person who reported this email, with the verdict, why, and what they can do with it."),
    ),
    make(
        "access_review", SECURITY, "Access review",
        "Compares who has access with who still works for you and asks the owner about every account that shouldn't be there.",
        weekly(0, "08:00"), ["Google Sheets or your HR system for the staff list", "Slack or the system to review"],
        app("staff", "Staff list", "Google Sheets", "trigger", "Open the staff sheet and return everyone who works here now: name, email, team, manager.", "name email team manager"),
        app("access", "Accounts with access", "Slack", "trigger", "Return every active member account, guests included, but not bots: id, name, email, role, last_active.", "id name email role last_active"),
        code("compare", "Compare the lists", "staff access", COMPARE_ACCESS),
        keep("order", "Admins first", "compare", sort="role"),
        prompt("report", "Write the review", "order",
               "Write an access review for the system's owner: how many accounts have no current employee, then a table of name, email, role, last active and reason, with a yes/no question on removing each. If the list is empty, say every account belongs to a current employee."),
    ),
    make(
        "incident_kickoff", SECURITY, "Incident kick-off",
        "From one trigger: files the ticket, tells the team, and writes the status page text and the update for management.",
        HOOK, ["Jira", "Slack"],
        prompt("facts", "Collect the facts", "trigger", "State what is known about this incident. Leave out what isn't known.", "title what_happened affected started severity"),
        app("ticket", "File the ticket", "Jira", "facts", "Create an incident ticket with the facts and hand on its link."),
        app("room", "Tell the team", "Slack", "facts", "Post the incident's title, severity, what is affected and when it started in the incidents channel, and ask who leads it."),
        prompt("status", "Draft status page", "facts", "Write a status page notice for customers: what is affected, since when, and that we are working on it. Calm, no causes or blame, no promises on time."),
        prompt("exec", "Draft management update", "facts", "Write a five-line update for management: what happened, business effect, what is being done, what is unknown, when the next update comes."),
        {"id": "all", "name": "Put together", "type": "merge", "after": _after("ticket room status exec"), "config": {"how": "concat"}},
        sample='{"title": "Checkout failing", "detail": "Card payments return errors for about 30% of customers since 14:05", "severity": "high"}',
    ),
    make(
        "audit_evidence", SECURITY, "Audit evidence collection",
        "Collects the same evidence from the same systems every week, dates it and files it where the auditor looks.",
        weekly(4, "16:00"), ["Google Workspace, GitHub or the systems in scope", "Google Drive"],
        app("users", "User and admin list", "Google Workspace", "trigger", "List all users with role, two-step sign-in on or off and last sign-in. Read only."),
        app("code", "Code change controls", "GitHub", "trigger", "For our main repositories, list branch protection, required reviews and the last 20 merged changes with author and approver. Read only."),
        prompt("sheet", "Write the evidence", "users code",
               "Write an evidence record: the date, each system, what was collected, the full lists as tables, and a short section of exceptions such as admins without two-step sign-in or changes merged without a second person."),
        app("file", "File it", "Google Drive", "sheet", "Save this evidence record as a document in the Audit evidence folder, named with today's date. Hand on its link and the exceptions."),
    ),
    # ------------------------------------------------------------------ Support
    make(
        "enquiry_triage", SUPPORT, "Website enquiry triage",
        "Sorts each website enquiry, writes a first answer, logs it in a sheet and alerts the team when it is urgent.",
        HOOK, ["Your website form, sending to this workflow's address", "Google Sheets", "Slack"],
        prompt("sort", "Sort the enquiry", "trigger", "Sort this enquiry and write a first reply that answers what can be answered from the text and says a person will follow up on the rest.",
               "name email topic urgency summary reply", pick={"topic": ["sales", "support", "billing", "other"], "urgency": ["normal", "urgent"]}),
        app("log", "Log it", "Google Sheets", "sort", "Add one row to the enquiries sheet: today's date, name, email, topic, urgency, summary, status New."),
        choose("urgent", "Urgent?", "sort", "urgency", "==", "urgent"),
        app("tell", "Alert the team", "Slack", "urgent:yes", "Post the summary, topic, name and email in the support channel and say it is urgent."),
        app("reply", "Draft the reply", "Gmail", "urgent:no", "Save the reply as an email draft to the person who asked. Don't send."),
        sample='{"name": "Ravi", "email": "ravi@example.com", "message": "My order arrived broken and I need it for tomorrow!"}',
    ),
    make(
        "sla_escalation", SUPPORT, "Tickets about to break their deadline",
        "Checks open tickets every hour and warns the owner before a deadline passes.",
        every(60), ["Zendesk, Freshdesk or another help desk", "Slack"],
        app("read", "Read open tickets", "Zendesk", "trigger",
            "Return open tickets with a response deadline: id, subject, customer, priority, owner, hours_left (hours until the deadline, below 0 when passed) and link.",
            "id subject customer priority owner hours_left:n link"),
        keep("due", "Due within 4 hours", "read", ("hours_left", "<=", 4), sort="hours_left", limit=30),
        {"id": "new", "name": "Not warned before", "type": "dedup", "after": _after("due"), "config": {"from": "previous", "path": "", "key": "id"}},
        split("late", "Already late?", "new", "hours_left", "<", 0),
        app("lead", "Tell the team lead", "Slack", "late:yes", "Tell the support lead which tickets have missed their deadline: subject, customer, owner, hours late and link."),
        app("owner", "Remind the owners", "Slack", "late:no", "Send each owner one message with their tickets that are due soon: subject, customer, hours left and link."),
    ),
    make(
        "unhappy_customers", SUPPORT, "Unhappy customer follow-up",
        "Reads new survey answers and reviews, finds unhappy customers and prepares a personal reply for each.",
        daily("10:00"), ["Google Forms or a sheet with answers", "Gmail or Outlook"],
        app("read", "Read new answers", "Google Sheets", "trigger", "Open the survey answers sheet and return the rows whose handled column is empty: row, name, email, rating, comment.", "row:i name email rating:n comment"),
        prompt("judge", "Judge each answer", "read", "How does this customer feel, going by rating and comment, and what is it about?", "mood about", each=True, pick={"mood": ["unhappy", "neutral", "happy"]}),
        split("sad", "Unhappy?", "judge", "mood", "==", "unhappy"),
        prompt("write", "Write replies", "sad:yes", "Write a personal reply: name what went wrong in their words, apologise plainly, offer a call. No refund or discount promises.", "subject body", each=True),
        app("draft", "Save as drafts", "Gmail", "write", "Save each reply as an email draft to that customer. Don't send. List them with what each is about."),
        app("replied", "Mark as answered", "Google Sheets", "sad:yes draft", "In the survey answers sheet, set handled to today's date for the unhappy customers' rows whose draft was saved, found by row number."),
        app("mark", "Mark as read", "Google Sheets", "sad:no", "In the survey answers sheet, set handled to today's date for each of these rows, found by row number."),
    ),
    # ------------------------------------------------------------------ Finance
    make(
        "invoice_inbox", FINANCE, "Invoice inbox to books",
        "Reads invoices that arrive by email, matches each to its purchase order, records the good ones and sends the rest to a person.",
        {"type": "mail", "sender": "invoice"}, ["The mailbox invoices arrive in", "Google Sheets or your ERP for orders", "Zoho Books or another accounting app"],
        agent("open", "Open the attachment", "trigger", "Open the invoice attached to this email, or in its text, and write out everything on it: supplier, invoice number, dates, order number, each line, tax and total."),
        prompt("invoice", "Read the invoice", "open", "Take the invoice's details over exactly. Dates as YYYY-MM-DD, amounts as numbers, empty or 0 when it isn't on the invoice.",
               "supplier invoice_number po_number invoice_date due_date currency tax:n total:n"),
        app("order", "Find the order", "Google Sheets", "invoice", "In the purchase orders sheet, find the rows with this order number: po_number, supplier, total, invoiced (true when it was already invoiced).", "po_number supplier total:n invoiced:b"),
        code("match", "Match the amounts", "invoice order", MATCH_INVOICE),
        choose("ok", "Everything matches?", "match", "matches", "==", True),
        app("book", "Record the bill", "Zoho Books", "ok:yes", "Create one bill with the supplier, invoice number, dates, tax and total. If a bill with this invoice number exists, don't create another; say so."),
        prompt("ask", "Explain the problem", "ok:no", "Write a short note for accounts: supplier, invoice number, total and each problem, with what to check. Don't decide."),
    ),
    make(
        "overdue_invoices", FINANCE, "Overdue invoice reminders",
        "Finds unpaid invoices, writes a reminder that fits how late each is, and passes very late ones to a person.",
        weekdays("09:30"), ["Zoho Books, QuickBooks or a sheet of invoices", "Gmail or Outlook"],
        app("read", "Read unpaid invoices", "Zoho Books", "trigger", "Return every unpaid invoice: id, customer, email, invoice_number, amount, currency, due_date as YYYY-MM-DD, last_reminder.",
            "id customer email invoice_number amount:n currency due_date last_reminder"),
        code("late", "Count days late", "read", DUE_DAYS),
        keep("overdue", "Overdue only", "late", ("days_late", ">", 0), sort="days_late", order="desc", limit=40),
        split("very", "Over 45 days?", "overdue", "days_late", ">", 45),
        prompt("list", "List for a call", "very:yes", "Write a list of these customers for someone to call, largest amount first: customer, invoice, amount, days late."),
        prompt("write", "Write reminders", "very:no", "Write a payment reminder with the invoice number, amount and due date. Friendly up to 14 days late, firm but polite after that. No threats or fees.", "subject body", each=True),
        app("send", "Send reminders", "Gmail", "write", "Email each customer their reminder, once per invoice, except where last_reminder is within the last 7 days. List what was sent and skipped, by invoice id."),
        app("note", "Note the reminder", "Zoho Books", "send", "On each invoice that got a reminder, add a comment with today's date. Change nothing else on it."),
    ),
    make(
        "expense_receipts", FINANCE, "Receipts to expense sheet",
        "Reads a receipt you send or paste, sorts it and adds it to your expense sheet.",
        HAND, ["Google Sheets or Excel"],
        agent("open", "Read the receipt", "trigger", "Read the receipt in the input, from its text or its file, and write out the shop, date, items, tax, total and currency exactly as shown."),
        prompt("fields", "Sort it", "open", "Take the receipt's details over and choose the category that fits.", "merchant date currency tax:n total:n category note",
               pick={"category": ["travel", "meals", "office", "software", "fuel", "other"]}),
        app("add", "Add to the sheet", "Google Sheets", "fields", "Add one row to the expenses sheet: date, merchant, category, tax, total, currency, note. If a row has the same date, merchant and total, don't add it again; say so."),
        sample="Blue Tokai Coffee, 12 Jan 2026, 2 cappuccino 440.00, GST 22.00, total INR 462.00",
    ),
    make(
        "daily_numbers", FINANCE, "Daily numbers from the database",
        "Runs your daily query, works out the changes and sends a short summary with what stands out.",
        daily("08:00"), ["PostgreSQL, MySQL or another database"],
        app("query", "Run the query", "PostgreSQL", "trigger", "Read, never write: yesterday's orders, revenue, average order value, new customers and refunds, each with the same figure for the day before. One row per measure: measure, value, previous.",
            "measure value:n previous:n"),
        code("change", "Work out changes", "query", DAY_NUMBERS),
        prompt("write", "Write the summary", "change", "Write a morning summary: the most important change first in one sentence, then a table of measure, value, day before and change in percent. Point out changes over 20%. Give no causes; the data doesn't show them."),
    ),
    # ------------------------------------------------------------------ HR
    make(
        "cv_intake", HR, "CV intake and shortlist",
        "Reads applications from a folder, compares each with the job's requirements and fills a shortlist for the recruiter.",
        weekdays("09:00"), ["Google Drive folder with CVs", "Google Sheets"],
        app("files", "Find new CVs", "Google Drive", "trigger", "Return the files in my Applications folder: id, name, link, and text (what the CV says, without photo, age, gender, religion or marital status).", "id name link text"),
        new_only("new", "Only new ones", "files", "id"),
        keep("few", "Twenty a run", "new", limit=20),
        prompt("compare", "Compare with the job", "few", "Compare this CV with the job's requirements (put them here: must have, nice to have). Say which are shown, with the words that show it, and which aren't. Go only by skills and experience.",
               "candidate meets missing evidence", each=True),
        app("sheet", "Fill the shortlist", "Google Sheets", "compare", "Add one row per candidate to the shortlist sheet: today's date, candidate, meets, missing, evidence, link, decision left empty. The recruiter decides."),
    ),
    make(
        "new_joiner", HR, "New joiner set-up",
        "When someone joins, prepares accounts, tasks and the welcome at the same time.",
        HOOK, ["Your HR form or system, sending to this workflow's address", "Google Workspace", "Jira", "Slack"],
        prompt("who", "Read the details", "trigger", "Take the new joiner's details over exactly.", "name personal_email role team manager start_date"),
        app("account", "Create the account", "Google Workspace", "who", "Create an account for the new joiner in their team's group. If one with this name exists, stop and say so. Never put a password in the result."),
        app("tasks", "Create the tasks", "Jira", "who", "Create one onboarding ticket for the manager with tasks: laptop, access for the role, first-week plan, buddy. Due by the start date."),
        prompt("welcome", "Write the welcome", "who", "Write a warm welcome email with the start date, the manager's name and what happens on the first day. Mark anything not given as [to fill in]."),
        {"id": "all", "name": "Put together", "type": "merge", "after": _after("account tasks welcome"), "config": {"how": "concat"}},
        sample='{"name": "Neha Shah", "personal_email": "neha@example.com", "role": "Designer", "team": "Product", "manager": "Arun", "start_date": "2026-02-02"}',
    ),
    # ------------------------------------------------------------------ IT
    make(
        "renewal_watch", IT, "Certificates and renewals watch",
        "Checks a list of certificates, domains and licences and opens a ticket before one runs out.",
        daily("07:30"), ["Google Sheets with columns name, kind, date, owner", "Jira"],
        app("read", "Read the list", "Google Sheets", "trigger", "Open the renewals sheet and return every row: name, kind, date (when it runs out, as YYYY-MM-DD), owner.", "name kind date owner"),
        code("left", "Count days left", "read", DAYS_LEFT),
        keep("soon", "Within 21 days", "left", ("days_left", "<=", 21), sort="days_left"),
        {"id": "new", "name": "Not reported before", "type": "dedup", "after": _after("soon"), "config": {"from": "previous", "path": "", "key": "name"}},
        split("any", "Expired already?", "new", "days_left", "<", 0),
        app("now", "Open urgent tickets", "Jira", "any:yes", "Open one high priority ticket per item: it has run out, since when, and its owner. Skip items that have an open ticket."),
        app("plan", "Open renewal tickets", "Jira", "any:no", "Open one ticket per item to renew it before its date, assigned to its owner. Skip items that have an open ticket."),
    ),
    make(
        "backup_check", IT, "Backup and job log check",
        "Reads last night's backup and sync results, finds failures and tells IT what to look at.",
        daily("07:00"), ["Where your job logs are, such as Google Drive or a database", "Slack"],
        app("read", "Read last night's logs", "Google Drive", "trigger", "Open last night's files in the job logs folder and return one row per job: job, status as written, finished, size, message.", "job status finished size message"),
        prompt("judge", "Judge each job", "read", "Did this job finish well? A job without a finish time, or much smaller than its message expects, didn't.", "ok:b problem", each=True),
        keep("bad", "Failures only", "judge", ("ok", "==", False)),
        split("any", "Anything failed?", "bad", "job", "not_empty"),
        app("tell", "Tell IT", "Slack", "any:yes", "Post in the IT channel which jobs failed last night, with the problem and the first thing to check for each."),
    ),
    make(
        "sheet_to_database", IT, "Sheet to database sync",
        "Copies new rows from a sheet into a database table, checks them first and marks the ones that can't go in.",
        every(60), ["Google Sheets or Excel", "PostgreSQL, MySQL or Supabase"],
        app("read", "Read new rows", "Google Sheets", "trigger", "Open the intake sheet and return the rows whose synced column is empty: row, name, email, amount.", "row:i name email amount:n"),
        code("check", "Check each row", "read", """
out = []
for r in prev["rows"]:
    problems = []
    if not str(r.get("name") or "").strip():
        problems.append("no name")
    if "@" not in str(r.get("email") or ""):
        problems.append("no valid email")
    if r.get("amount") is None or r["amount"] < 0:
        problems.append("no valid amount")
    out.append({**r, "ok": not problems, "problem": ", ".join(problems)})
out
"""),
        split("good", "Complete?", "check", "ok", "==", True),
        app("insert", "Insert the rows", "PostgreSQL", "good:yes", "Insert each row in the customers table; when the email is already there, update that record instead. Hand on each row with saved true or false.", "row:i email saved:b"),
        app("mark", "Mark as synced", "Google Sheets", "insert", "In the intake sheet, set synced to today's date for the rows with saved true, found by row number."),
        app("bad", "Mark the problems", "Google Sheets", "good:no", "In the intake sheet, write each row's problem in its problem column, found by row number. Leave synced empty."),
    ),
    # ------------------------------------------------------------------ Marketing
    make(
        "sheet_to_social", MARKETING, "Social posts from a content sheet",
        "Takes today's planned topic from a sheet, writes the post, publishes it after your OK and marks it published.",
        daily("10:00"), ["Google Sheets with columns date, topic, link, status", "LinkedIn"],
        app("read", "Read today's plan", "Google Sheets", "trigger", "Open the content sheet and return the rows dated today whose status is Planned: row, topic, link, audience.", "row:i topic link audience"),
        keep("one", "One post a day", "read", ("topic", "not_empty"), limit=1),
        prompt("write", "Write the post", "one", "Write a LinkedIn post of 80-150 words: a strong first line, one idea, plain words, the link at the end if there is one. No invented numbers.", "post", each=True),
        app("post", "Publish it", "LinkedIn", "write", "Publish this post on my page exactly as written and hand on its link.", "row:i link published:b"),
        app("mark", "Mark as published", "Google Sheets", "post", "In the content sheet, set status to Published and add the post's link, for rows with published true, found by row number."),
    ),
    make(
        "review_watch", MARKETING, "New review replies",
        "Collects new reviews, writes a reply to each and flags the bad ones for a person.",
        daily("11:00"), ["Google Business Profile or another review site"],
        app("read", "Read new reviews", "Google Business Profile", "trigger", "Return reviews from the last 7 days that have no reply: id, reviewer, rating (1-5), text.", "id reviewer rating:n text"),
        new_only("new", "Not seen before", "read", "id"),
        split("bad", "Three stars or less?", "new", "rating", "<=", 3),
        prompt("flag", "Flag for a person", "bad:yes", "List these reviews for the manager: reviewer, rating, the complaint in one line and a suggested answer."),
        prompt("write", "Write replies", "bad:no", "Write a short thank-you reply that mentions something this reviewer said.", "reply", each=True),
        app("post", "Post the replies", "Google Business Profile", "write", "Post each reply under its review, once, and list them."),
    ),
    make(
        "newsletter", MARKETING, "Weekly newsletter",
        "Gathers the week's news on your topics, writes the newsletter and prepares the campaign for your OK.",
        weekly(3, "09:00"), ["Web search", "Mailchimp or another newsletter tool"],
        agent("news", "Find the week's news", "trigger", "Find 6 to 8 news items from the last 7 days on the topics in the input, or on my industry when it is empty. Title, one-sentence summary and link for each, from the original source."),
        prompt("write", "Write the newsletter", "news", "Write a newsletter: a subject line, a two-sentence opening, then the four most useful items with why each matters and its link. Use only these items."),
        app("campaign", "Prepare the campaign", "Mailchimp", "write", "Create a draft campaign with this subject and text for my main list. Don't send or schedule it. Hand on its link."),
        sample="Topics: warehouse robotics, quick commerce in India",
    ),
    # ------------------------------------------------------------------ Operations
    make(
        "reorder_stock", OPERATIONS, "Low stock to purchase orders",
        "Works out what is running low, drafts an order per supplier and sends it after your OK.",
        weekdays("08:00"), ["Google Sheets, Shopify or your ERP for stock", "Gmail or WhatsApp Business"],
        app("read", "Read the stock", "Google Sheets", "trigger", "Open the stock sheet and return every product: sku, product, supplier, supplier_email, in_stock, on_order, sold_per_day, lead_days, cover_days.",
            "sku product supplier supplier_email in_stock:n on_order:n sold_per_day:n lead_days:n cover_days:n"),
        code("need", "Work out quantities", "read", REORDER),
        split("known", "Supplier known?", "need", "supplier_email", "not_empty"),
        app("send", "Send the orders", "Gmail", "known:yes", "Email each supplier one purchase order with all its products: SKU, product and order quantity, and ask for a delivery date. List what was ordered from whom."),
        prompt("ask", "List without supplier", "known:no", "List the products that need ordering but have no supplier email: SKU, product and quantity."),
    ),
    make(
        "order_updates", OPERATIONS, "Delivery updates to customers",
        "Checks open orders, tells customers about dispatch and delay, and hands problem orders to a person.",
        every(120), ["Shopify or another shop system", "WhatsApp Business"],
        app("read", "Read open orders", "Shopify", "trigger", "Return open orders changed in the last 3 hours: id, customer, phone with + and country code, state (dispatched, delayed or problem), detail, tracking.", "id customer phone state detail tracking"),
        code("key", "One key per change", "read", '[{**r, "key": str(r.get("id")) + " " + str(r.get("state"))} for r in prev["rows"]]'),
        {"id": "new", "name": "Not told before", "type": "dedup", "after": _after("key"), "config": {"from": "previous", "path": "", "key": "key"}},
        split("problem", "Problem order?", "new", "state", "==", "problem"),
        prompt("flag", "List problem orders", "problem:yes", "List these orders for the operations team: order, customer, what is wrong and what to do first."),
        prompt("write", "Write updates", "problem:no", "Write a one or two sentence update on this order with the tracking link if there is one. For a delay, say sorry and give the new date only if it is known.", "message", each=True),
        app("send", "Send updates", "WhatsApp Business", "write", "Send each customer the update once and list who was told what."),
    ),
    make(
        "patient_recall", OPERATIONS, "Clinic recall and check-up reminders",
        "Finds patients due for a check-up, invites them without health details and lists the ones to phone.",
        weekdays("10:00"), ["Google Sheets or your clinic system", "WhatsApp Business"],
        app("read", "Read who is due", "Google Sheets", "trigger", "Open the recall sheet and return the rows whose invited column is empty: row, name, phone with + and country code, date (when the check-up is due, as YYYY-MM-DD).", "row:i name phone date"),
        code("left", "Count days left", "read", DAYS_LEFT),
        keep("due", "Due within 14 days", "left", ("days_left", "<=", 14), sort="days_left", limit=40),
        code("numbers", "Check the numbers", "due", CHECK_NUMBERS),
        split("valid", "Number usable?", "numbers", "phone_ok", "==", True),
        app("send", "Send invitations", "WhatsApp Business", "valid:yes", "Invite each person once to book their check-up, with their name and the clinic's phone number. Never mention a condition, treatment or result. Hand on each row with sent true or false.", "row:i name sent:b"),
        app("mark", "Mark as invited", "Google Sheets", "send", "In the recall sheet, set invited to today's date for rows with sent true, found by row number."),
        prompt("call", "List for a call", "valid:no", "List these people for the front desk to phone about booking a check-up: name and due date."),
    ),
]
