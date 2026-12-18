export type OwnerRoute =
  | { page: "desk" | "goals" | "notifications" | "settings" }
  | { page: "draft" | "inbox"; id?: string }
  | { page: "goal" | "question" | "approval"; id: string };
export type Navigate = (route: OwnerRoute) => void;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function routeHref(route: OwnerRoute): string {
  return "#" + route.page + ("id" in route && route.id && UUID.test(route.id) ? "/" + route.id : "");
}

export function parseRoute(hash: string): OwnerRoute {
  const parts = hash.slice(1).split("/");
  const [page, id] = parts;
  if (parts.length > 2 || (id !== undefined && !UUID.test(id))) return { page: "desk" };
  if (page === "draft" || page === "inbox") return id ? { page, id } : { page };
  if (page === "goal" || page === "question" || page === "approval") return id ? { page, id } : { page: "desk" };
  if (!id && (page === "goals" || page === "notifications" || page === "settings")) return { page };
  return { page: "desk" };
}
