import { useState } from "react";
import { ApiError } from "../api";
import type { Question, QuestionReply } from "../api";
import { ErrorNotice, Heading, Loading, Status, TimeLeft, human, stamp, type Screen } from "./common";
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
  return <div className="screen" data-testid="question-review">
    <Heading title={question ? questionTitle(question) : "Owner question"}
      summary="Your answer stays within the goal you committed. It never approves a protected action." />
    <ErrorNotice error={info.error || mutation.error} refresh={info.refresh} />
    {info.loading && !question && <Loading />}
    {notice && <div className="notice" role="status">{notice}</div>}
    {question && <section className="panel">
      <div className="section-title"><h2>Your answer</h2><div className="actions">{question.state === "OPEN" && !expired && <TimeLeft expires={question.expires_at} />}<Status value={expired && question.state === "OPEN" ? "EXPIRED" : question.state} /></div></div>
      {question.state === "OPEN" && !expired && <>
        {question.kind === "clarification" ? <p>Reaffirm the exact committed draft. No new instructions can be added here.</p> :
          <fieldset className="choices"><legend>Choose one</legend>{question.choice_ids.map((item) => <label key={item}>
            <input type="radio" name="question-choice" value={item} checked={choice === item} onChange={() => setChoice(item)} />{human(item)}</label>)}</fieldset>}
        <div className="actions"><button className="btn btn-primary" disabled={mutation.busy || (question.kind !== "clarification" && !choice)}
          onClick={() => decide(false)}>Answer question</button><button className="btn" disabled={mutation.busy} onClick={() => decide(true)}>Decline question</button></div>
      </>}
      <div className="actions"><button className="btn" onClick={info.refresh}>Refresh from server</button>
        <button className="btn" onClick={() => navigate({ page: "goal", id: question.goal_id })}>Back to goal</button></div>
      <h3>Reference</h3>
      <dl className="facts"><div><dt>Decision digest</dt><dd><code>{question.decision_digest}</code></dd></div>
        <div><dt>Question reference</dt><dd><code>{question.question_text_ref}</code></dd></div>
        <div><dt>Version</dt><dd>{question.version}</dd></div><div><dt>Deadline</dt><dd>{stamp(question.expires_at)}</dd></div></dl>
    </section>}
  </div>;
}
