"""Lightweight in-process metrics for edge deployment monitoring.

Exposes counters and gauges in Prometheus text exposition format via
``GET /metrics``. Designed for single-process edge gateways where a full
Prometheus client library would be overkill; metrics are thread-safe and
reset on process restart.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import Any


class Metrics:
    """Thread-safe metrics registry for the Shu edge gateway."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, float] = defaultdict(float)
        self._gauges: dict[str, float] = {}
        self._histograms: dict[str, list[float]] = defaultdict(list)
        self._start_time = time.monotonic()

    # -- counters ---------------------------------------------------------

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        """Increment a counter."""
        key = self._key(name, labels)
        with self._lock:
            self._counters[key] += value

    def counter(self, name: str, **labels: str) -> float:
        """Read a counter value (for tests)."""
        key = self._key(name, labels)
        with self._lock:
            return self._counters.get(key, 0.0)

    # -- gauges -----------------------------------------------------------

    def set_gauge(self, name: str, value: float, **labels: str) -> None:
        """Set a gauge to an absolute value."""
        key = self._key(name, labels)
        with self._lock:
            self._gauges[key] = value

    def gauge(self, name: str, **labels: str) -> float:
        """Read a gauge value (for tests)."""
        key = self._key(name, labels)
        with self._lock:
            return self._gauges.get(key, 0.0)

    # -- histograms -------------------------------------------------------

    def observe(self, name: str, value: float, **labels: str) -> None:
        """Record a value in a histogram (stored as raw samples)."""
        key = self._key(name, labels)
        with self._lock:
            self._histograms[key].append(value)
            # Keep memory bounded: retain only the last 1000 samples
            if len(self._histograms[key]) > 1000:
                self._histograms[key] = self._histograms[key][-1000:]

    # -- exposition -------------------------------------------------------

    def render(self) -> str:
        """Render metrics in Prometheus text exposition format."""
        lines: list[str] = []
        with self._lock:
            for key, value in sorted(self._counters.items()):
                name, labels = self._parse_key(key)
                lines.append(f"{name}{labels} {value}")
            for key, value in sorted(self._gauges.items()):
                name, labels = self._parse_key(key)
                lines.append(f"{name}{labels} {value}")
            for key, samples in sorted(self._histograms.items()):
                if not samples:
                    continue
                name, labels = self._parse_key(key)
                count = len(samples)
                total = sum(samples)
                lines.append(f"{name}_count{labels} {count}")
                lines.append(f"{name}_sum{labels} {total}")
                # Simple quantiles from sorted samples
                sorted_samples = sorted(samples)
                for q in (0.5, 0.9, 0.99):
                    idx = min(int(q * count), count - 1)
                    lines.append(
                        f'{name}{{quantile="{q}"{self._labels_suffix(labels)}}} '
                        f"{sorted_samples[idx]}"
                    )
        uptime = time.monotonic() - self._start_time
        lines.append(f"xuanji_uptime_seconds {uptime}")
        return "\n".join(lines) + "\n"

    # -- internals --------------------------------------------------------

    @staticmethod
    def _key(name: str, labels: dict[str, str]) -> str:
        if not labels:
            return name
        label_str = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
        return f"{name}{{{label_str}}}"

    @staticmethod
    def _parse_key(key: str) -> tuple[str, str]:
        if "{" not in key:
            return key, ""
        name, rest = key.split("{", 1)
        return name, "{" + rest

    @staticmethod
    def _labels_suffix(labels: str) -> str:
        if not labels:
            return ""
        # labels is like '{a="b"}' — strip braces and add comma prefix
        inner = labels[1:-1]
        return "," + inner if inner else ""


# Global registry used by the Shu application
metrics = Metrics()
