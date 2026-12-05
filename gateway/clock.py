"""Utilitas waktu. Semua timestamp disimpan sebagai ISO-8601 UTC dengan
lebar tetap (microsecond + Z) supaya bisa dibandingkan sebagai string di SQL.
"""
from datetime import datetime, timedelta, timezone

FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime(FMT)


def parse(text):
    return datetime.strptime(text, FMT).replace(tzinfo=timezone.utc)


def plus_hours(dt, hours):
    return dt + timedelta(hours=float(hours))
