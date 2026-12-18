import psycopg

from buddy.identity.tokens import FIXTURE_ISSUER


def seed_fixture_owners(connection: psycopg.Connection) -> None:
    """Bootstrap two isolated synthetic memberships in the trusted migrator."""
    with connection.cursor() as cur:
        for suffix in ("a", "b"):
            subject, scope = f"owner-{suffix}", f"demo-{suffix}"
            cur.execute(
                "INSERT INTO identity.identities (issuer, subject) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (FIXTURE_ISSUER, subject),
            )
            cur.execute(
                "INSERT INTO identity.projects (scope_key, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (scope, f"Fixture project {suffix.upper()}"),
            )
            cur.execute(
                """
                INSERT INTO identity.memberships (actor_id, project_id, role)
                SELECT a.id, p.id, 'owner' FROM identity.identities a CROSS JOIN identity.projects p
                WHERE a.issuer = %s AND a.subject = %s AND p.scope_key = %s
                ON CONFLICT DO NOTHING
                """,
                (FIXTURE_ISSUER, subject, scope),
            )
