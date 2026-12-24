import { useEffect, useRef, useState } from "react";
import type { InboxItem, Suggestion } from "../api";
import { INBOX_SEARCH_PAGES, canSuggest, findInboxItem, type InboxSearch } from "../logic";
import { ErrorNotice, Heading, Listing, Status, Time, human, type Screen } from "./common";
import { useMutation, useResource, type Resource } from "./resource";

export function Inbox({ api, project, navigate, id }: Screen & { id?: string }) {
  const [cursor, setCursor] = useState<string>();
  const page = useResource(project.id + (cursor ?? ""), (signal) => api.inbox(project.id, cursor, signal));
  const onPage = page.data?.items.find((entry) => entry.id === id);
  const seen = useRef<InboxItem | undefined>(undefined);
  if (onPage && !page.loading) seen.current = onPage;
  else if (seen.current?.id !== id) seen.current = undefined;
  const known = onPage ?? seen.current;
  // A deep link, or a reload after paging away, can name an item outside the visible page.
  const search = useResource(project.id + ":search:" + (id ?? ""), (signal): Promise<InboxSearch> => id
    ? findInboxItem(id, cursor ? undefined : page.data?.next_cursor, (next) => api.inbox(project.id, next, signal))
    : Promise.resolve({ exhausted: false }), { enabled: Boolean(id) && !known && !page.loading });
  const reload = page.refresh;
  const opened = useRef(id);
  useEffect(() => {
    if (opened.current === id) return;
    opened.current = id;
    if (id) reload();
  });
  function reloadInbox() { seen.current = undefined; reload(); }
  return <div className="screen">
    <Heading title="Inbox" summary="Messages from outside. Buddy treats them as information, never as instructions." />
    <ErrorNotice error={page.error} refresh={page.refresh} />
    <div className="split">
    <section className="panel"><h2>Received</h2>
      <Listing resource={page} items={(data) => data.items} empty={cursor ? "No inbox items on this page." : "No inbox items in this project."}>
        {(data) => <ul className="rows">{data.items.map((item) => <li className="row" key={item.id} data-selected={item.id === id}>
          <div><strong>{human(item.channel)} · {item.provider}</strong><p><Time value={item.received_at} />{item.attachment_count > 0 && " · " + item.attachment_count + (item.attachment_count === 1 ? " attachment" : " attachments")}</p></div>
          <Status value={item.status} /><button className="btn" onClick={() => navigate({ page: "inbox", id: item.id })}>Review inbox item</button>
        </li>)}</ul>}</Listing>
      <div className="actions">{cursor && <button className="btn" onClick={() => setCursor(undefined)}>First page</button>}
        {page.data?.next_cursor && <button className="btn" onClick={() => setCursor(page.data?.next_cursor ?? undefined)}>Next page</button>}</div>
    </section>
    {id && <InboxReview key={project.id + id} api={api} project={project} navigate={navigate} id={id}
      item={known ?? search.data?.item} search={search} reloadInbox={reloadInbox} />}
    </div>
  </div>;
}

function InboxReview({ api, project, navigate, id, item, search, reloadInbox }: Screen & {
  id: string; item?: InboxItem; search: Resource<InboxSearch>; reloadInbox: () => void;
}) {
  const suggestions = useResource(project.id + id, (signal) => api.suggestions(project.id, id, signal));
  const mutation = useMutation();
  function refresh() { reloadInbox(); suggestions.refresh(); }
  function review(value: Suggestion, decision: "accept" | "dismiss") {
    void mutation.run(decision + value.id + ":" + value.version, ({ key }) => api.decideSuggestion(project.id, value, decision, key), (receipt) => {
      if (receipt.draft_id) navigate({ page: "draft", id: receipt.draft_id });
      else refresh();
    });
  }
  return <section className="panel"><h2>Review inbox item</h2>
    <p className="muted">Buddy summarized this message. Keep it as a draft you can edit, or dismiss it.</p>
    {!item && (search.loading ? <p role="status" className="empty">Looking for this item in the inbox…</p>
      : search.error ? <ErrorNotice error={search.error} refresh={refresh} />
        : <p className="notice" role="status">{search.data?.exhausted
          ? "This item is no longer in this project’s inbox, so a draft cannot be suggested from it."
          : "This item is not in the newest " + INBOX_SEARCH_PAGES * 20 + " inbox entries. Page to it in the list above to suggest a draft."}</p>)}
    {item && canSuggest(item, suggestions) && <div className="actions"><button className="btn btn-primary" disabled={mutation.busy}
      onClick={() => void mutation.run("suggest:" + item.id + ":" + item.version, () => api.suggest(project.id, item), refresh)}>Suggest draft</button></div>}
    <ErrorNotice error={mutation.error || suggestions.error} refresh={refresh} />
    <Listing resource={suggestions} items={(data) => data.items} empty={item?.status === "SUMMARIZED"
      ? "No current suggestions. Earlier suggestions for this item have expired." : "No reviewed suggestions for this item."}>
      {(data) => data.items.map((value) => <article className="preview" data-testid="inbox-suggestion" key={value.id}>
        <div className="section-title"><p className="muted">Untrusted source · <code>{value.source_ref}</code></p><Status value={value.status} /></div>
        <p className="quote">{value.summary}</p>
        {value.status === "SUGGESTED" && <div className="actions">
          <button className="btn btn-primary" disabled={mutation.busy} onClick={() => review(value, "accept")}>Accept to draft</button>
          <button className="btn" disabled={mutation.busy} onClick={() => review(value, "dismiss")}>Dismiss suggestion</button>
        </div>}
      </article>)}</Listing>
  </section>;
}
