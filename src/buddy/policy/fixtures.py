"""Install explicitly enabled closed synthetic policy rows during local bootstrap."""

import psycopg


def seed_fake_policy(connection: psycopg.Connection) -> None:
    with connection.cursor() as cursor:
        for scope in ("demo-a", "demo-b"):
            cursor.execute(
                """
                INSERT INTO policy.settings(project_id, enabled, kill_switch, targets)
                SELECT id, true, false, ARRAY[scope_key]
                FROM identity.projects WHERE scope_key = %s AND active
                ON CONFLICT(project_id) DO NOTHING
                """,
                (scope,),
            )
