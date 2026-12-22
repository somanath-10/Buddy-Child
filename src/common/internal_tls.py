"""Opt-in private CA verification. The loopback fixture is unchanged if unset."""

import os
import ssl


def internal_tls_context(ca_file: str | None) -> ssl.SSLContext | None:
    """Trust only the specified operator CA; never retry plaintext on TLS error."""
    if ca_file is None:
        return None
    if not os.path.isabs(ca_file):
        raise ValueError("an absolute internal TLS CA file is required")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Match the fixed service name only against subjectAltName, never the legacy CN.
    context.hostname_checks_common_name = False
    try:
        context.load_verify_locations(cafile=ca_file)
    except (OSError, ValueError):
        raise ValueError("internal TLS CA could not be loaded") from None
    return context
