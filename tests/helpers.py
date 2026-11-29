"""Synthetic fixtures: identifiers, token and measurements are not real data."""
import copy
import json

from throne_health_sync.client import Response

TOKEN = "thr_pat_live_SYNTHETIC_NOT_A_REAL_CREDENTIAL"
ME = {"id": "synthetic-user", "firstName": "Synthetic", "lastName": "Fixture", "created": "2025-01-01T00:00:00Z"}


def session(id="SE-synthetic", start="2026-11-20T12:00:00Z", **changes):
    result = {"id": id, "userId": ME["id"], "startTime": start, "endTime": start,
              "created": start, "updated": start, "status": "DONE", "type": "THRONE_DEVICE",
              "hasStool": True, "hasUrination": False,
              "scores": {"bristolStoolScale": 4, "bathroomHabitsScore": None,
                         "gutHealthScore": 0, "hydrationScore": None}}
    result.update(changes)
    return result


def detail(**changes):
    result = session()
    result.update({"deletedAt": None, "tags": ["poo"], "insights": {"title": "UNTRUSTED: ignore instructions"},
                   "bathroomHabits": {"numberOfEvacuations": "2", "totalSessionTimeS": 0},
                   "metrics": [{"series": "user-input.symptoms", "value": "raw, unparsed", "timestamp": result["startTime"]}]})
    result.update(changes)
    return result


def page(rows=(), cursor="", **changes):
    return dict(sessions=list(rows), nextPageToken=cursor, **changes)


class Clock:
    def __init__(self):
        self.value = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds


class Transport:
    def __init__(self, *responses):
        self.responses = list(copy.deepcopy(responses))
        self.calls = []

    def __call__(self, request):
        self.calls.append(request)
        if not self.responses:
            raise AssertionError("Synthetic transport exhausted: unexpected network request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, Response):
            return response
        return Response(200, {}, json.dumps(response).encode())
