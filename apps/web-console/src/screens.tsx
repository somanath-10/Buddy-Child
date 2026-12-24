import type { OwnerRoute } from "./navigation";
import { ApprovalScreen } from "./screens/Approval";
import type { Attention } from "./screens/attention";
import type { Screen } from "./screens/common";
import { Desk } from "./screens/Desk";
import { EditDraft, NewDraft } from "./screens/Drafts";
import { GoalScreen } from "./screens/GoalDetail";
import { Goals } from "./screens/Goals";
import { Inbox } from "./screens/Inbox";
import { QuestionScreen } from "./screens/Question";
import { Settings } from "./screens/Settings";

export type OwnerScreenProps = Screen & { route: OwnerRoute; attention: Attention };

export function OwnerScreens({ api, route, project, navigate, attention }: OwnerScreenProps) {
  const props = { api, project, navigate };
  switch (route.page) {
    case "desk": return <Desk key={project.id} {...props} attention={attention} />;
    case "goals": return <Goals key={project.id} {...props} />;
    case "draft": return route.id ? <EditDraft key={project.id + route.id} id={route.id} {...props} /> : <NewDraft key={project.id} {...props} />;
    case "inbox": return <Inbox key={project.id} id={route.id} {...props} />;
    case "goal": return <GoalScreen key={project.id + route.id} id={route.id} {...props} />;
    case "question": return <QuestionScreen key={project.id + route.id} id={route.id} {...props} />;
    case "approval": return <ApprovalScreen key={project.id + route.id} id={route.id} {...props} />;
    case "settings": return <Settings key={project.id} {...props} />;
    case "notifications": return null;
  }
}
