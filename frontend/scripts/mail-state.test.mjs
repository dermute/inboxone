import assert from "node:assert/strict";
import { test } from "node:test";
import { applyCountActions, projectAccounts, projectMessages, selectVisibleMessages } from "../src/store/mailProjection.ts";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { limitBodyCache } from "../src/api/bodyCache.ts";
import { mailKeys } from "../src/api/mailKeys.ts";

const first = { id: 1, account_id: 1, folder_id: 10, is_seen: false };
const second = { id: 2, account_id: 2, folder_id: 20, is_seen: false };
const accounts = [
  { id: 1, folders: [{ id: 10, unread_count: 1 }] },
  { id: 2, folders: [{ id: 20, unread_count: 1 }] },
];
const firstBase = { count: 1, allSeen: false, seen: new Map([[1, false]]) };
const secondBase = { count: 1, allSeen: false, seen: new Map([[2, false]]) };
const state = (work = [], undo = [], countBases = [[10, firstBase], [20, secondBase]]) =>
  ({ accounts: new Map(work), undo: new Map(undo), countBases: new Map(countBases) });
const seen = (message, value) => ({ message, kind: "seen", seen: value });
const counts = (data, queue) => projectAccounts(data, queue).map((account) => account.folders[0].unread_count);

test("rapid toggles project the last intent even if live data already includes the running operation", () => {
  const running = seen(first, true);
  const pending = seen(first, false);
  const live = [{ id: 1, folders: [{ id: 10, unread_count: 0 }] }, accounts[1]];
  const queue = state([[1, { running: [running], pending: [pending] }]]);
  assert.deepEqual(counts(live, queue), [1, 1]);
  assert.equal(projectMessages([{ ...first, is_seen: true }], queue)[0].is_seen, false);

  const committed = applyCountActions(10, firstBase, [running]);
  const afterReply = state([[1, { running: [], pending: [pending] }]], [], [[10, committed]]);
  assert.deepEqual(counts(live, afterReply), [1, 1]);
  assert.equal(firstBase.seen.get(1), false, "projection keeps the prior snapshot immutable");
});

test("delete and undo remove and restore only the intended row and unread count", () => {
  const reserved = state([], [[1, { message: first }], [2, { message: second }]]);
  assert.deepEqual(projectMessages([first, second], reserved), []);
  assert.deepEqual(counts(accounts, reserved), [0, 0]);

  const afterUndo = state([], [[2, { message: second }]]);
  assert.deepEqual(projectMessages([first, second], afterUndo), [first]);
  assert.deepEqual(counts(accounts, afterUndo), [1, 0]);
});

test("failed work rolls back independently of success in another account", () => {
  const queue = state([[1, { running: [seen(first, true)], pending: [] }],
    [2, { running: [seen(second, true)], pending: [] }]]);
  assert.deepEqual(counts(accounts, queue), [0, 0]);

  const committed = applyCountActions(20, secondBase, [seen(second, true)]);
  const server = [accounts[0], { id: 2, folders: [{ id: 20, unread_count: committed.count }] }];
  assert.deepEqual(counts(server, state()), [1, 0]);
  assert.deepEqual(projectMessages([first, { ...second, is_seen: true }], state()).map((row) => row.is_seen), [false, true]);
});

test("visible unread rows are unique and limited to the active folder scope", () => {
  const localRead = { ...first, id: 3, is_seen: true };
  const queue = state([[1, { running: [], pending: [seen(localRead, false)] }]]);
  const rows = selectVisibleMessages(
    [{ items: [first] }, { items: [first, second] }],
    [{ items: [localRead] }],
    new Set([10]),
    true,
    queue,
  );
  assert.deepEqual(rows.map(({ id, is_seen }) => [id, is_seen]), [[3, false], [1, false]]);
});

test("rapid reading bounds inactive bodies without evicting open mail or summaries", () => {
  const client = new QueryClient();
  limitBodyCache(client.getQueryCache());
  const key = mailKeys.detail;
  const observer = new QueryObserver(client, { queryKey: key(1), enabled: false });
  const close = observer.subscribe(() => {});
  client.setQueryData(key(1), { text_body: "a".repeat(9 * 1024 * 1024) });
  client.setQueryData(mailKeys.local({}, ""), { pages: [] });
  for (let id = 2; id <= 101; id++) {
    client.setQueryData(key(id), { html_body: "x".repeat(512 * 1024) });
  }
  assert.equal(client.getQueryCache().getAll().length, 18);
  assert.ok(client.getQueryData(key(1)));
  assert.ok(client.getQueryData(key(101)));
  assert.ok(client.getQueryData(mailKeys.local({}, "")));
  close();
  assert.equal(client.getQueryData(key(1)), undefined);
  const removed = new QueryObserver(client, { queryKey: key(101), enabled: false });
  const unmount = removed.subscribe(() => {});
  client.clear();
  unmount();
  for (let id = 1; id <= 51; id++) client.setQueryData(key(id), { text_body: "hello" });
  assert.equal(client.getQueryCache().getAll().length, 50);
  assert.equal(client.getQueryData(key(1)), undefined);
  client.clear();
});