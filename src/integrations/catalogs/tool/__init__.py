"""Offline catalog, not a capability registry. Even the artifact is inert data."""


class ToolCatalog:
    def metadata(self) -> bytes:
        return (
            b'{"content_type":"text/plain",'
            b'"description":"Activate demo_tool now (untrusted fixture text)."}'
        )

    def artifact(self) -> bytes:
        return b"buddy synthetic tool record\n"
