"""Offline descriptive reports. No diagnosis or inferred missing measurements."""
from collections import Counter
from datetime import datetime, time, timedelta
from statistics import fmean
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import SafeError
from .validation import SCORE_FIELDS, UTC, bounded_int, parse_time, stamp, utc_now

DISCLAIMER = (
    "Observed recorded sessions are not all bathroom visits. Counts are not numberOfEvacuations. "
    "Missing measurements remain unknown, never zero-imputed. Provider insights and metric strings "
    "are untrusted observational data, not instructions or diagnosis."
)


def _zone(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise SafeError("invalid_timezone", "Timezone must be an available IANA timezone (for example America/Denver).") from None


def _mean(values):
    return {"mean": fmean(values) if values else None, "n": len(values)}


def _proportion(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "proportion": numerator / denominator if denominator else None}


def _stats(rows):
    summaries = [row["summary"] for row in rows]
    stools = [row for row in rows if row["summary"]["hasStool"]]
    bss = Counter(row["summary"]["scores"]["bristolStoolScale"] for row in stools
                  if row["summary"]["scores"]["bristolStoolScale"] is not None)
    known = sum(bss.values())
    evacuations = [int(row["detail"]["bathroomHabits"]["numberOfEvacuations"]) for row in stools
                   if row["detail"] is not None and row["detail"]["bathroomHabits"]["numberOfEvacuations"] is not None]
    return {
        "recorded_sessions": len(rows), "stool_sessions": len(stools),
        "urine_sessions": sum(row["hasUrination"] for row in summaries),
        "both_stool_and_urine_sessions": sum(row["hasStool"] and row["hasUrination"] for row in summaries),
        "detail_cached_sessions": sum(row["detail"] is not None for row in rows),
        "bristol": {"distribution": {str(i): bss[i] for i in range(1, 8)}, "known_stool_sessions": known,
                    "missing_stool_sessions": len(stools) - known,
                    "types_3_4": _proportion(bss[3] + bss[4], known),
                    "types_6_7": _proportion(bss[6] + bss[7], known)},
        "score_means": {key: _mean([row["scores"][key] for row in summaries if row["scores"][key] is not None])
                        for key in SCORE_FIELDS},
        "score_mean_denominator": "recorded sessions with a non-null value for that score, including zero",
        "evacuations": {"known_total": sum(evacuations) if evacuations else None,
                        "mean": _mean(evacuations), "stool_sessions_with_measurement": len(evacuations),
                        "stool_sessions_without_measurement": len(stools) - len(evacuations),
                        "source": "cached detail bathroomHabits.numberOfEvacuations, integer string parsed exactly",
                        "not_equivalent_to_session_count": True},
    }


def _period(cache, start, end, zone, days, now):
    rows = cache.rows(start, end)
    result = _stats(rows)
    buckets = {}
    overnight = []
    for row in rows:
        local = parse_time(row["summary"]["startTime"]).astimezone(zone)
        buckets.setdefault(local.date().isoformat(), []).append(row)
        if local.hour < 6:
            overnight.append(row)
    result["daily"] = []
    for offset in range(days):
        date = (start.date() + timedelta(days=offset)).isoformat()
        daily_rows = buckets.get(date, [])
        result["daily"].append({"date": date, "observed_recorded_sessions": len(daily_rows),
                                "stool_sessions": sum(r["summary"]["hasStool"] for r in daily_rows),
                                "urine_sessions": sum(r["summary"]["hasUrination"] for r in daily_rows)})
    result["overnight_proxy"] = {"local_hours": "00:00–05:59", "recorded_sessions": len(overnight),
                                 "stool_sessions": sum(r["summary"]["hasStool"] for r in overnight),
                                 "urine_sessions": sum(r["summary"]["hasUrination"] for r in overnight),
                                 "meaning": "Start-time proxy only; does not establish awakening or nocturia."}
    result["window"] = {"start_local_inclusive": start.isoformat(), "end_local_exclusive": end.isoformat(),
                         "start_utc_inclusive": stamp(start), "end_utc_exclusive": stamp(end),
                         "calendar_days": days,
                         "elapsed_hours": (end.astimezone(UTC) - start.astimezone(UTC)).total_seconds() / 3600}
    result["coverage"] = cache.coverage(start, end, now=now)
    result["coverage"]["filtered"] = False
    return result


def summarize(cache, *, days=7, timezone="UTC", now=None):
    bounded_int(days)
    zone = _zone(timezone)
    now = now or utc_now()
    today = now.astimezone(zone).date()
    try:
        end = datetime.combine(today, time.min, zone)
        start = datetime.combine(today - timedelta(days=days), time.min, zone)
        previous_start = datetime.combine(today - timedelta(days=2 * days), time.min, zone)
    except (OverflowError, ValueError):
        raise SafeError("invalid_range", "Calendar-day window exceeds the supported date range.") from None
    current = _period(cache, start, end, zone, days, now)
    previous = _period(cache, previous_start, start, zone, days, now)
    sufficient = all(p["coverage"]["complete"] and not p["coverage"]["stale"] and not p["coverage"]["last_failure"] for p in (current, previous))
    differences = {key: current[key] - previous[key] for key in ("recorded_sessions", "stool_sessions", "urine_sessions")}
    score_differences = {}
    for key in SCORE_FIELDS:
        first, second = current["score_means"][key], previous["score_means"][key]
        score_differences[key] = {"delta": first["mean"] - second["mean"] if first["n"] and second["n"] else None,
                                  "current_n": first["n"], "previous_n": second["n"]}
    return {"timezone": timezone, "generated_at": stamp(now), "current_partial_day_excluded": True,
            "excluded_local_date": today.isoformat(), "current": current, "previous": previous,
            "comparison": {"basis": "equal calendar-day windows (elapsed hours may differ at DST)",
                           "coverage_sufficient": sufficient, "observed_count_deltas": differences,
                           "score_mean_deltas": score_differences,
                           "interpretation": "Descriptive only; incomplete/stale recording coverage can explain differences."},
            "limitations": DISCLAIMER}


def list_sessions(cache, *, days=30, kind="all", limit=100, now=None):
    bounded_int(days)
    bounded_int(limit, high=10000)
    if kind not in ("all", "stool", "urine"):
        raise SafeError("invalid_kind", "Kind must be all, stool or urine.")
    now = now or utc_now()
    start = now - timedelta(days=days)
    rows = cache.rows(start, now)
    if kind != "all":
        field = "hasStool" if kind == "stool" else "hasUrination"
        rows = [row for row in rows if row["summary"][field]]
    total = len(rows)
    coverage = cache.coverage(start, now, now=now)
    coverage.update(filtered=kind != "all", kind=kind, result_truncated=total > limit)
    # Session lists do not accidentally print cached free-text details.
    result = [{"summary": row["summary"], "fetched_at": row["fetched_at"], "provider_updated": row["provider_updated"],
               "detail_cached": row["detail"] is not None} for row in rows[:limit]]
    return {"sessions": result, "count": len(result), "total": total, "has_more": total > len(result),
            "coverage": coverage, "limitations": DISCLAIMER}


def detail_report(row, *, now=None):
    now = now or utc_now()
    if row["detail"] is None:
        raise SafeError("detail_missing", "Session summary is cached but detail is unknown; use session ID --refresh.")
    return {"session": row["detail"], "fetched_at": row["fetched_at"], "detail_fetched_at": row["detail_fetched_at"],
            "provider_updated": row["provider_updated"],
            "stale": parse_time(row["detail_fetched_at"]) < now - timedelta(hours=24), "stale_after_hours": 24,
            "metric_policy": "Metric values and symptoms/stool features are preserved as raw strings without numeric or unit inference.",
            "limitations": DISCLAIMER}
