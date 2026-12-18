import type { QueryCache, Query } from "@tanstack/react-query";
import { mailKeys } from "./mailKeys.ts";
import type { MessageDetail } from "./types";

// The ordinary query GC timer bounds age, but many large bodies can be opened
// within five minutes. Budget UTF-16 code units, independent of engine storage.
const MAX_BODY_UNITS = 8 * 1024 * 1024;
const MAX_INACTIVE = 50;

export function limitBodyCache(cache: QueryCache) {
  const inactive = new Map<Query, number>();
  let total = 0;
  return cache.subscribe(({ type, query }) => {
    const [scope, kind] = query.queryKey;
    if (scope !== mailKeys.messages[0] || kind !== "detail") return;
    if (type !== "removed" && type !== "observerAdded" &&
        type !== "observerRemoved" && type !== "updated") return;

    total -= inactive.get(query) ?? 0;
    inactive.delete(query);
    // A session reset can remove a query before its observer unmounts.
    if (type === "removed" || cache.get(query.queryHash) !== query ||
        query.getObserversCount() || query.state.fetchStatus !== "idle") return;
    const data = query.state.data as MessageDetail | undefined;
    if (!data) return;
    const units = (data.html_body?.length ?? 0) + (data.text_body?.length ?? 0);
    inactive.set(query, units);
    total += units;
    for (const oldest of inactive.keys()) {
      if (total <= MAX_BODY_UNITS && inactive.size <= MAX_INACTIVE) break;
      // The synchronous removal event also updates the budget.
      cache.remove(oldest);
    }
  });
}
