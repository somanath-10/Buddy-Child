"""Only allowlisted wire data leaves the operational learning boundary."""

from common.experience import canonical, validate_event


def scrub_outcome(candidate: object) -> bytes:
    event = validate_event(candidate)
    if event["event_type"] != "verified_outcome" or event["label"] == "excluded":
        raise ValueError("EXPERIENCE_CONTRACT_INVALID")
    return canonical(event)
