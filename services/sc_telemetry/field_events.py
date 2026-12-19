"""Small data-only event language. No Python expressions, attribute access or arbitrary formatting."""

from __future__ import annotations

import math
import operator
import re
import time
from string import Formatter
from types import MappingProxyType

from services.sc_telemetry.events import BASELINE, BY_ID, EventSpec, TelemetryEvent
from services.sc_telemetry.normalize import normalize

BUDGET_S = 0.003
"""What the rules of one frame should take at most (a frame comes every 50 ms)."""
GROUPS = {"telemetry_" + group for group in ("combat", "flight", "ship_alerts", "survival", "body", "wallet")}
COMPARE = {"eq": operator.eq, "ne": operator.ne, "gt": operator.gt, "lt": operator.lt}
SAMPLE = normalize(
    {"vehicle": {"state": {"shields": {}, "flight": {}}}, "actor": {"state": {}}, "weapons": {}, "turret": {}}
)


def require(ok):
    if not ok:
        raise ValueError("invalid event package")


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def placeholders(text):
    require(isinstance(text, str) and 0 < len(text) <= 300 and text.isprintable())
    names = set()
    for _, key, fmt, conversion in Formatter().parse(text):
        if key is not None:
            require(key.isidentifier() and not fmt and not conversion)
            names.add(key)
    return names


def path(key, response):
    parts = key.split(".")
    require(0 < len(parts) <= 10 and all(p.isidentifier() for p in parts))
    value = SAMPLE
    for part in parts:
        if not isinstance(value, dict) or part not in value:
            break
        value = value[part]
    else:
        require(not isinstance(value, (list, dict)))
        return ("state", *parts)
    descriptor = response.DESCRIPTOR
    for part in parts:
        require(descriptor is not None and part in descriptor.fields_by_name)
        field = descriptor.fields_by_name[part]
        require(not field.is_repeated if hasattr(field, "is_repeated") else field.label != field.LABEL_REPEATED)
        descriptor = field.message_type
    require(descriptor is None)
    return ("raw", *parts)


def read(data, keys):
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


class FieldRule:
    def __init__(self, spec, response):
        require(
            set(spec)
            <= {"id", "group", "path", "trigger", "value", "rearm", "hold_s", "when", "text", "cooldown_s"}
        )
        self.id = spec["id"]
        require(re.fullmatch(r"field\.[a-z][a-z0-9_]{0,62}", self.id))
        self.group = spec["group"]
        require(self.group in GROUPS)
        self.text = spec["text"]
        self.fields = placeholders(self.text)
        require(self.fields <= {"value", "percent", "integer", "enum"})
        self.path = path(spec["path"], response)
        self.condition = spec.get("when")
        if self.condition is not None:
            require(set(self.condition) == {"path", "op", "value"} and self.condition["op"] in COMPARE)
            self.other = path(self.condition["path"], response)
            require(isinstance(self.condition["value"], (bool, str)) or number(self.condition["value"]))
        self.hold = spec.get("hold_s", 0)
        self.cooldown = spec["cooldown_s"]
        require(
            number(self.hold) and 0 <= self.hold <= 60 and number(self.cooldown) and 5 <= self.cooldown <= 86400
        )
        self.trigger = spec["trigger"]
        self.value = spec.get("value")
        if self.trigger in ("crosses_below", "crosses_above"):
            self.rearm = spec["rearm"]
            require(number(self.value) and number(self.rearm))
            require(self.rearm > self.value if self.trigger == "crosses_below" else self.rearm < self.value)
        else:
            require(
                self.trigger == "changes"
                or (self.trigger == "becomes" and (number(self.value) or isinstance(self.value, (bool, str))))
            )
        self.last = -math.inf
        self.reset()

    def reset(self):
        self.previous = self.since = None
        self.armed = False

    def update(self, data, now):
        v = read(data, self.path)
        if self.condition is not None:
            other = read(data, self.other)
            if other is None or not COMPARE[self.condition["op"]](other, self.condition["value"]):
                self.reset()
                return
        if v is None or not (number(v) or isinstance(v, (str, bool))):
            self.reset()
            return
        old, self.previous = self.previous, v
        if self.trigger == "changes":
            active = old != v or self.since is not None
        elif self.trigger == "becomes":
            active = v == self.value and (old != v or self.since is not None)
        else:
            if not number(v):
                self.reset()
                return
            below = self.trigger == "crosses_below"
            if v >= self.rearm if below else v <= self.rearm:
                self.armed = True
            active = self.armed and (v < self.value if below else v > self.value)
        if old is None or not active:
            self.since = None
            return
        if self.since is None or (self.trigger == "changes" and old != v):
            self.since = now
        if now - self.since < self.hold:
            return
        self.since, self.armed = None, False
        if now - self.last < self.cooldown:
            return
        self.last = now
        text = " ".join(str(v).split())[:100]
        values = {"value": text, "enum": text}
        if number(v):
            values.update(integer=round(v), percent=round(v * 100))
        if self.fields <= values.keys():
            return TelemetryEvent(
                self.id,
                self.group,
                self.text.format_map(values)[:300],
                now,
                MappingProxyType({"value": v}),
                self.cooldown,
            )


class EventData:
    def __init__(self, data, response):
        require(set(data) == set(BASELINE))
        for section in ("thresholds", "timing", "holds"):
            require(data[section].keys() == BASELINE[section].keys())
            for key, value in data[section].items():
                if section == "holds":
                    require(len(value) == 2 and all(number(v) and 0 <= v <= 60 for v in value))
                else:
                    limit = (
                        300
                        if key.endswith("BPM")
                        else 60
                        if section == "timing" or key == "countermeasure_bursts"
                        else 1
                    )
                    require(number(value) and 0 < value <= limit)
                    if type(BASELINE[section][key]) is int:
                        require(type(value) is int)
        require(data["thresholds"]["shields_low"] < data["thresholds"]["shields_rearm"])
        self.specs = {}
        for record in data["events"]:
            spec = EventSpec(**record)
            old = BY_ID[spec.id]
            require(spec.group in {"vehicle", "ship", "wallet", "on_foot"})
            require(placeholders(spec.text) <= placeholders(old.text))
            require(number(spec.cooldown_s) and 0 <= spec.cooldown_s <= 86400)
            self.specs[spec.id] = spec
        require(len(self.specs) == len(data["events"]) == len(BY_ID))
        require(isinstance(data["rules"], list) and len(data["rules"]) <= 100)
        self.rules = [FieldRule(rule, response) for rule in data["rules"]]
        require(len({rule.id for rule in self.rules}) == len(self.rules))
        self.config = data
        self.slow_frames = 0
        """Frames whose rules took longer than BUDGET_S. A field test reports it; nothing is skipped."""

    def evaluate(self, state, raw, now):
        """Every rule on every frame. A rule is a few comparisons, so 100 of them take far less than a frame; a
        time budget that skipped rules would drop events whenever the machine stalls (a GC pause, a busy CI runner),
        so overruns are only counted."""
        data = {"state": state, "raw": raw}
        started = time.perf_counter()
        events = []
        for rule in self.rules:
            try:
                event = rule.update(data, now)
                if event:
                    events.append(event)
            except (TypeError, ValueError, ArithmeticError):
                rule.reset()
        if time.perf_counter() - started > BUDGET_S:
            self.slow_frames += 1
        return events
