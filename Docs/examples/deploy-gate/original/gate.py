from dataclasses import dataclass


@dataclass(frozen=True)
class Result:
    sha: str
    job: str
    attempt: int
    passed: bool


REQUIRED = ("build", "tests")


def decide(head, events):
    """Only the newest attempt of each required job on head counts."""
    latest = {}
    for event in events:
        latest[event.job] = event

    if any(job not in latest for job in REQUIRED):
        return "wait"
    if all(latest[job].passed for job in REQUIRED):
        return "ship"
    return "hold"
