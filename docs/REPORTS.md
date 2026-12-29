# Business reports and slide decks

`create_report` turns an analysis into a slide deck (.pptx), a report (PDF and a web page that reads well on a phone), or both.

**The agent thinks, Lumio designs.** The agent reads the data, works out what changed, why and what to do, and writes a *brief*: a list of pages (summary, kpis, chart, table, drivers, cards, matrix, recommendations, risks, roadmap, decisions, appendix). `app/reports` draws it, so every file has the same grid, type, chart styling and spacing.

| Part | What it does |
|---|---|
| `brief.py` | The format and its checks. A decision report needs a summary, at least two pages of evidence with sources and a reading of them, a chart, recommendations and risks. |
| `figures.py`, `theme.py`, `measure.py` | Shared by both outputs: axes, labels, waterfall steps, colours (checked for colour blindness), and how much room text takes. |
| `deck.py` | Native PowerPoint charts and tables people can edit. Text is measured; what can't fit is sent back to the agent to shorten. |
| `document.py` | The report page with SVG charts, and the PDF (WeasyPrint, in its own process, no network). Without WeasyPrint only the page is attached. |
| `service.py` | The tool: checks the brief, checks its figures against the data read this turn (`agent/fact_check.py`), stores the files. |

**What is sent back.** A brief that breaks a rule, text that doesn't fit, or a figure that isn't in the data comes back as `fix`, and nothing is attached until it is corrected. A figure the agent keeps is named in its reply.

**A second reading.** Before a decision report is attached, a model reads the draft once as a senior partner would (made-up scores in charts, trends with only two points, titles the page doesn't support, contradictions, vague actions) and its points come back as `fix` too.

**Corrections.** `create_report` keeps the last brief, so a correction sends only the changed pages (`replace`), not all of them again.

**Searching.** The agent runs at most `SEARCH_PER_STEP` (8) searches at once and `SEARCH_PER_TURN` (30) in one reply.

**Preview.** Browsers can't show slides, so a deck's preview in the chat is the same content as a page.

**When a report is offered.** After an answer, the model says whether the question was analytical, and a small model checks that by meaning (`followups.worth_a_report`). There is no rule on words or tables. "Report" and "Slides" under an answer, and the same two in the + menu, start a new analysis in the chat; they don't reformat the answer.

`create_presentation` (a drawing script) stays for decks whose look is the point. `write_analytics_report` stays for a page of sortable tables.
