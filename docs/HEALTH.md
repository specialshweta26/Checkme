# Health data from a phone or tracker

Agents can read the user's steps, sleep, weight, heart rate and workouts, and follow health goals from them.

## Why the phone sends it

Apple Health has no server API: only an app on the iPhone can read it (HealthKit). Until Lumio has an iPhone app, the phone sends
the data itself, with Apple's Shortcuts (free) or an export app such as Health Auto Export. Most trackers and watches can save
to Apple Health, so one link covers them. Fitbit and Google data come through the Google Health connector on the Connectors page.
Strava isn't offered: its terms don't allow AI use of its data.

## The link

- `POST /api/health-data/link` makes a key, shown once. Only its hash is stored (`health_links`). A new key replaces the old one.
- The phone sends to `POST /api/health-hooks` with `Authorization: Bearer <key>` (or `X-Lumio-Key`). The key never goes in the address.
- A key can add readings to its owner's data and nothing else. Limits: 12 MB and 20,000 readings a message, 120 messages an hour.
- `GET /api/health-data?days=14` is what the page shows. `DELETE /api/health-data/link?erase=true` unlinks and deletes the data.

## What can be sent (`app/health/parse.py`)

- **Health Auto Export:** `{"data": {"metrics": [{"name", "units", "data": [...]}], "workouts": [...]}}`
- **A list:** `{"samples": [{"metric": "weight", "value": 80.2, "unit": "kg", "at": "2026-12-28T07:00:00+05:30"}]}`
- **Names and numbers for a day:** `{"steps": 8123, "weight": "80.2 kg", "date": "2026-12-28"}`; without a date it is today.

There is no list of known measures. A measure keeps the name the phone gave it, and the model reads names by meaning. Sending the
same reading again updates it, so a shortcut may run as often as it likes.

## Reading it

- `health_samples` keeps about two years. A day's figure is the total when the unit adds up (steps, km, hours) and the average when it is
  a level (kg, bpm, %). When a day has several readings, its low, high, last, total and average are given too.
- **Agent tool:** `health_read(days, measures)`: first what there is, then a measure day by day.
- **Goals:** a goal whose user agreed (`uses_health`) has the last seven days in its check-ins.

## Privacy

Per user, like everything else. The figures are not added to memory: in a chat where `health_read` ran, or
where a goal that follows health data checks in, memory learns only from what the user says, not from the reply, and the turn is not kept as an
episode or sent to Memoryx (`app/agent/memory_extract.py`). The tables have a `user_id`, so the data
download and account deletion cover them.
