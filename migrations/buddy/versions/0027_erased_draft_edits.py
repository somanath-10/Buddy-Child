"""Text added to a draft after an erasure becomes erasable again."""

from alembic import op

revision = "0027_erased_draft_edits"
down_revision = "0026_owner_release_erase"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION conversation.mark_new_text() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $mark$
        BEGIN
            -- The erasure itself moves the marker, so it is never undone here.
            IF OLD.text_erased_at IS NOT NULL
                AND NEW.text_erased_at IS NOT DISTINCT FROM OLD.text_erased_at
                AND (NEW.target,NEW.criteria,NEW.ambiguities)
                    IS DISTINCT FROM (OLD.target,OLD.criteria,OLD.ambiguities)
            THEN NEW.text_erased_at := NULL; END IF;
            RETURN NEW;
        END $mark$;
        ALTER FUNCTION conversation.mark_new_text() OWNER TO buddy_conversation_owner;
        REVOKE ALL ON FUNCTION conversation.mark_new_text() FROM PUBLIC;
        CREATE TRIGGER mark_new_text BEFORE UPDATE ON conversation.intent_drafts
            FOR EACH ROW EXECUTE FUNCTION conversation.mark_new_text();

        -- Drafts already edited after an erasure under 0026.
        UPDATE conversation.intent_drafts SET text_erased_at=NULL
        WHERE text_erased_at IS NOT NULL
            AND (target IS NOT NULL OR criteria<>'[]'::jsonb OR ambiguities<>'[]'::jsonb);
    """)


def downgrade() -> None:
    raise RuntimeError("Preserve the record of erased text; roll forward")
