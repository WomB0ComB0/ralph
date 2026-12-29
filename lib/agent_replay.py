"""Replay one goal's delivered local reminders. Suppressed events are unobserved."""

MAX_SECONDS = 30 * 86400
STEPS = (60, 300, 900, 1800, 3600, 21600, 86400, 604800, MAX_SECONDS)


def _counts(labels):
    result = {"useful": 0, "noise": 0, "unknown": 0}
    for label in labels:
        result[label or "unknown"] += 1
    return result


def _simulate(samples, seconds):
    ready = 0
    dropped = set()
    for index, (at, _) in enumerate(samples):
        if at >= ready:
            ready = at + seconds
        else:
            dropped.add(index)
    return {
        "seconds": seconds,
        "kept": len(samples) - len(dropped),
        "suppressed": _counts(samples[i][1] for i in dropped),
    }, dropped


def evaluate(samples, current, candidate=None):
    """Suggest only a longer cooldown. A replay cannot recover missing alerts.

    Each sample is (delivery epoch in seconds, 'useful' | 'noise' | None).
    Both policies run on the same chronological window, starting ready.
    """
    if type(current) is not int or not 0 <= current <= MAX_SECONDS:
        raise ValueError("invalid current cooldown")
    if candidate is not None and (type(candidate) is not int or not current < candidate <= MAX_SECONDS):
        raise ValueError("expected a longer cooldown of at most 30 days")
    if len(samples) > 5000:
        raise ValueError("replay window exceeds 5000 reminders")
    previous = 0
    for at, label in samples:
        if type(at) is not int or at < previous or label not in ("useful", "noise", None):
            raise ValueError("invalid reminder history")
        previous = at

    baseline, old = _simulate(samples, current)
    result = dict(observed=len(samples), feedback=_counts(label for _, label in samples),
                  baseline=baseline, candidate=None, recommended_seconds=None, reason="at_limit")
    best = 0
    for seconds in STEPS if candidate is None else (candidate,):
        if seconds <= current:
            continue
        trial, dropped = _simulate(samples, seconds)
        lost = trial["suppressed"]
        if lost["useful"] or lost["unknown"]:
            reason = "protected_reminders"
        elif old - dropped:
            # A change in the last kept time can shift the entire series.
            reason = "reintroduces_reminders"
        elif len({samples[i][0] for i in dropped - old}) < 2:
            reason = "insufficient_feedback"
        else:
            reason = "reduces_noise"
            # Keep the shortest safe step when several remove the same noise.
            if len(dropped) > best:
                best = len(dropped)
                result.update(candidate=trial, recommended_seconds=seconds, reason=reason)
        if result["candidate"] is None:
            result.update(candidate=trial, reason=reason)
    return result
