from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Paths forbidden for future runtime and learner identities are defined in the
# architecture checks. This settings class is for the trusted gateway only.
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BUDDY_", hide_input_in_errors=True, frozen=True)

    env: Literal["dev", "test", "pilot"] = "dev"
    fake_adapters: bool = True
    protected_writes: bool = False
    learner_l0: bool = False
    researcher: bool = False
    comms: bool = False
    optional_integrations: bool = False

    @model_validator(mode="after")
    def enforce_foundation_scope(self) -> Self:
        if self.env == "pilot":
            raise ValueError("pilot requires a later accepted deployment phase")
        if not self.fake_adapters or any(
            (
                self.protected_writes,
                self.learner_l0,
                self.researcher,
                self.comms,
                self.optional_integrations,
            )
        ):
            raise ValueError("P00 requires fake mode with deferred capabilities disabled")
        return self
