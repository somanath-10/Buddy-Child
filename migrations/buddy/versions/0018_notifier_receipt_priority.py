"""Settle synthetic notification deliveries from their durable receipt first."""

from alembic import op

revision = "0018_notifier_receipt_priority"
down_revision = "0017_model_usage_pending"
branch_labels = None
depends_on = None


def _replace_finish(*, prioritize_receipt: bool) -> None:
    receipt_first = "true" if prioritize_receipt else "false"
    # Replacing the body retains the existing owner and narrow EXECUTE grants.
    op.execute(f"""
        CREATE OR REPLACE FUNCTION notifier.finish_delivery(p_delivery uuid,p_fence uuid,p_result text)
        RETURNS text LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog AS $finish$
        DECLARE
            d notifier.deliveries%ROWTYPE;
            next_state text;
            code text;
            next_at timestamptz;
            prior_effect boolean;
        BEGIN
            IF p_result NOT IN ('SENT','RETRY','STALE_RECIPIENT','STALE_SUBJECT')
            THEN RETURN 'REFUSED'; END IF;
            SELECT * INTO d FROM notifier.deliveries WHERE delivery_id=p_delivery
                AND state='DISPATCHING' AND fence=p_fence AND lease_until>clock_timestamp() FOR UPDATE;
            IF NOT FOUND THEN RETURN 'REFUSED'; END IF;
            prior_effect:=EXISTS(SELECT FROM notifier.fake_effects e WHERE e.delivery_id=p_delivery);
            IF p_result='SENT' AND NOT prior_effect THEN RETURN 'REFUSED'; END IF;
            IF prior_effect AND ({receipt_first} OR p_result<>'RETRY' OR d.attempt>=3) THEN
                next_state:='SENT';
            ELSIF p_result='RETRY' AND d.attempt<3 THEN
                next_state:='RETRY_WAIT';
                code:='OFFLINE';
                next_at:=clock_timestamp()+(50*d.attempt+(get_byte(uuid_send(p_delivery),0)%17))
                    *interval '1 millisecond';
            ELSE
                next_state:='FAILED';
                code:=CASE WHEN p_result='RETRY' THEN 'EXHAUSTED' ELSE p_result END;
            END IF;
            UPDATE notifier.deliveries SET state=next_state,error_code=code,retry_at=next_at,
                fence=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE delivery_id=p_delivery;
            RETURN next_state;
        END $finish$;
    """)


def upgrade() -> None:
    _replace_finish(prioritize_receipt=True)


def downgrade() -> None:
    _replace_finish(prioritize_receipt=False)
