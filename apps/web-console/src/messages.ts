import { ApiError } from "./api";

export function errorText(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 0) return "No response was confirmed. Check the server state before continuing.";
    if (error.status === 401) return "The owner session expired or is invalid. Sign in again.";
    if (error.status === 403 && error.code === "ORIGIN_DENIED") return "This console origin is not allowed by the local gateway.";
    if (error.status === 403 || error.status === 404) return "This record is unavailable in the selected project.";
    if (error.code === "DRAFT_REQUEST_PENDING") return "Buddy has not confirmed this draft. Retry the same request to check its status; don’t start a duplicate.";
    if (error.status === 409) {
      if (error.code === "GOAL_INTENT_UNSUPPORTED") return "The local runner supports repository review only. Edit the draft before committing.";
      if (error.code === "GOAL_TARGET_UNAVAILABLE") return "This repository target is not available to the local runner. Edit the draft to use a configured target.";
      if (error.code === "GOAL_CRITERIA_UNSUPPORTED") return "These criteria are not supported by the local runner. Edit the draft before committing.";
      if (error.code === "GOAL_RUNTIME_UNAVAILABLE") return "The local goal runner is unavailable. The draft was not committed.";
      return "The record changed or the request conflicts with current state. Refresh and review it again.";
    }
    if (error.status === 410) return "This request expired or was invalidated. No new decision was accepted.";
    if (error.code === "GOAL_ADMISSION_FULL") return "This project has reached its limit of unfinished goals. An existing goal must finish or be cancelled before this one can start; waiting alone won’t help.";
    if (error.status === 429) return "The local gateway is limiting requests. Wait before refreshing.";
    if (error.code === "MODEL_INPUT_LIMIT") return "This text is too long for the model. Trying again will not help.";
    if (error.status === 422 || error.status === 400) return "The server did not accept that input. Check the fields.";
    if (error.code === "QUESTION_PREVIEW_UNVERIFIED") return "The question could not be verified. No answer was sent.";
    if (error.code === "QUESTION_ANSWER_UNCONFIRMED") return "Buddy did not confirm this exact answer. Check the current question state.";
    if (error.code === "ACTION_PREVIEW_UNVERIFIED") return "The action preview could not be verified. No decision was sent.";
    if (error.code === "ACTION_DECISION_UNCONFIRMED") return "The server did not confirm this exact decision. Review the current action before trying again.";
    if (error.code === "TARGET_RELEASE_UNCONFIRMED") return "The server did not confirm this target release. Refresh to see the current state.";
    if (error.code === "ACTION_RECEIPT_UNVERIFIED") return "This execution receipt could not be matched to the exact action.";
    if (error.code === "ARTIFACT_PROOF_MISMATCH") return "The downloaded bytes do not match the verified artifact. No preview was shown.";
    if (error.code === "ARTIFACT_NOT_TEXT") return "These verified bytes are not plain UTF-8 text; no executable preview is offered.";
    if (error.code === "MODEL_CAPACITY_BUSY") return "Buddy is busy with other requests, so nothing was started. Try the same request again shortly.";
    if (error.code === "MODEL_BUDGET_DENIED") return "This project’s model spending cap was reached, so the model was not called. A new attempt can work once earlier use falls outside the cap’s period.";
    if (error.code.startsWith("MODEL_")) return "The model could not complete this request, and that result is final. Trying again starts a new attempt.";
    if (error.status >= 500) return "This part of the local service is unavailable. Try refreshing.";
  }
  return "This view could not load. Try refreshing from the server.";
}
