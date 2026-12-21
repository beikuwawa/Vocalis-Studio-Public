"""Opt-in per-request measurements, with no resource cache or ML imports.

Inclusive spans contain their children. Exclusive seconds subtract only direct
children, so callers must not sum overlapping inclusive rows. Hash bytes count
the actual reads in storage.file_hash, not file sizes or physical disk traffic.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import os
import time

_current = ContextVar("voicewt_runtime_measurement", default=None)


def current():
    return _current.get()


class Measurement:
    def __init__(self, identity=None):
        self.identity = dict(identity or {})
        self.started = time.perf_counter()
        self.rows = []
        self.stack = []
        self.counters = {}
        self.hashes = {}

    @contextmanager
    def span(self, name):
        row = {"id": len(self.rows), "name": name,
               "parent": self.stack[-1]["id"] if self.stack else None,
               "start_seconds": time.perf_counter() - self.started,
               "inclusive_seconds": 0.0, "exclusive_seconds": 0.0,
               "outcome": "ok", "_children": 0.0}
        self.rows.append(row)
        self.stack.append(row)
        start = time.perf_counter()
        try:
            yield
        except BaseException as exc:
            row["outcome"] = type(exc).__name__
            raise
        finally:
            elapsed = time.perf_counter() - start
            self.stack.pop()
            row["inclusive_seconds"] = elapsed
            row["exclusive_seconds"] = max(0., elapsed - row.pop("_children"))
            if self.stack:
                self.stack[-1]["_children"] += elapsed

    def count(self, name, value=1):
        self.counters[name] = self.counters.get(name, 0) + value

    def hash_read(self, size, calls, seconds, failed=False):
        scope = "/".join(row["name"] for row in self.stack) or "unscoped"
        row = self.hashes.setdefault(scope, {"hash_calls": 0, "read_calls": 0,
                                           "bytes_read": 0, "seconds": 0., "failures": 0})
        row["hash_calls"] += 1
        row["read_calls"] += calls
        row["bytes_read"] += size
        row["seconds"] += seconds
        row["failures"] += int(failed)

    def report(self):
        return {"schema_version": 1, "measurement_version": "runtime-spans-1",
                "identity": self.identity, "elapsed_seconds": time.perf_counter() - self.started,
                "spans": [dict(row) for row in self.rows], "counters": dict(self.counters),
                "hash_reads": {name: dict(row) for name, row in self.hashes.items()},
                "notes": ["inclusive times overlap; exclusive removes direct child spans",
                          "SHA bytes/read calls are application reads, not physical disk traffic",
                          "diagnostics do not skip, reuse or mutate validation results"]}


@contextmanager
def recording(identity=None):
    measurement = Measurement(identity)
    token = _current.set(measurement)
    try:
        yield measurement
    finally:
        _current.reset(token)


@contextmanager
def span(name):
    measurement = current()
    if measurement is None:
        yield
    else:
        with measurement.span(name):
            yield


def count(name, value=1):
    measurement = current()
    if measurement is not None:
        measurement.count(name, value)


def timed(name):
    def decorate(function):
        @wraps(function)
        def measured(*args, **kwargs):
            if current() is None:
                return function(*args, **kwargs)
            with span(name):
                return function(*args, **kwargs)
        return measured
    return decorate


def enabled():
    return os.environ.get("VOICEWT_RUNTIME_DIAGNOSTICS") == "1"
