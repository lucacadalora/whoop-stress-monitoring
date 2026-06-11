# whoops — which meeting (and which coworker) spikes your heart rate?

**Website: [whoop.vantis.sh](https://whoop.vantis.sh)**

Correlates per-minute heart rate from your wearable with your work
calendar. For every meeting it computes how far your heart rate rose
above the surrounding baseline, then fits a ridge regression over
attendees to estimate each person's *marginal* effect on your heart
rate — the leaderboard from [the tweet](https://x.com/the2ndfloorguy).

```
MEETING STRESS   mean HR over surrounding baseline
   dbpm      z  elev  meeting          attendees
  +11.3   1.54  57%   daily standup    manager, ios_engg, engg_1, pm_growth
  ...

PER-PERSON   ranked by ridge marginal effect (bpm)
pm_growth     9   9.15   5.47  high   │████████   prime suspect
senior_dev    9  -7.52  -3.20  high  █│           calming
```

**Zero dependencies** — pure Python 3.10+ stdlib. No pip required.

## Quick start (no wearable account needed)

```bash
python3 -m whoops demo            # synthetic 14-day run, full pipeline
python3 -m whoops init            # write config.json, then edit it
python3 -m whoops providers       # see per-provider setup status
```

The demo plants hidden per-person stress weights, generates realistic HR
+ calendar data, runs the full analysis, and shows whether the model
recovered the planted ranking — so you can trust the math before
plugging in real data.

## How it works

1. **HR cache** — providers deliver per-minute heart rate into
   `data/hr_cache/<provider>/YYYY-MM-DD.json`. Finer-grained sources
   (1-sec Fitbit, 5-sec Apple workouts) are averaged into minute buckets.
2. **Meeting scoring** (`whoops/analysis/baseline.py`) — for each
   meeting: `dbpm` = mean HR during the meeting minus mean HR in the
   ±90 min around it (minutes inside *any* meeting are excluded from
   baselines, so back-to-back calls don't contaminate each other).
   `z` = dbpm in units of baseline standard deviation. `elev%` = share
   of meeting minutes above baseline mean + 0.5σ.
3. **Per-person attribution** (`whoops/analysis/ridge.py`) — meetings ×
   attendees binary design matrix, ridge regression with the lambda
   chosen by leave-one-out cross-validation. The `naive` column (mean
   dbpm of meetings attended) is shown for contrast: ridge separates
   *who you're with* from *which meetings they happen to sit in*.
4. **Outputs** — terminal report + `out/meeting_scores.csv`,
   `out/person_scores.csv`.

Caveats worth keeping in mind: this measures *correlation* in
observational data. People who only appear in inherently stressful
meetings (client escalations…) will score high regardless of their
personal effect; reliability (`rel`) and the naive-vs-ridge gap help
spot that. Coffee, deadlines, and sleep also move HR — more days of
data and varied meeting mixes make the estimates better.

## Calendar sources

Set `calendar.source` in `config.json`:

| source | what | setup |
|---|---|---|
| `json` | `calendar_events.json` — `[{title, start, end, attendees}]` (also accepts a raw Google API `events.list` dump) | none |
| `ics`  | exported `.ics` (Google Takeout, Outlook, Apple) — recurring events expanded (DAILY/WEEKLY RRULE, EXDATE, overrides) | none |
| `gcal` | Google Calendar API, live | GCP project + OAuth client (see `whoops/calendars/gcal.py`) |

Note: Outlook's bulk "Save Calendar" export usually **omits attendees**;
use Google Calendar export/API or per-invite .ics files when you need
attendee data.

Privacy: list yourself in `config.json` `"self"` (you're in every
meeting — no information), and map real emails to masked labels in
`"anonymize"` (like the tweet: "few info masked for obvious reasons").
Unmapped attendees fall back to their email local-part.

## Wearable providers

| provider | mode | per-minute HR? | notes |
|---|---|---|---|
| `whoop` | API sync | yes | see below — your next step |
| `fitbit` | API sync | yes (1-min intraday) | **legacy API dies Sept 2026** |
| `google` | API sync + Takeout import | yes | new Google Health API v4 (Pixel Watch/Fitbit go-forward path) |
| `garmin` | file import | ~1-min (wellness FIT), 1-sec (activity FIT), ~2-min (Connect JSON) | API blocked for plain HTTP since 03/2026; import is durable |
| `apple_health` | file import | yes (≈1–7 min resting, ~5 s workouts) | export.zip or Health Auto Export app |
| `synthetic` | demo | yes | planted ground truth |

### WHOOP (your device)

WHOOP's **official** developer API (developer.whoop.com) exposes
cycles/recovery/sleep/workout *aggregates* — confirmed (June 2026) to
have **no** continuous HR endpoint. The per-minute stream the WHOOP app
itself shows comes from an **internal** endpoint
(`metrics-service/v1/metrics/user/{id}?name=heart_rate&step=60`), which
this tool uses — that's the "reverse engineered" part of the tweet.

Per-minute HR setup (the path you want):

1. `python3 -m whoops init`
2. Put your WHOOP **email + password** into `config.json` under
   `providers.whoop` (`mode` is already `"unofficial"`).
3. `python3 -m whoops sync --provider whoop --from 2026-06-01 --to 2026-06-10`
   (logs in once, caches + auto-refreshes the token).
4. `python3 -m whoops score --from 2026-06-01 --to 2026-06-10 --calendar my.ics`

The token is cached so it never re-logs-in per request (repeated logins
can trip account lockout). 2FA accounts need the interactive Cognito
flow — see the `whoops/providers/whoop.py` docstring.

Optional official OAuth (aggregates only, ToS-compliant): create an app
at <https://developer-dashboard.whoop.com>, put `client_id`/`secret`
into config, `python3 -m whoops auth whoop`. It won't give per-minute HR.

> The internal API is unsupported and using it is against WHOOP's terms;
> endpoints can change without notice. Use it on your own account only.

### Fitbit

Register a **"Personal"**-type app at <https://dev.fitbit.com/apps>
(Personal = automatic intraday access to your own data), put
`client_id` in config, then `auth fitbit` + `sync`. Heads-up: Google
turns this API down in **September 2026**; the `google` provider is the
successor and reads the same data.

### Google (Pixel Watch / Fitbit, post-2026 path)

New Google Health API (launched 2026-03): GCP project → enable "Google
Health API" → OAuth desktop client → **publish the consent screen**
("Testing" mode = refresh tokens die weekly) → `auth google` → `sync`.
For years of history, do one Google Takeout export and
`import --provider google --file takeout.zip` instead of hammering the
API.

### Garmin

No API needed:
- watch over USB → copy `GARMIN/Monitor/*.FIT` → `import --provider garmin --file <dir>` (~1-min all-day HR)
- connect.garmin.com per-activity "Export Original" zip (1-sec HR)
- full history: garmin.com account "Export Your Data" → DI_CONNECT zip

### Apple Watch

- Health app → profile → "Export All Health Data" → `import --provider
  apple_health --file export.zip` (full multi-year history, GB-scale
  files are streamed)
- continuous: the **Health Auto Export** iOS app pushing JSON
  (heart_rate, grouped by minutes) to a folder/endpoint you control,
  then import the JSON files.

## Commands

```
python3 -m whoops init                         write default config.json
python3 -m whoops demo [--days N] [--seed S]   synthetic end-to-end run
python3 -m whoops providers                    setup status
python3 -m whoops auth <whoop|fitbit|google|gcal>
python3 -m whoops sync --provider P --from D --to D
python3 -m whoops import --provider P --file PATH
python3 -m whoops score --from D --to D [--provider P] [--calendar PATH]
                        [--out DIR] [--no-color]
```

## Development

```bash
python3 -m unittest discover -s tests    # 60+ tests, stdlib only
```

Layout: `whoops/analysis/` (baseline scoring, ridge+LOOCV),
`whoops/providers/` (one adapter per wearable + HR cache),
`whoops/calendars/` (json/ics/gcal), `whoops/report/` (ANSI + CSV).

`config.json` and `.tokens.json` hold secrets and are gitignored.
