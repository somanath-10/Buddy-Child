"""Poll the fixed isolated feed from the durable learner cursor, ACK after commit."""

import argparse
import hmac
import http.client
import logging
import os
import random
import re
import secrets
import ssl
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from typing import Literal, Protocol

import psycopg

from child_ai.settings import database_parameters, port_number, required_secret
from child_ai.store import Store
from common.experience import MAX_EVENTS, MAX_SEQ, canonical, validate_ack, validate_page_shape
from common.feed_auth import feed_signature, require_link_secrets
from common.internal_tls import internal_tls_context
from common.strict_json import decode_json

_BASE = "/internal/v1/learning/streams"
_STREAM = r"stream_[0-9a-f]{32}"
_CONSUMER = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}"
_EVENT = r"event_[0-9a-f]{32}"
_MAX_BYTES = 256 * 1024
_MAX_STREAM_DELAY = 300.0
_MAX_PAGES = 100
_LOG = logging.getLogger(__name__)


class FeedUnavailable(RuntimeError):
    """No trustworthy response from the configured local feed."""


class Feed(Protocol):
    def request(self, method: str, path: str, body: bytes | None = None) -> tuple[int, bytes]: ...


class FeedClient:
    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        signing_key: str,
        *,
        tls_ca_file: str | None = None,
    ) -> None:
        if host not in {"learning-feed", "127.0.0.1"} or not 1 <= port <= 65535:
            raise ValueError("invalid internal feed configuration")
        require_link_secrets(token, signing_key)
        self._host, self._port, self._token = host, port, token
        self._signing_key = signing_key
        self._tls = internal_tls_context(tls_ca_file)

    def request(self, method: str, path: str, body: bytes | None = None) -> tuple[int, bytes]:
        if method == "GET" and body is None:
            allowed = re.fullmatch(
                rf"{_BASE}\?limit=[0-9]{{1,3}}(?:&after={_STREAM})?|"
                rf"{_BASE}/{_STREAM}/events\?after_seq=[0-9]{{1,16}}&limit=[0-9]{{1,3}}"
                rf"(?:&last_event_id={_EVENT}&last_event_digest=[0-9a-f]{{64}})?",
                path,
            )
        elif method == "POST" and body is not None and len(body) <= 1024:
            allowed = re.fullmatch(rf"{_BASE}/{_STREAM}/ack", path)
        else:
            allowed = None
        if not allowed:
            raise ValueError("unknown learner feed operation")
        nonce = secrets.token_hex(16)
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "X-Buddy-Feed-Nonce": nonce,
        }
        if body:
            headers["Content-Type"] = "application/json"
        # Fixed destination and signed responses; no environment proxies or redirects.
        connection: http.client.HTTPConnection
        if self._tls is None:
            connection = http.client.HTTPConnection(self._host, self._port, timeout=3)
        else:
            connection = http.client.HTTPSConnection(
                self._host, self._port, timeout=3, context=self._tls
            )
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            signatures = [
                value
                for key, value in response.getheaders()
                if key.lower() == "x-buddy-feed-signature"
            ]
            raw = response.read(_MAX_BYTES + 1)
            if (
                len(raw) > _MAX_BYTES
                or len(signatures) != 1
                or not re.fullmatch(r"[0-9a-f]{64}", signatures[0])
                or not hmac.compare_digest(
                    signatures[0], feed_signature(self._signing_key, nonce, response.status, raw)
                )
            ):
                raise FeedUnavailable("invalid learning feed response")
            return response.status, raw
        except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
            raise FeedUnavailable("learning feed unavailable") from None
        except ssl.SSLError:
            # Trust, hostname or protocol mismatch: configuration, not an outage.
            raise FeedUnavailable("learning feed TLS verification failed") from None
        except (OSError, http.client.HTTPException):
            raise FeedUnavailable("learning feed unavailable") from None
        finally:
            connection.close()


_StreamStatus = Literal[
    "ok", "quarantined", "checkpoint_required", "gap", "lineage_mismatch", "failed", "deferred"
]


@dataclass(frozen=True, slots=True)
class PollReport:
    applied: int
    streams_checked: int
    quarantined: int
    checkpoint_required: int
    gaps: int
    continuation: bool
    lineage_mismatch: int = 0
    failed: int = 0
    # Skipped this round because the stream is still backing off after a failure.
    deferred: int = 0
    scope: Literal["feed_stream_page", "feed_stream_list"] = "feed_stream_page"
    pages: int = 1

    def merge(self, later: "PollReport") -> "PollReport":
        """Totals over consecutive stream-list pages; continuation is the last page's."""
        counts = {
            f.name: getattr(self, f.name) + getattr(later, f.name)
            for f in fields(self)
            if f.name not in {"continuation", "scope"}
        }
        return PollReport(**counts, continuation=later.continuation, scope="feed_stream_list")

    def problems(self) -> tuple[str, ...]:
        """Fixed names of what blocks progress; a backed-off stream counts as failed."""
        kinds = {
            "quarantined": self.quarantined,
            "checkpoint_required": self.checkpoint_required,
            "gaps": self.gaps,
            "lineage_mismatch": self.lineage_mismatch,
            "failed": self.failed or self.deferred,
        }
        return tuple(kind for kind, count in kinds.items() if count)

    @property
    def status(self) -> str:
        if (
            self.quarantined
            or self.checkpoint_required
            or self.gaps
            or self.lineage_mismatch
            or self.failed
            or self.deferred
        ):
            return "degraded"
        return "progress" if self.applied else "idle_in_page"

    @property
    def exit_code(self) -> int:
        if self.failed or self.deferred:
            return 1
        return 2 if self.status == "degraded" else 0

    def summary(self) -> str:
        return (
            f"Learner poll applied={self.applied} scope={self.scope} status={self.status} "
            f"pages={self.pages} streams_checked={self.streams_checked} "
            f"quarantined={self.quarantined} "
            f"checkpoint_required={self.checkpoint_required} gaps={self.gaps} "
            f"lineage_mismatch={self.lineage_mismatch} failed={self.failed} "
            f"deferred={self.deferred} "
            f"continuation={str(self.continuation).lower()}"
        )


class PullWorker:
    def __init__(
        self,
        store: Store,
        client: Feed,
        consumer_id: str = "learner_fixture",
        limit: int = 50,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not re.fullmatch(_CONSUMER, consumer_id) or not 1 <= limit <= MAX_EVENTS:
            raise ValueError("invalid learning poll configuration")
        self.store, self.client = store, client
        self.consumer_id, self.limit = consumer_id, limit
        self.checkpoint_required: set[str] = set()
        self._stream_after: str | None = None
        self._clock = clock
        # Process-local retry pacing only: consecutive failures and the next attempt.
        self._backoff: dict[str, tuple[int, float]] = {}

    def _request(self, method: str, path: str, body: bytes | None = None) -> tuple[int, object]:
        try:
            status, raw = self.client.request(method, path, body)
            if len(raw) > _MAX_BYTES or status not in (200, 409):
                raise FeedUnavailable("learning feed not ready")
            return status, decode_json(raw)
        except OSError:
            raise FeedUnavailable("learning feed unavailable") from None

    def poll(self) -> int:
        """Strict form for callers without a report: any failed stream is an error."""
        report = self.poll_report()
        if report.failed:
            raise FeedUnavailable("learning feed request failed")
        return report.applied

    def poll_report(self) -> PollReport:
        """Poll a bounded page; distinguish no work from a blocked stream.

        One unavailable stream is reported and backs off alone. Only an unusable
        stream list stops the whole poll.
        """
        path = f"{_BASE}?limit={self.limit}"
        if self._stream_after is not None:
            path += f"&after={self._stream_after}"
        try:
            status, result = self._request("GET", path)
            if (
                status != 200
                or not isinstance(result, dict)
                or set(result) != {"schema_version", "streams", "next_after"}
                or type(result["schema_version"]) is not int
                or result["schema_version"] != 2
                or not isinstance(result["streams"], list)
                or len(result["streams"]) > self.limit
            ):
                raise ValueError
            previous = self._stream_after or ""
            streams = []
            for row in result["streams"]:
                if not isinstance(row, dict) or set(row) != {
                    "stream_id",
                    "high_watermark",
                    "retention_floor",
                    "through_seq",
                }:
                    raise ValueError
                stream = row["stream_id"]
                if (
                    not isinstance(stream, str)
                    or not re.fullmatch(_STREAM, stream)
                    or stream <= previous
                    or any(
                        type(row[k]) is not int
                        for k in ("retention_floor", "through_seq", "high_watermark")
                    )
                    or not 0 <= row["retention_floor"] <= row["high_watermark"] <= MAX_SEQ
                    or not 0 <= row["through_seq"] <= row["high_watermark"]
                ):
                    raise ValueError
                streams.append((stream, row["through_seq"]))
                previous = stream
            marker = result["next_after"]
            if marker is not None and (not streams or marker != previous):
                raise ValueError
        except (ValueError, RecursionError):
            raise FeedUnavailable("invalid learning stream list") from None
        self._stream_after = marker
        applied = 0
        counts: Counter[_StreamStatus] = Counter()
        for stream, offset in streams:
            failures, retry_at = self._backoff.get(stream, (0, 0.0))
            if self._clock() < retry_at:
                counts["deferred"] += 1
                continue
            count, stream_status = self._poll_stream(stream, offset)
            applied += count
            counts[stream_status] += 1
            if stream_status == "failed":
                wait = min(_MAX_STREAM_DELAY, 2.0 ** min(failures + 1, 16))
                self._backoff[stream] = failures + 1, self._clock() + wait
            else:
                self._backoff.pop(stream, None)
        return PollReport(
            applied,
            len(streams),
            counts["quarantined"],
            counts["checkpoint_required"],
            counts["gap"],
            marker is not None,
            counts["lineage_mismatch"],
            counts["failed"],
            counts["deferred"],
        )

    def poll_all_pages(self, max_pages: int = _MAX_PAGES) -> PollReport:
        """Walk the stream list once from its start; continuation means the cap was hit."""
        if not 1 <= max_pages <= _MAX_PAGES:
            raise ValueError("invalid learning poll page bound")
        self._stream_after = None
        total = self.poll_report()
        while total.continuation and total.pages < max_pages:
            total = total.merge(self.poll_report())
        return total if total.pages > 1 else replace(total, scope="feed_stream_list")

    def _poll_stream(self, stream: str, offset: int) -> tuple[int, _StreamStatus]:
        if self.store.blocked(stream):
            mismatch = self.store.lineage_mismatch(stream)
            return 0, "lineage_mismatch" if mismatch else "quarantined"
        cursor = self.store.cursor(stream)
        path = f"{_BASE}/{stream}/events?after_seq={cursor}&limit={self.limit}"
        # Prove the feed still holds what was applied last before applying more.
        if cursor and (last := self.store.ack_point(stream)) is not None:
            path += f"&last_event_id={last[1]}&last_event_digest={last[2]}"
        try:
            status, result = self._request("GET", path)
            if (
                status == 409
                and isinstance(result, dict)
                and result.get("error") == "LINEAGE_MISMATCH"
            ):
                self.store.reject_lineage(stream)
                return 0, "lineage_mismatch"
            # This is a server-authenticated offset fence, not learner cursor authority.
            if (
                status == 409
                and isinstance(result, dict)
                and (
                    result.get("error") == "CHECKPOINT_REQUIRED"
                    or result.get("code") == "CHECKPOINT_REQUIRED"
                )
            ):
                self.checkpoint_required.add(stream)
                return 0, "checkpoint_required"
            if status != 200:
                raise FeedUnavailable("learning feed returned conflict")
            page = validate_page_shape(result)
            if (
                page["stream_id"] != stream
                or page["after_seq"] != cursor
                or len(page["events"]) > self.limit
                or page["next_after_seq"] != cursor + len(page["events"])
            ):
                raise ValueError
        except (ValueError, RecursionError):
            self.store.reject_page(stream)
            return 0, "quarantined"
        except FeedUnavailable:
            return 0, "failed"
        self.checkpoint_required.discard(stream)
        applied = 0
        stream_status: _StreamStatus = "ok"
        for entry in page["events"]:
            if (
                isinstance(entry, dict)
                and type(entry.get("seq")) is int
                and (entry["seq"] > page["high_watermark"])
            ):
                self.store.reject_page(stream)
                break
            state = self.store.apply(stream, entry)
            if state == "applied":
                applied += 1
            elif state == "gap":
                stream_status = "gap"
                break
            elif state != "duplicate":
                break
        ack = self.store.ack_point(stream)
        if self.store.blocked(stream):
            return applied, "quarantined"
        if ack is not None and ack[0] >= offset:
            try:
                self._ack(stream, ack)
            except FeedUnavailable:
                return applied, "failed"  # Applied durably; the ACK is retried next poll.
        return applied, stream_status

    def _ack(self, stream: str, point: tuple[int, str, str]) -> None:
        seq, key, digest = point
        request = validate_ack(
            {
                "schema_version": 2,
                "consumer_id": self.consumer_id,
                "stream_id": stream,
                "through_seq": seq,
                "last_event_id": key,
                "last_event_digest": digest,
            }
        )
        try:
            status, response = self._request("POST", f"{_BASE}/{stream}/ack", canonical(request))
            if status != 200 or validate_ack(response) != request:
                raise ValueError
        except (ValueError, RecursionError):
            raise FeedUnavailable("invalid learning feed ACK receipt") from None


class _Alarm:
    """Log a degraded or failing service poll on change and then every few minutes."""

    def __init__(self, repeat_after: float = 300.0) -> None:
        self._last: object = None
        self._logged_at = 0.0
        self._repeat_after = repeat_after

    def update(self, problem: object, message: str = "") -> None:
        """problem is a fixed key (None when healthy); message is a count-only summary."""
        now = time.monotonic()
        if problem is None:
            if self._last is not None:
                _LOG.warning("Learner poll recovered")
            self._last = None
            return
        if problem != self._last or now - self._logged_at >= self._repeat_after:
            # Summaries carry only counts and fixed reasons: no stream IDs or secrets.
            _LOG.warning("%s", message)
            self._logged_at = now
        self._last = problem


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="run one bounded feed poll")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    client = FeedClient(
        os.environ.get("CHILD_FEED_HOST", "learning-feed"),
        port_number("CHILD_FEED_PORT", 8080),
        required_secret("CHILD_FEED_TOKEN"),
        required_secret("CHILD_FEED_SIGNING_KEY"),
        tls_ca_file=os.environ.get("CHILD_FEED_TLS_CA_FILE"),
    )
    if os.environ.get("CHILD_DB_USER", "child_ingest") != "child_ingest":
        raise ValueError("fixed learner runtime role required")
    delay = 1.0
    alarm = _Alarm()
    while True:
        try:
            with psycopg.connect(
                **database_parameters(),
                user="child_ingest",
                password=required_secret("CHILD_DB_PASSWORD"),
                autocommit=True,
            ) as conn:
                worker = PullWorker(
                    Store(conn), client, os.environ.get("CHILD_FEED_CONSUMER_ID", "learner_fixture")
                )
                while True:
                    try:
                        if args.once:
                            report = worker.poll_all_pages()
                            print(report.summary())
                            return report.exit_code
                        report = worker.poll_report()
                        # A blocked stream never makes progress on its own: say so.
                        # Counts only: stream identities stay out of logs.
                        problems = report.problems()
                        prefix = "LEARNER_STREAMS_FAILED " if "failed" in problems else ""
                        alarm.update(problems or None, prefix + report.summary())
                        busy = report.applied or report.continuation
                        delay = 1 if busy else min(30, 2 * delay)
                    except FeedUnavailable as error:
                        if args.once:
                            raise
                        reason = f"Learner poll status=unavailable reason={error}"
                        alarm.update(reason, reason)
                        delay = min(30, 2 * delay)
                    time.sleep(random.uniform(delay * 0.8, delay))
        except psycopg.OperationalError:
            if args.once:
                raise
            reason = "Learner poll status=unavailable reason=learner database unavailable"
            alarm.update(reason, reason)
            delay = min(30, 2 * delay)
            time.sleep(random.uniform(delay * 0.8, delay))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, psycopg.Error):
        raise SystemExit("learner poll failed") from None
    except KeyboardInterrupt:
        pass
