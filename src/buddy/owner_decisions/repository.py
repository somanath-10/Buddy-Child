"""One writer for questions and immutable facts. Callers own the transaction."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from buddy.audit.repository import append_audit
from buddy.goals.repository import GoalsRepository
from buddy.identity.repository import ScopeDenied
from buddy.module_events.postgres import append_signal
from buddy.notifier.outbox import enqueue_question
from buddy.owner_decisions.schemas import AnswerCommand, AnswerReceipt, Question, QuestionKind

# Reference-only fixture catalog: no model-supplied text, action or destination.
_TEMPLATES = {
    "confirm_fixture_scope": ("choice", ("continue", "review_only")),
    "clarify_fixture_scope": ("clarification", ()),
    "review_fixture_evidence": ("evidence_review", ("consistent", "needs_review")),
}
_COLUMNS = """q.id, q.project_id, q.goal_id, q.plan_revision, q.task_id, q.kind,
    q.question_text_ref, q.choice_ids, q.expires_at, q.state, q.version, q.decision_digest"""


class DecisionConflict(ValueError):
    """Reject stale, inconsistent, and out-of-scope owner facts."""


def _digest(payload: object) -> str:
    data = json.dumps(payload, default=str, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


async def _lock_plan(conn: AsyncConnection, project_id: UUID, goal_id: UUID) -> None:
    # Same order and key as publication, so no stale revision can win the CAS.
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
        {"scope": f"plan:{project_id}:{goal_id}"},
    )


async def _scope(
    conn: AsyncConnection, project_id: UUID, goal_id: UUID, revision: int, task_id: str | None
) -> tuple[str, str, UUID]:
    row = (
        await conn.execute(
            text("""
                SELECT p.plan_hash, p.scope_digest, g.draft_id
                FROM plans.plan_revisions p JOIN goals.goals g
                    ON (p.project_id, p.goal_id)=(g.project_id, g.id)
                WHERE p.project_id=:project AND p.goal_id=:goal AND p.revision=:revision
                  AND p.status IN ('VALIDATED','ACTIVE')
                  AND g.status IN ('PLANNING','RUNNING','VERIFYING','WAITING_OWNER')
                  AND NOT EXISTS (
                    SELECT 1 FROM plans.plan_revisions newer
                    WHERE newer.goal_id=p.goal_id AND newer.revision>p.revision
                  )
                  AND (CAST(:task AS text) IS NULL OR EXISTS (
                    SELECT 1 FROM tasks.tasks t
                    WHERE (t.project_id,t.goal_id,t.revision)=(p.project_id,p.goal_id,p.revision)
                    AND t.task_id=:task
                  ))
            """),
            {"project": project_id, "goal": goal_id, "revision": revision, "task": task_id},
        )
    ).one_or_none()
    if row is None:
        raise DecisionConflict("inactive scope")
    return row.plan_hash, row.scope_digest, row.draft_id


def _binding(q: Question, scope: tuple[str, str, UUID]) -> str:
    immutable = q.model_dump(by_alias=True, exclude={"state", "decision_digest"})
    immutable["expires_at"] = q.expires_at.astimezone(UTC).isoformat()
    return _digest({"question": immutable, "plan_scope": scope})


async def create_question(
    conn: AsyncConnection,
    *,
    project_id: UUID,
    goal_id: UUID,
    plan_revision: int,
    task_id: str | None = None,
    kind: QuestionKind = "choice",
    question_text_ref: str = "confirm_fixture_scope",
    choice_ids: tuple[str, ...] = ("continue", "review_only"),
    ttl_seconds: int = 86400,
) -> Question:
    if (
        _TEMPLATES.get(question_text_ref) != (kind, choice_ids)
        or type(ttl_seconds) is not int
        or not 1 <= ttl_seconds <= 86400
    ):
        raise DecisionConflict("unknown question or invalid deadline")
    await _lock_plan(conn, project_id, goal_id)
    scope = await _scope(conn, project_id, goal_id, plan_revision, task_id)
    rows = await conn.execute(
        text(
            f"SELECT {_COLUMNS} FROM owner_decisions.questions q WHERE q.project_id=:project AND q.goal_id=:goal"
        ),
        {"project": project_id, "goal": goal_id},
    )
    existing = [Question.model_validate(dict(row)) for row in rows.mappings()]
    for question in existing:
        if (
            question.plan_revision == plan_revision
            and question.question_text_ref == question_text_ref
        ):
            if question.task_id != task_id:
                raise DecisionConflict("different question binding")
            return question  # Retry never extends the original deadline.
    if len(existing) >= 3 or any(q.state == "OPEN" for q in existing):
        raise DecisionConflict("question budget exhausted or already waiting")
    now: datetime = (await conn.execute(text("SELECT clock_timestamp()"))).scalar_one()
    q = Question(
        id=uuid4(),
        project_id=project_id,
        goal_id=goal_id,
        plan_revision=plan_revision,
        task_id=task_id,
        kind=kind,
        question_text_ref=question_text_ref,
        choice_ids=list(choice_ids),
        expires_at=now + timedelta(seconds=ttl_seconds),
        state="OPEN",
        version=1,
        decision_digest="0" * 64,
    )
    q.decision_digest = _binding(q, scope)
    await conn.execute(
        text("""
            INSERT INTO owner_decisions.questions
                (id,project_id,goal_id,plan_revision,task_id,kind,question_text_ref,choice_ids,
                 expires_at,state,version,decision_digest)
            VALUES (:id,:project_id,:goal_id,:plan_revision,:task_id,:kind,:question_text_ref,
                    CAST(:choice_ids AS jsonb),:expires_at,:state,:version,:decision_digest)
        """),
        {**q.model_dump(), "choice_ids": json.dumps(q.choice_ids)},
    )
    await enqueue_question(conn, project_id=project_id, goal_id=goal_id, question_id=q.id)
    await append_audit(
        conn, uuid4(), "question_created", "allowed", project_id=project_id, target_id=q.id
    )
    return q


async def _close(
    conn: AsyncConnection,
    q: Question,
    desired: Literal["OPEN", "CANCELLED", "DECLINED", "ANSWERED"],
) -> Question:
    # Caller holds the row lock. Check wall time in the CAS itself, never in the
    # workflow clock or against the transaction's (possibly much earlier) start.
    if q.state != "OPEN":
        return q
    row = (
        await conn.execute(
            text("""
                UPDATE owner_decisions.questions
                SET state=CASE WHEN expires_at<=clock_timestamp() THEN 'EXPIRED' ELSE :desired END,
                    version=version+1
                WHERE id=:id AND state='OPEN' AND version=:version AND decision_digest=:digest
                  AND (CAST(:desired AS text)<>'OPEN' OR expires_at<=clock_timestamp())
                RETURNING state,version
            """),
            {"id": q.id, "version": q.version, "digest": q.decision_digest, "desired": desired},
        )
    ).one_or_none()
    if row is None:
        if desired != "OPEN":
            raise DecisionConflict("stale state")
        return q
    if row.state in ("EXPIRED", "CANCELLED"):
        await append_audit(
            conn,
            uuid4(),
            "question_expired" if row.state == "EXPIRED" else "question_cancelled",
            "allowed",
            project_id=q.project_id,
            target_id=q.id,
        )
    return q.model_copy(update={"state": row.state, "version": row.version})


async def refresh_question(
    conn: AsyncConnection,
    *,
    project_id: UUID,
    goal_id: UUID,
    plan_revision: int,
    cancel: bool = False,
) -> Question | None:
    row = (
        (
            await conn.execute(
                text(f"""
            SELECT {_COLUMNS} FROM owner_decisions.questions q
            WHERE q.project_id=:project AND q.goal_id=:goal AND q.plan_revision=:revision
            ORDER BY q.created_at DESC, q.id DESC LIMIT 1 FOR UPDATE
        """),
                {"project": project_id, "goal": goal_id, "revision": plan_revision},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    q = await _close(conn, Question.model_validate(dict(row)), "CANCELLED" if cancel else "OPEN")
    if q.state in ("ANSWERED", "DECLINED"):
        # Load the persisted fact, never any answer payload supplied by a signal.
        fact = (
            await conn.execute(
                text("""
                SELECT a.response_kind, a.choice_id, a.answer_ref, g.draft_id
                FROM owner_decisions.answers a JOIN goals.goals g ON g.actor_id=a.actor_id
                WHERE a.question_id=:id AND g.id=:goal AND g.project_id=:project
            """),
                {"id": q.id, "goal": goal_id, "project": project_id},
            )
        ).one_or_none()
        if fact is None or (fact.response_kind == "decline") != (q.state == "DECLINED"):
            raise DecisionConflict("missing answer")
        _check_fact(q, fact.response_kind, fact.choice_id, fact.answer_ref, fact.draft_id)
    return q


def _check_fact(
    q: Question, response: str, choice: str | None, ref: str | None, draft_id: UUID
) -> None:
    if _TEMPLATES.get(q.question_text_ref) != (q.kind, tuple(q.choice_ids)):
        raise DecisionConflict("unknown question")
    if response == "decline" and choice is None and ref is None:
        return
    if response == "choice" and choice in q.choice_ids and ref is None:
        return
    if (
        response == "answer"
        and q.kind == "clarification"
        and choice is None
        and ref == f"draft:{draft_id}"
    ):
        return
    raise DecisionConflict("unregistered fact")


async def owner_questions(
    conn: AsyncConnection,
    *,
    project_id: UUID,
    actor_id: UUID,
    goal_id: UUID | None = None,
    question_id: UUID | None = None,
    lock: bool = False,
) -> list[Question]:
    rows = await conn.execute(
        text(f"""
            SELECT {_COLUMNS} FROM owner_decisions.questions q
            JOIN goals.goals g ON (g.project_id,g.id)=(q.project_id,q.goal_id)
            WHERE q.project_id=:project AND g.actor_id=:actor
            AND (CAST(:goal AS uuid) IS NULL OR q.goal_id=:goal)
            AND (CAST(:question AS uuid) IS NULL OR q.id=:question)
            ORDER BY q.created_at,q.id
            {"FOR UPDATE OF q" if lock else ""}
        """),
        {"project": project_id, "actor": actor_id, "goal": goal_id, "question": question_id},
    )
    questions = [Question.model_validate(dict(row)) for row in rows.mappings()]
    if question_id is not None and not questions:
        raise ScopeDenied
    return questions


async def record_answer(
    conn: AsyncConnection,
    *,
    project_id: UUID,
    actor_id: UUID,
    question_id: UUID,
    command: AnswerCommand,
    key: str,
    trace_id: UUID,
) -> AnswerReceipt | None:
    """None means expiry: caller must commit the transition before returning 410."""
    # Exclude cancellation first, then publication, then the timer's row CAS.
    await GoalsRepository(conn).lock(project_id, actor_id)
    (candidate,) = await owner_questions(
        conn, project_id=project_id, actor_id=actor_id, question_id=question_id
    )
    await _lock_plan(conn, project_id, candidate.goal_id)
    (q,) = await owner_questions(
        conn, project_id=project_id, actor_id=actor_id, question_id=question_id, lock=True
    )
    key_hash = _digest([project_id, actor_id, key])
    request_hash = _digest([project_id, actor_id, question_id, command.model_dump()])
    previous = (
        await conn.execute(
            text("""
            SELECT id,question_id,request_hash FROM owner_decisions.answers
            WHERE actor_id=:actor AND idempotency_hash=:key
        """),
            {"actor": actor_id, "key": key_hash},
        )
    ).one_or_none()
    if previous is not None:
        if (
            previous.question_id != q.id
            or previous.request_hash != request_hash
            or q.state not in ("ANSWERED", "DECLINED")
        ):
            raise DecisionConflict("idempotency conflict")
        return AnswerReceipt(answer_id=previous.id, question_id=q.id, state=q.state)
    if q.state == "EXPIRED":
        return None
    if (
        q.state != "OPEN"
        or q.version != command.expected_version
        or q.decision_digest != command.decision_digest
    ):
        raise DecisionConflict("stale or closed question")
    scope = await _scope(conn, project_id, q.goal_id, q.plan_revision, q.task_id)
    if _binding(q, scope) != q.decision_digest:
        raise DecisionConflict("binding changed")
    _check_fact(q, command.response_kind, command.choice_id, command.answer_ref, scope[2])
    decline = command.response_kind == "decline"
    closed = await _close(conn, q, "DECLINED" if decline else "ANSWERED")
    if closed.state == "EXPIRED":
        return None
    answer_id = uuid4()
    await conn.execute(
        text("""
            INSERT INTO owner_decisions.answers
                (id,question_id,actor_id,request_hash,idempotency_hash,response_kind,choice_id,answer_ref)
            VALUES (:id,:question,:actor,:request,:key,:kind,:choice,:ref)
        """),
        {
            "id": answer_id,
            "question": q.id,
            "actor": actor_id,
            "request": request_hash,
            "key": key_hash,
            "kind": command.response_kind,
            "choice": command.choice_id,
            "ref": command.answer_ref,
        },
    )
    await append_signal(conn, goal_id=q.goal_id, kind="answer", subject_ref=answer_id)
    await append_audit(
        conn,
        trace_id,
        "question_declined" if decline else "question_answered",
        "allowed",
        actor_id=actor_id,
        project_id=project_id,
        target_id=q.id,
    )
    return AnswerReceipt(
        answer_id=answer_id, question_id=q.id, state="DECLINED" if decline else "ANSWERED"
    )
