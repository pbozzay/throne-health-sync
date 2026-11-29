# API contract and evidence

Sources retrieved 2026-11-29 UTC:

- [Official support guide](https://support.thronescience.com/en/articles/17680564-how-to-use-the-throne-api)
- [Official developer reference](https://api.thronescience.com/personal/v1/docs)
- `openapi.json` is the JSON embedded in the reference page's `script#spec`, not an inferred schema.

The unauthenticated `GET /personal/v1/me` probe returned HTTP 401 with `UNAUTHENTICATED`. This confirms reachability and the authentication boundary only, not account authorization or live data retrieval.

## Scope

Base URL: `https://api.thronescience.com/personal/v1`.

| Method/path | Result |
|---|---|
| GET `/me` | Token owner's profile |
| GET `/me/sessions` | Completed-session summaries, newest first |
| GET `/me/sessions/{sessionId}` | One session including insights and measurements |

No mutation, image download, webhook, clinical lab, PDF/document or updated-since endpoint is documented. Never invent one.

`startAfter` and `startBefore` exclude their boundaries. `pageSize` is 1–200, default 50. Pass `nextPageToken` back unchanged as `pageToken`; empty indicates the end. A rejected cursor means restart the window, not skip the page or claim completion. Timestamps are RFC 3339 UTC. Session `updated` can change after rescoring.

## Rate discrepancy

The support article specifies about 10 requests/minute. The developer OpenAPI description specifies about 100. Keep the safer 6.1-second request interval until the provider resolves this discrepancy; respect 429 Retry-After. Sequential retrieval is appropriate either way. Pacing is per client process; do not run parallel collectors against one token.

## Data cautions

The headline Bristol score uses the app-entered value in preference to a device estimate. Null is not zero. `MANUAL`, `APP_IMAGE`, and `THRONE_DEVICE` describe capture, not equivalent measurement quality. Preserve both occurrence time and fetch/update provenance.

Metric values are strings, including numeric values. Do not infer units for unknown series. In particular, stool size/volume fields can be categories, and urine color is hex. Explicit app symptoms/stool features are distinct from model-generated text. Their absence is unknown, not a negative finding.

A local cache cannot prove deleted-session status outside a successfully refreshed window. A complete API window also cannot prove every real-world bathroom visit was captured. No disease activity or remission inference follows from a low symptom count or favorable wellness score.

## Privacy

The API token is read-only but exposes sensitive personal information. Store outside version control with mode 0600; do not output it. Local caches are private, unencrypted health data. Do not include them in bug reports, GitHub Actions artifacts, snapshots or screenshots. A private source repo is still not a health-data backup.
