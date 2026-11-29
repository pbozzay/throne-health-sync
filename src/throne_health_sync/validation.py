"""Strict temporal and provider schema validation, with no provider text errors."""
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from .errors import SafeError, invalid

TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", re.ASCII)
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,200}", re.ASCII)
SCORE_FIELDS = ("bristolStoolScale", "bathroomHabitsScore", "gutHealthScore", "hydrationScore")
SUMMARY_FIELDS = ("id", "userId", "startTime", "endTime", "created", "updated", "status", "type", "hasStool", "hasUrination", "scores")


def parse_time(value):
    if not isinstance(value, str) or not TIME_RE.fullmatch(value) or value.endswith("-00:00"):
        raise SafeError("invalid_time", "Expected RFC3339 with a known timezone and at most six fractional digits.")
    try:
        if value[-6:-5] in ("+", "-") and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
            raise ValueError
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except (ValueError, OverflowError):
        raise SafeError("invalid_time", "Invalid or unsupported RFC3339 timestamp.") from None


def stamp(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SafeError("invalid_time", "A timezone-aware datetime is required.")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def utc_now():
    return datetime.now(UTC)


@dataclass(frozen=True)
class Window:
    after: datetime | None
    before: datetime | None

    def __post_init__(self):
        for value in (self.after, self.before):
            if value is not None:
                stamp(value)
        if self.after is not None and self.before is not None and self.after >= self.before:
            raise SafeError("invalid_range", "start-after must be strictly earlier than start-before.")

    def contains(self, moment):
        return (self.after is None or moment > self.after) and (self.before is None or moment < self.before)

    def as_dict(self):
        return {"start_after": stamp(self.after) if self.after else None,
                "start_before": stamp(self.before) if self.before else None,
                "boundaries": "strictly_exclusive"}


def identifier(value):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise SafeError("invalid_id", "ID must contain only letters, digits, underscore or hyphen (1–200 characters).")
    return value


def bounded_int(value, low=1, high=3660):
    if type(value) is not int or not low <= value <= high:
        raise SafeError("invalid_argument", "Integer argument is outside the supported range.")
    return value


def numeric(value, low=None, high=None, integer=False):
    if value is None:
        return
    if type(value) not in ((int,) if integer else (int, float)):
        raise invalid()
    try:
        if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
            raise invalid()
    except OverflowError:
        raise invalid() from None


def profile(value):
    if not isinstance(value, dict):
        raise invalid()
    identifier(value.get("id"))
    parse_time(value.get("created"))
    for key in ("firstName", "lastName"):
        if not isinstance(value.get(key), str):
            raise invalid()
    return {key: value[key] for key in ("id", "firstName", "lastName", "created")}


def session_summary(value, account=None):
    if not isinstance(value, dict) or any(key not in value for key in SUMMARY_FIELDS):
        raise invalid()
    identifier(value["id"])
    identifier(value["userId"])
    if account is not None and value["userId"] != account:
        raise SafeError("account_mismatch", "Provider session belongs to a different account; cache unchanged.")
    dates = {key: parse_time(value[key]) for key in ("startTime", "endTime", "created", "updated")}
    if dates["endTime"] < dates["startTime"] or dates["updated"] < dates["created"]:
        raise invalid()
    if value["status"] != "DONE" or value["type"] not in ("THRONE_DEVICE", "APP_IMAGE", "MANUAL"):
        raise invalid()
    if type(value["hasStool"]) is not bool or type(value["hasUrination"]) is not bool or not isinstance(value["scores"], dict):
        raise invalid()
    scores = {key: value["scores"].get(key) for key in SCORE_FIELDS}
    numeric(scores["bristolStoolScale"], 1, 7, integer=True)
    numeric(scores["bathroomHabitsScore"], 1, 4, integer=True)
    numeric(scores["gutHealthScore"], 0, 100)
    numeric(scores["hydrationScore"])
    result = {key: value[key] for key in SUMMARY_FIELDS}
    result["scores"] = scores
    return result


def session_detail(value, account=None):
    result = session_summary(value, account)
    if value.get("deletedAt") is not None:
        raise invalid()
    for key in ("bathroomHabits", "insights"):
        if not isinstance(value.get(key), dict):
            raise invalid()
    if not isinstance(value.get("tags"), list) or not all(isinstance(tag, str) for tag in value["tags"]):
        raise invalid()
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in value["insights"].items()):
        raise invalid()
    habits = {}
    for key in ("activeEvacuationTimeS", "timeToFirstEvacuationS", "totalSessionTimeS", "wrapUpTimeS", "score", "numberOfEvacuations", "totalTpWads"):
        val = value["bathroomHabits"].get(key)
        if key in ("numberOfEvacuations", "totalTpWads"):
            if val is not None and (not isinstance(val, str) or not re.fullmatch(r"[0-9]{1,19}", val) or int(val) > 9223372036854775807):
                raise invalid()
        elif key == "score":
            numeric(val, 1, 4, integer=True)
        else:
            numeric(val, 0)
        habits[key] = val
    if not isinstance(value.get("metrics"), list):
        raise invalid()
    metrics = []
    for metric in value["metrics"]:
        if not isinstance(metric, dict) or not isinstance(metric.get("series"), str) or not isinstance(metric.get("value"), str):
            raise invalid()
        parse_time(metric.get("timestamp"))
        metrics.append({key: metric[key] for key in ("series", "value", "timestamp")})
    result.update(deletedAt=None, tags=value["tags"], insights=value["insights"], bathroomHabits=habits, metrics=metrics)
    return result
