# References and rationale
Primary input: user-supplied Buddy + child-ai Target Architecture diagram (800×533) and LinkedIn post. It specifies roles/boundaries, L0 shadow, L1–L3 deferred, Researcher and Comms off, experimental developmental blueprint outside Buddy. It does not provide actual code, endpoint definitions, exact stack, budgets, database schema, learning algorithm or operational benchmarks. All these are engineering recommendations in this handbook.

Study official docs before implementing and pin compatible releases. Key references checked during planning:
- Temporal workflow determinism: https://docs.temporal.io/workflow-definition
- Temporal Activity definition, timeouts and heartbeats: https://docs.temporal.io/activity-definition
- Temporal retry/error handling and idempotency: https://docs.temporal.io/develop/python/best-practices/error-handling
- Temporal replay testing: https://docs.temporal.io/develop/python/best-practices/testing-suite
- Temporal workflow versioning: https://docs.temporal.io/develop/python/workflows/versioning
- PostgreSQL transaction isolation: https://www.postgresql.org/docs/current/transaction-iso.html
- AWS transactional outbox pattern: https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html
- OWASP excessive agency: https://genai.owasp.org/llmrisk/llm062025-excessive-agency/
- OWASP prompt injection: https://genai.owasp.org/llm2026/llm012026-prompt-injection/
- GitHub REST pull request API and endpoint permissions: https://docs.github.com/en/rest/pulls/pulls
- Continual learning survey: https://arxiv.org/abs/2302.00487

Additional study resources (verify exact APIs/versions before coding):
- FastAPI: https://fastapi.tiangolo.com/
- Pydantic: https://docs.pydantic.dev/
- SQLAlchemy: https://docs.sqlalchemy.org/
- Alembic: https://alembic.sqlalchemy.org/
- Open Policy Agent: https://www.openpolicyagent.org/docs/
- Docker security: https://docs.docker.com/engine/security/
- gVisor: https://gvisor.dev/docs/
- MinIO: https://min.io/docs/minio/linux/index.html
- OpenTelemetry: https://opentelemetry.io/docs/
- scikit-learn metrics: https://scikit-learn.org/stable/modules/model_evaluation.html
- Sutton & Barto, Reinforcement Learning introduction: http://incompleteideas.net/book/the-book-2nd.html
- Expo: https://docs.expo.dev/

Key caveats: domain allowlists alone are insufficient; sandbox strength must be tested; policy and execution claims do not prove atomic remote effects; approvals cannot undo already-dispatched network calls; shadow data cannot independently establish causal strategy improvement; a statistical learner does not equal human-level continual intelligence. No live official product API interactions were performed for this handbook.
