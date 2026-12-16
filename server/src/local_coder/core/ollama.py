import json
import urllib.error
import urllib.request

from .constants import ENDPOINT


def api(route, data=None, timeout=600):
    url = ENDPOINT.rstrip("/") + route
    req = urllib.request.Request(
        url,
        data=None if data is None else json.dumps(data).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Ollama HTTP {exc.code}: {exc.read().decode()[:1500]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot reach Ollama at {ENDPOINT}: {exc.reason}") from exc
    if result.get("error"):
        raise RuntimeError(result["error"])
    return result
