"""Synthetic subprocess driver; NOT part of the installed package.

The CLI has no environment-driven transport override. Only this test driver
injects fixture responses and a fixed clock through Python dependency injection.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import ME, TOKEN, Clock, Transport, detail, page, session

from throne_health_sync.cli import main
from throne_health_sync.client import Client, Response
from throne_health_sync.validation import parse_time

scenario = sys.argv.pop(1)
responses = {
    "offline": [], "me": [ME], "sync": [ME, page([session()])],
    "empty": [ME, page()], "refresh": [ME, detail()],
    "failure": [ME, Response(401, {}, b"UNTRUSTED SECRET PROVIDER CONTENT")],
}[scenario]
clock = Clock()
transport = Transport(*responses)

def factory():
    return Client(TOKEN, transport=transport, sleep=clock.sleep, monotonic=clock.monotonic)

raise SystemExit(main(sys.argv[1:], client_factory=factory, now=lambda: parse_time("2026-11-28T18:00:00Z")))
