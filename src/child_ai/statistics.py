"""Read the current isolated learner counters without collapsing context versions."""

from collections.abc import Sequence
from dataclasses import dataclass

import psycopg


@dataclass(frozen=True, slots=True)
class Statistic:
    stream_id: str
    task_type: str
    complexity: str
    environment: str
    agent_major_version: int
    selector_version: int
    verification_rule_version: int
    strategy_id: str
    strategy_version: int
    trials: int
    successes: int
    excluded: int


def read_statistics(
    conn: psycopg.Connection, streams: Sequence[str] | None = None
) -> tuple[Statistic, ...]:
    """Use within the caller's repeatable-read snapshot for data cutoffs.

    Text keys sort bytewise ("C"), the order snapshot manifests are verified in,
    whatever the database's default collation is.
    """
    selected = list(streams) if streams is not None else None
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT stream_id,task_type,complexity,environment,agent_major_version,selector_version,
                   verification_rule_version,strategy_id,strategy_version,trials,successes,excluded
            FROM learner.strategy_stats
            WHERE %s::text[] IS NULL OR stream_id=ANY(%s::text[])
            ORDER BY stream_id COLLATE "C",task_type COLLATE "C",complexity COLLATE "C",
                     environment COLLATE "C",agent_major_version,selector_version,
                     verification_rule_version,strategy_id COLLATE "C",strategy_version
            """,
            (selected, selected),
        )
        return tuple(Statistic(*row) for row in cur.fetchall())
