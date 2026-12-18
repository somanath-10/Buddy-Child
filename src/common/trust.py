"""L0 is the only executable learner trust level."""


def require_l0(mode: str) -> None:
    if mode != "L0":
        raise ValueError("SHADOW_TRUST_LEVEL_DENIED")
