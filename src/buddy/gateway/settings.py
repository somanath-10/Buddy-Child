from ipaddress import IPv4Network, IPv6Network, ip_network
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _networks(value: str) -> tuple[IPv4Network | IPv6Network, ...]:
    return tuple(ip_network(item.strip()) for item in value.split(",") if item.strip())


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

    dev_fixtures: bool = False
    fixture_auth_key: SecretStr | None = None
    fixture_ingress_key: SecretStr | None = None
    allowed_origin: str = "http://127.0.0.1:8000"
    # Per source address and per authenticated owner, per minute. One open console tab
    # polls up to about 13 reads a minute and rereads a goal's panels when its state
    # changes (about 60 at worst); 240 leaves headroom for two busy tabs plus owner
    # actions. The source limit stays above it so one owner's machine is not capped first.
    request_limit_per_minute: int = Field(default=320, ge=1, le=10000)
    actor_limit_per_minute: int = Field(default=240, ge=1, le=10000)
    # Owner-request connections per gateway process; denial audits use one more.
    gateway_pool_size: int = Field(default=5, ge=1, le=32)

    # Comma-separated networks of a reverse proxy that overwrites X-Real-IP, for example
    # "172.20.0.0/24". Empty means the header is never read. List only addresses that no
    # client can use directly: any peer in them can choose its own rate-limit bucket.
    trusted_proxy_networks: str = Field(default="", max_length=400)

    @field_validator("trusted_proxy_networks")
    @classmethod
    def narrow_proxy_networks(cls, value: str) -> str:
        for network in _networks(value):
            if network.prefixlen < (16 if isinstance(network, IPv4Network) else 64):
                raise ValueError("trusted proxy networks are too broad")
        return value

    @property
    def proxy_networks(self) -> tuple[IPv4Network | IPv6Network, ...]:
        return _networks(self.trusted_proxy_networks)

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
            raise ValueError(
                "local foundation requires fake mode with deferred capabilities disabled"
            )
        if self.dev_fixtures and (
            not self.fixture_auth_key
            or len(self.fixture_auth_key.get_secret_value()) < 32
            or not self.fixture_ingress_key
            or len(self.fixture_ingress_key.get_secret_value()) < 32
            or self.fixture_auth_key == self.fixture_ingress_key
        ):
            raise ValueError("dev fixtures require separate local signing keys")
        return self
