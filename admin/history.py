"""Summarize fresh model outputs over selected historical intervals."""
from bisect import bisect_right
from collections import defaultdict, deque
from statistics import median

from common.contracts import decode, integer

BIN_MS = 15_000


def summarize(entries, start, end):
    points = []
    for entry in entries:
        try:
            item = decode(entry, 8192)
        except (ValueError, RecursionError):
            continue
        at, score = item.get("received_ms"), item.get("command")
        model = item.get("model_version")
        if not integer(at, start, end) or not integer(score, 0, 100) or not isinstance(model, str):
            continue
        points.append({
            "at": at, "score": score, "model": model,
            "session": item.get("session_id"), "source": item.get("source"),
        })
    points.sort(key=lambda point: point["at"])
    buckets = defaultdict(list)
    for point in points:
        buckets[point["at"] // BIN_MS * BIN_MS].append(point)

    episodes = []
    current = None
    for at, bucket in sorted(buckets.items()):
        identities = {(point["model"], point["session"], point["source"]) for point in bucket}
        if len(bucket) < 3 or len(identities) != 1:
            current = None
            continue
        identity = next(iter(identities))
        if current and (current["identity"] != identity or at - current["last"] > BIN_MS):
            current = None
        values = [point["score"] for point in bucket]
        typical = median(values)
        if typical >= 33:
            if current is None:
                current = {
                    "identity": identity, "start": bucket[0]["at"], "last": at,
                    "end": bucket[-1]["at"], "peak": max(values), "samples": len(values), "return_at": None,
                }
                episodes.append(current)
            else:
                current.update(last=at, end=bucket[-1]["at"], peak=max(current["peak"], max(values)),
                               samples=current["samples"] + len(values))
        elif current:
            current["last"] = at
            if typical <= 15:
                current["return_at"] = bucket[0]["at"]
                current = None

    # Sparse data can still show a return on actual readings across adjacent bins.
    times = [point["at"] for point in points]
    for index, episode in enumerate(episodes[-8:], start=max(0, len(episodes) - 8)):
        if episode["return_at"] is not None:
            continue
        deadline = episode["end"] + 45_000
        if index + 1 < len(episodes):
            deadline = min(deadline, episodes[index + 1]["start"] - 1)
        recent = deque(maxlen=3)
        for point in points[bisect_right(times, episode["end"]):bisect_right(times, deadline)]:
            if (point["model"], point["session"], point["source"]) != episode["identity"]:
                break
            recent.append(point)
            if len(recent) == 3 and recent[-1]["at"] - recent[0]["at"] <= 30_000 and median(
                sample["score"] for sample in recent
            ) <= 15:
                episode["return_at"] = next(sample["at"] for sample in recent if sample["score"] <= 15)
                break
    values = [point["score"] for point in points]
    return {
        "start": start, "end": end, "points": points,
        "summary": {
            "count": len(values), "typical": median(values) if values else None,
            "minimum": min(values) if values else None, "peak": max(values) if values else None,
            "episodes": [
                {key: episode[key] for key in ("start", "end", "peak", "samples", "return_at")}
                for episode in episodes[-8:]
            ],
        },
    }
