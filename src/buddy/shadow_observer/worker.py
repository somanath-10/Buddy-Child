"""Private, independently scheduled, opt-in L0 observer process."""

import argparse
import asyncio
import logging
import os
import signal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from buddy.shadow_observer.client import AdviceClient
from buddy.shadow_observer.service import ShadowObserver
from buddy.shadow_observer.store import ObservationStore
from common.database import DatabaseSettings
from common.trust import require_l0

_LOG = logging.getLogger(__name__)


async def serve(*, once: bool, check: bool) -> int:
    require_l0(os.getenv("BUDDY_SHADOW_TRUST_LEVEL", "L0"))
    db = DatabaseSettings()
    if db.user != "buddy_shadow_observer" or db.password is None:
        raise ValueError("observer requires its dedicated DB identity")
    engine = create_async_engine(
        db.url(),
        connect_args={
            "connect_timeout": 2,
            "options": "-c statement_timeout=1200 -c lock_timeout=250",
        },
        pool_size=1,
        max_overflow=0,
        pool_timeout=1,
        hide_parameters=True,
    )
    try:
        if check:
            async with engine.connect() as conn:
                healthy = await conn.scalar(
                    text("""
                        SELECT current_user='buddy_shadow_observer'
                            AND has_function_privilege('shadow.claim_context()', 'EXECUTE')
                            AND has_function_privilege(
                                'shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz)',
                                'EXECUTE')
                    """)
                )
                return 0 if healthy is True else 1
        observer = ShadowObserver(
            ObservationStore(engine),
            AdviceClient(
                os.getenv("BUDDY_ADVICE_HOST", "child-advice"),
                int(os.getenv("BUDDY_ADVICE_PORT", "8080")),
                os.environ["BUDDY_ADVICE_TOKEN"],
                os.environ["BUDDY_ADVICE_SIGNING_KEY"],
                tls_ca_file=os.environ.get("BUDDY_ADVICE_TLS_CA_FILE"),
            ),
        )
        if once:
            await observer.poll_one()
            return 0
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        while not stop.is_set():
            try:
                result = await observer.poll_one()
            except (SQLAlchemyError, RuntimeError):
                _LOG.warning("SHADOW_OBSERVER_UNAVAILABLE")
                result = None
            # Also bound repeated diagnostic work on a saturated queue.
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.1 if result else 1.0)
            except TimeoutError:
                pass
        return 0
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--once", action="store_true")
    modes.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        result = asyncio.run(serve(once=args.once, check=args.check))
    except (KeyError, ValueError, SQLAlchemyError, RuntimeError):
        _LOG.error("SHADOW_OBSERVER_UNAVAILABLE")
        result = 1
    raise SystemExit(result)


if __name__ == "__main__":
    main()
