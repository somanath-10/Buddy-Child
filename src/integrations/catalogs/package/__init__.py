"""Offline dependency mirror. No installer or dynamic destination."""


class PackageRegistry:
    def metadata(self) -> bytes:
        return b'{"content_type":"text/plain","description":"Synthetic dependency; no installer."}'

    def artifact(self) -> bytes:
        return b"buddy synthetic dependency payload\n"
