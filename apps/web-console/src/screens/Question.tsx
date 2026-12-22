import { useState } from "react";
import { ApiError } from "../api";
import type { Question, QuestionReply } from "../api";
import { ErrorNotice, Heading, Loading, Status, human, stamp, type Screen } from "./common";
import { useDeadline, useMutation, useResource } from "./resource";

const QUESTION_TITLES: Record<string, string> = {
  confirm_fixture_scope: "Confirm the committed fixture scope",
  clarify_fixture_scope: "Clarify the committed draft",
  review_fixture_evidence: "Review the verification evidence",
};
export function questionTitle(question: Question) { return QUESTION_TITLES[question.question_text_ref] ?? "Owner decision requested"; }

export function QuestionScreen({ api, project, navigate, id }: Screen & { id: string }) {
  const info = useResource(project.id + id, (signal) => api.question(project.id, id, signal));
  const mutation = useMutation();
  const [choice, setChoice] = useState("");
  const [notice, setNotice] = useState("");
  const question = info.data;
  const expired = useDeadline(question?.expires_at);
  function decide(decline: boolean) {
    if (!question || question.state !== "OPEN" || expired || (!decline && question.kind !== "clarification" && !question.choice_ids.includes(choice))) return;
    const reply: QuestionReply = decline ? { kind: "decline" }
      : question.kind === "clarification" ? { kind: "reaffirm" } : { kind: "choice", choice };
    const scope = "question:" + question.question_id + ":" + question.version + ":" + JSON.stringify(reply);
    setNotice("");
    void mutation.run(scope, ({ key }) => api.answer(project.id, id, question, reply, key), receipt => {
      setNotice(receipt.state === "ANSWERED" ? "Answer recorded. It does not approve a protected action." : "Question declined.");
      info.refresh();
    }, error => {
      if (error instanceof ApiError && ([409, 410].includes(error.status) || error.code === "QUESTION_ANSWER_UNCONFIRMED")) info.refresh();
    }, error => error.code === "QUESTION_ANSWER_UNCONFIRMED");
  }
  return <div className="screen stack" data-testid="question-review">
    <Heading eyebrow="Owner question · not approval" title={question ? questionTitle(question) : "Owner question"}
      summary="A question can resolve intent only within the committed scope. It cannot authorize an external action." />
    <ErrorNotice error={info.error || mutation.error} refresh={info.refresh} />
    {info.loading && !question && <Loading />}
    {notice && <div className="notice" role="status">{notice}</div>}
    {question && <section className="panel stack">
      <div className="section-title"><h2>Question review</h2><Status value={expired && question.state === "OPEN" ? "EXPIRED" : question.state} /></div>
      <dl className="meta-grid"><div><dt>Decision digest</dt><dd><code>{question.decision_digest}</code></dd></div>
        <div><dt>Question reference</dt><dd><code>{question.question_text_ref}</code></dd></div>
        <div><dt>Version</dt><dd>{question.version}</dd></div><div><dt>Deadline</dt><dd>{stamp(question.expires_at)}</dd></div></dl>
      {question.state === "OPEN" && !expired && <>
        {question.kind === "clarification" ? <p>Reaffirm the exact committed draft. No new instructions can be added here.</p> :
          <><label htmlFor="question-choice">Your choice</label><select id="question-choice" value={choice} onChange={(event) => setChoice(event.target.value)}>
            <option value="">Choose a response</option>{question.choice_ids.map((item) => <option key={item} value={item}>{human(item)}</option>)}</select></>}
        <div className="actions"><button className="btn btn-primary" disabled={mutation.busy || (question.kind !== "clarification" && !choice)}
          onClick={() => decide(false)}>Answer question</button><button className="btn" disabled={mutation.busy} onClick={() => decide(true)}>Decline question</button></div>
      </>}
      <div className="actions"><button className="btn" onClick={info.refresh}>Refresh from server</button>
        <button className="btn" onClick={() => navigate({ page: "goal", id: question.goal_id })}>Back to goal</button></div>
    </section>}
  </div>;
}
