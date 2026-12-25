"""Assemble one request from its spans and measure local work versus downstream wait."""

from __future__ import annotations

CLIENT = 3


def analyze(trace_id: str, spans: list[dict]) -> dict:
    usable = []
    rejected = []
    for span in spans:
        problem = _problem(span)
        if problem:
            rejected.append({"span_id": span.get("span_id"), "reason": problem})
        else:
            usable.append(span)
    if not usable:
        return {
            "trace_id": trace_id,
            "status": "incomplete",
            "reason": "no usable spans",
            "spans": [],
            "rejected": rejected,
            "critical_path": [],
        }

    by_id = {span["span_id"]: span for span in usable}
    children: dict[str, list[dict]] = {span["span_id"]: [] for span in usable}
    roots = []
    missing_parents = []
    for span in usable:
        parent_id = span.get("parent_span_id") or ""
        if parent_id and parent_id in by_id:
            children[parent_id].append(span)
        else:
            roots.append(span)
            if parent_id and parent_id != "0" * 16:
                missing_parents.append(span["span_id"])

    analysed = [_measure(span, children[span["span_id"]]) for span in usable]
    measured = {item["span_id"]: item for item in analysed}
    critical = _critical_path(roots, children, measured)
    status = "ok"
    reasons = []
    if rejected:
        reasons.append("malformed spans were ignored")
    if missing_parents:
        reasons.append("some parent spans are missing")
    if len(roots) > 1:
        reasons.append("trace has more than one root")
    if reasons:
        status = "incomplete"
    return {
        "trace_id": trace_id,
        "status": status,
        "reasons": reasons,
        "spans": analysed,
        "rejected": rejected,
        "missing_parent_span_ids": missing_parents,
        "critical_path": critical,
        "root_duration_ms": max((measured[root["span_id"]]["duration_ms"] for root in roots), default=None),
    }


def _measure(span: dict, kids: list[dict]) -> dict:
    start = int(span["start_time_unix_nano"])
    end = int(span["end_time_unix_nano"])
    duration_ms = max(0.0, (end - start) / 1_000_000)
    child_intervals = []
    downstream_intervals = []
    for child in kids:
        child_start = max(start, int(child["start_time_unix_nano"]))
        child_end = min(end, int(child["end_time_unix_nano"]))
        if child_end > child_start:
            child_intervals.append((child_start, child_end))
            if _is_downstream(span, child):
                downstream_intervals.append((child_start, child_end))
    child_ms = _union_ms(child_intervals)
    downstream_ms = _union_ms(downstream_intervals)
    return {
        "span_id": span["span_id"],
        "parent_span_id": span.get("parent_span_id"),
        "service": span.get("service"),
        "name": span.get("name"),
        "kind": span.get("kind"),
        "duration_ms": round(duration_ms, 3),
        "self_time_ms": round(max(0.0, duration_ms - child_ms), 3),
        "downstream_wait_ms": round(downstream_ms, 3),
        "child_span_ids": [child["span_id"] for child in kids],
        "error": _span_error(span),
    }


def _critical_path(roots: list[dict], children: dict[str, list[dict]], measured: dict[str, dict]) -> list[dict]:
    if not roots:
        return []
    root = max(roots, key=lambda span: measured[span["span_id"]]["duration_ms"])
    path = []
    current = root
    while current is not None:
        item = measured[current["span_id"]]
        path.append(
            {
                "span_id": item["span_id"],
                "service": item["service"],
                "name": item["name"],
                "duration_ms": item["duration_ms"],
                "self_time_ms": item["self_time_ms"],
                "downstream_wait_ms": item["downstream_wait_ms"],
            }
        )
        kids = children.get(current["span_id"]) or []
        current = max(kids, key=lambda span: measured[span["span_id"]]["duration_ms"]) if kids else None
    return path


def _union_ms(intervals: list[tuple[int, int]]) -> float:
    if not intervals:
        return 0.0
    ordered = sorted(intervals)
    total = 0
    current_start, current_end = ordered[0]
    for start, end in ordered[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    total += current_end - current_start
    return total / 1_000_000


def _is_downstream(parent: dict, child: dict) -> bool:
    if child.get("service") and parent.get("service") and child.get("service") != parent.get("service"):
        return True
    return int(child.get("kind") or 0) == CLIENT


def _problem(span: dict) -> str | None:
    if not span.get("span_id") or not span.get("trace_id"):
        return "missing identifiers"
    start = span.get("start_time_unix_nano")
    end = span.get("end_time_unix_nano")
    if start is None or end is None:
        return "missing timestamps"
    if int(end) < int(start):
        return "end precedes start"
    return None


def _span_error(span: dict) -> bool:
    if int(span.get("status_code") or 0) == 2:
        return True
    attributes = span.get("attributes") or {}
    if attributes.get("error") is True:
        return True
    status = attributes.get("http.status_code")
    return isinstance(status, int) and status >= 500
