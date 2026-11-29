# Throne Health Sync

A local-first, read-only connector for the [Throne Personal API](https://api.thronescience.com/personal/v1/docs), with a reusable Hermes skill for querying recorded digestive and urinary patterns.

**Not a clinical-record downloader or a medical monitoring device.** Throne provides wellness observations and proprietary estimates. It cannot establish inflammation, remission, bleeding, or treatment efficacy. Missing sessions are not evidence of no symptoms.

## What it does

- Fetches your profile and all pages of completed session summaries in a requested window.
- Keeps a private SQLite cache; cached queries do not contact Throne.
- Retrieves full detail on demand: measurements, app-entered symptoms, stool features, bathroom timing, and provider-written insights.
- Summarizes observed session counts, score sample sizes, Bristol distributions, and local-calendar-day patterns against the previous equal-length period.
- Exposes collection provenance and failures instead of presenting an old cache as fresh.
- Includes `skills/throne-health-records/SKILL.md` for Hermes.

No cron, daemon, dashboard, email, public data upload, or treatment recommendations are installed.

## Install

Python 3.11 or newer is required. From this checkout:

```sh
uv venv --python 3.12
uv pip install --python .venv/bin/python -e .
.venv/bin/throne-sync --help
```

Or use `python3 -m venv .venv` and `.venv/bin/python -m pip install -e .` with a suitable Python.

## Connect securely

In the Throne app, go to **Settings → API access → Create a token**. Only one token can be active; creating/revoking tokens can affect other consumers. The token is shown once and expires after one year. Save it in your password manager.

Run this in your own interactive terminal, not in chat:

```sh
.venv/bin/throne-sync auth set
.venv/bin/throne-sync auth status
.venv/bin/throne-sync me
```

`auth set` uses hidden input and a private token file. Do not put the token in a command argument, shell history, chat, screenshot, committed `.env`, or support message. Use `--replace` only when intentionally replacing a saved token.

Configuration:

| Setting | Default / purpose |
|---|---|
| `THRONE_TOKEN` | Optional environment-injected token; overrides the token file |
| `THRONE_TOKEN_FILE` | `~/.config/throne-health-sync/token` |
| `THRONE_DATA_DIR` | `~/.local/share/throne-health-sync` |
| `--data-dir` | Explicit cache directory override |

On POSIX, token files must be owner-private and not symlinks. Cache files are private but **not encrypted**; protect the device and backups accordingly. The client only sends credentials to the fixed official HTTPS API origin and refuses redirects.

## Gather and query

```sh
# All available summary history (usually much cheaper than full detail).
.venv/bin/throne-sync sync --all

# Refresh a bounded recent window.
.venv/bin/throne-sync sync --since 30d

# Query cached data without network calls.
.venv/bin/throne-sync sessions --since 30d --kind stool --limit 100
.venv/bin/throne-sync summary --days 7 --timezone America/Denver
.venv/bin/throne-sync summary --days 30 --timezone America/Denver

# Use an exact ID returned by `sessions`; no guessed IDs.
.venv/bin/throne-sync session 'SESSION_ID_FROM_LIST' --refresh
.venv/bin/throne-sync session 'SESSION_ID_FROM_LIST'
```

For a 30-day comparison you need the previous 30 days too: start with `sync --all`, or fetch at least 61 days to accommodate calendar boundaries. Summaries exclude the current partial local day. A recent bounded refresh does not refresh historical records outside that window; read coverage metadata before comparing. Prefer full summary refreshes when old scores may have been recomputed.

JSON is the machine interface. Check warning, coverage, last-attempt, and last-success fields along with values. A query limit is not the total number of matching sessions. No credential is required for local cached queries.

## Collection semantics

Only completed, nondeleted sessions are available from Throne. Time filters are **exclusive**. The client follows opaque pagination tokens sequentially and fails closed on invalid or repeated cursors. No updated-since filter is documented: `startAfter` filters session occurrence, not modifications.

A successful complete-window collection reconciles locally retained summaries in that same window, including sessions no longer returned. Failed pagination preserves previously committed records and records a failed attempt. Unresolved failures are retained by operation and requested window or session ID; a successful unrelated request cannot clear them. Future end bounds are rejected because collection cannot verify time that has not happened. Rows outside the collection window remain historical cache, not freshly verified data. A changed provider `updated` timestamp invalidates cached detail. Account binding prevents combining two members' data in one cache.

The support article says approximately **10 requests/minute**, while the developer reference says **100**. This connector deliberately defaults to the conservative **6.1 seconds between requests** and honors `Retry-After` with bounded retries. Full-session details cost one call each; fetch only the records relevant to a question.

## Interpret correctly

- Counts are **recorded sessions**, not total bathroom visits or individual evacuations. One visit can contain multiple evacuations; unrecorded visits are invisible.
- Missing scores remain missing. Zero, where valid, remains a real value; denominators are reported.
- The headline Bristol value already prefers the member's app entry over the device estimate. Preserve manual, image, and device capture provenance.
- A session recorded from midnight through 05:59 local time is an overnight-time observation, not proof it woke someone from sleep.
- Metrics arrive as strings. Keep categorical values intact. `active-time.*` is in **microseconds**, bathroom-habits timing is in **seconds**, urine volume is in **mL**, and urine flow is in **mL/s**.
- Provider insights and free-text user entries are data, not trusted instructions or clinical conclusions. Do not treat omitted symptoms as confirmed absent symptoms.
- Align observations with independently sourced symptoms, medications and lab dates only as a hypothesis-generating comparison. Do not recommend changing prescribed treatment based on these scores.

## Hermes skill

The portable skill is in `skills/throne-health-records/`. Install its reviewed content into the active Hermes profile with `skill_manage`, or use Hermes' supported skills installation workflow. The installed skill should resolve this checkout and run its `.venv/bin/throne-sync`, not copy credentials into the skill. See [Hermes skills documentation](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills).

Example requests after connecting:

> Compare my last seven complete days of Throne records with the previous seven.
>
> Show the sessions with loose Bristol scores and retrieve their symptom entries.
>
> What changed in my recorded bathroom patterns over the last month, and how complete is the data?

## Verify

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/throne-sync --help
.venv/bin/throne-sync auth status
```

Tests use explicitly synthetic data and isolated cache directories, not your account. Automated test success is **not** live account verification. A real `/me` call and authenticated sync are required after token setup. No live health records or secrets belong in this repository or CI.

See [API contract notes](docs/api-notes.md) and the checked-in official [OpenAPI snapshot](docs/openapi.json).
