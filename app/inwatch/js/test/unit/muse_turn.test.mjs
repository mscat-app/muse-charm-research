// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// Port of the SDK's linux/tests/test_muse_turn.py: copied from the cloud relay's
// test/unit/muse_turn.test.mjs, run against the watch copy of muse_turn.js.
// (Includes two send_and_wait cases from test_send_and_wait.py.)
import { test } from "node:test";
import assert from "node:assert/strict";
import { MuseTurn, ReplayScope, Reply, AgentStatus, TaskFinished, transcriptText, ReplyReader, replyText } from "../../src/muse_turn.js";

function event(name, messageId = null, { parent = null, session = "chat", ...payload } = {}) {
  const data = { session_id: session, ...payload };
  if (messageId !== null) data.message_id = messageId;
  if (parent !== null) data.reply_to_message_id = parent;
  return { type: "event", event: name, payload: data };
}
const sharedTurn = (opts = {}) => {
  const t = new MuseTurn("chat", opts);
  assert.deepEqual(t.acknowledge({ result: { message_id: "u1", session_id: "chat" } }), []);
  return t;
};
const sideAck = (u) => ({ result: { message_id: u, session_id: "side", is_thread: true } });
const sideTurn = (scope = null, u = "u1") => {
  const t = new MuseTurn("side", { ownsChat: true, replayScope: scope });
  assert.deepEqual(t.acknowledge(sideAck(u)), []);
  return t;
};
const R = (id, text = "", streamed = "", done = false, bound = false) => Reply(id, text, streamed, done, bound);
const replies = (t) => Object.fromEntries(t.replies);
const nowS = () => Date.now() / 1000;

test("events before the acknowledgement are held and returned in order", () => {
  const t = new MuseTurn("chat");
  assert.deepEqual(t.feed(event("delta.text_append", "r1", { parent: "u1", text: "Hel" })), []);
  assert.deepEqual(t.feed(event("delta.text_append", "r1", { parent: "u1", text: "lo" })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Hello." })), []);
  assert.deepEqual(t.acknowledge({ result: { message_id: "u1" } }), [
    R("r1", "Hel", "Hel", false, true), R("r1", "Hello", "Hello", false, true), R("r1", "Hello.", "Hello", true, true)]);
  assert.deepEqual(replies(t), { r1: R("r1", "Hello.", "Hello", true, true) });
});

test("acknowledgement teaches an unknown session", () => {
  const t = new MuseTurn();
  t.acknowledge({ message_id: "u1", session_id: "learned" });
  assert.equal(t.session_id, "learned");
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", session: "other", content: "No" })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", session: "learned", content: "Yes" })), [R("r1", "Yes", "", true, true)]);
});

test("other chats, requests and event kinds are dropped", () => {
  const t = sharedTurn();
  for (const raw of [
    event("delta.message_done", "r1", { parent: "u1", session: "phone-chat", content: "Other chat" }),
    event("delta.message_done", "r2", { parent: "someone-else", content: "Other request" }),
    event("message.assistant", "u1", { parent: "u1", role: "user", content: "My own question" }),
    event("message.tool", "t1", { parent: "u1", content: "Tool output" }),
    { type: "ack", payload: { message_id: "r3" } },
    { type: "event", event: "delta.message_done", payload: null },
  ]) assert.deepEqual(t.feed(raw), []);
  assert.deepEqual(replies(t), {});
});

test("parentless reply on a shared chat is read but not bound", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { content: "Hi" })), [R("r1", "Hi", "", true, false)]);
  assert.deepEqual(t.feed(event("delta.message_done", "r2", { parent: "r1", content: "More" })), [R("r2", "More", "", true, false)]);
});

test("parentless replies inside the ignore window stay ignored", () => {
  const t = sharedTurn({ ignoreParentlessUntil: nowS() + 60 });
  assert.deepEqual(t.feed(event("delta.message_done", "stop-answer", { content: "Stopped." })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "stop-answer", { parent: "u1", content: "Stopped." })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Answer" })), [R("r1", "Answer", "", true, true)]);
  assert.deepEqual([...t.replies.keys()], ["r1"]);
});

test("reply first seen answering another request stays dropped", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("delta.text_append", "r2", { parent: "someone-else", text: "Other " })), []);
  assert.deepEqual(t.feed(event("delta.text_append", "r2", { text: "answer" })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "r2", { parent: "r2", content: "Other answer" })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Mine" })), [R("r1", "Mine", "", true, true)]);
  assert.deepEqual([...t.replies.keys()], ["r1"]);
});

test("reply and status text lose control characters", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("agent.status", null, { parent: "u1", activity_code: "working", activity_text: "Look\x1b[2Jing\r" })), [AgentStatus("working", "Look[2Jing")]);
  assert.deepEqual(t.feed(event("delta.text_append", "r1", { parent: "u1", text: "Red \x1b[31malert\x07\n" })), [R("r1", "Red [31malert\n", "Red [31malert\n", false, true)]);
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Done\x9b\x00.\tOK\n" })), [R("r1", "Done.\tOK\n", "Red [31malert\n", true, true)]);
});

test("Japanese text and emoji survive control stripping", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", display_text: "こんにちは😀" })), [R("r1", "こんにちは😀", "", true, true)]);
});

test("replays of an earlier turn never reach the next one", () => {
  const scope = new ReplayScope();
  const first = sideTurn(scope);
  first.feed(event("task.status", null, { session: "side", task_id: "t1", status: "running" }));
  first.feed(event("delta.message_done", "r1", { session: "side", content: "First answer" }));
  first.retire();
  const second = sideTurn(scope, "u2");
  assert.deepEqual(second.feed(event("delta.message_done", "r1", { session: "side", content: "First answer" })), []);
  assert.deepEqual(second.feed(event("task.status", null, { session: "side", task_id: "t1", status: "completed" })), []);
  assert.deepEqual(second.feed(event("delta.message_done", "r9", { parent: "u1", session: "side", content: "Late" })), []);
  assert.deepEqual(second.feed(event("delta.message_done", "r2", { session: "side", content: "Second answer" })), [R("r2", "Second answer", "", true, true)]);
  assert.equal(second.task_finished, false);
});

test("retired stop request and idle events are replays", () => {
  const scope = new ReplayScope();
  scope.retireRequest({ result: { message_id: "stop-1" } });
  scope.observeIdle(event("agent.status", "w1", { session: "side", activity_code: "working" }), "side");
  const t = sideTurn(scope, "u2");
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "stop-1", session: "side", content: "Stopped" })), []);
  assert.deepEqual(t.feed(event("agent.status", "w1", { session: "side", activity_code: "working" })), []);
  assert.equal(t.busy, false);
});

test("linked status is reported as sent and unlinked status only marks busy", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("agent.status", null, { activity_code: "working", activity_text: "Searching web" })), []);
  assert.equal(t.busy, true);
  assert.deepEqual(t.feed(event("agent.status", null, { parent: "u1", activity_code: "dancing", activity_text: "Searching web" })), [AgentStatus("dancing", "Searching web")]);
  assert.equal(t.activity_code, "other");
  assert.deepEqual(t.feed(event("agent.status", null, { parent: "u1", activity_code: "idle", activity_text: 7 })), [AgentStatus("idle", null)]);
  assert.equal(t.busy, false); assert.equal(t.activity_code, "idle");
});

test("side chat status needs no parent", () => {
  const t = sideTurn();
  assert.deepEqual(t.feed(event("agent.status", null, { session: "side", activity_code: "researching", activity_text: "Comparing options" })), [AgentStatus("researching", "Comparing options")]);
});

test("task finished after the reply completes at once", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("delta.message_start", "r1", { parent: "u1" })), [R("r1", "", "", false, true)]);
  assert.equal(t.complete(t.last_activity + 10), false);
  t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Answer" }));
  assert.equal(t.complete(t.last_activity + 2.9), false);
  assert.equal(t.complete(t.last_activity + 3.01), true);
  assert.deepEqual(t.feed(event("task.status", null, { parent: "u1", status: "completed" })), [TaskFinished()]);
  assert.equal(t.complete(t.last_activity), true);
});

test("task finished before the reply waits for late text", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("task.status", null, { parent: "u1", status: "completed" })), [TaskFinished()]);
  assert.equal(t.settled(t.last_activity + 2.9), false);
  assert.equal(t.settled(t.last_activity + 3.01), true);
  assert.deepEqual(t.feed(event("delta.message_start", "r1", { parent: "u1" })), [R("r1", "", "", false, true)]);
  assert.ok(!t.settled(t.last_activity + 10) && !t.complete(t.last_activity + 10));
  t.feed(event("delta.message_done", "r1", { parent: "u1", content: " " }));
  assert.equal(t.settled(t.last_activity + 0.9), false);
  assert.equal(t.settled(t.last_activity + 1.01), true);
  assert.deepEqual(t.feed(event("task.status", null, { parent: "u1", status: "completed" })), []);
});

test("busy agent holds the turn open past the quiet period", () => {
  const t = sharedTurn();
  t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Answer" }));
  t.feed(event("agent.status", null, { parent: "u1", activity_code: "working" }));
  assert.equal(t.complete(t.last_activity + 60), false);
  t.feed(event("agent.status", null, { parent: "u1", activity_code: "idle" }));
  assert.equal(t.complete(t.last_activity + 3.01), true);
});

test("side chat turn finishes when its last running task does", () => {
  const t = sideTurn();
  assert.deepEqual(t.feed(event("task.status", null, { session: "side", task_id: "startup", status: "completed" })), []);
  t.feed(event("task.status", null, { session: "side", task_id: "root", status: "running" }));
  t.feed(event("task.status", null, { session: "side", task_id: "sub", status: "running" }));
  assert.deepEqual(t.feed(event("task.status", null, { session: "side", task_id: "sub", status: "cancelled" })), []);
  assert.ok(t.busy && !t.task_finished);
  assert.deepEqual(t.feed(event("task.status", null, { session: "side", task_id: "root", status: "completed" })), [TaskFinished()]);
  assert.ok(!t.busy && t.complete(t.last_activity));
});

test("follow-up without its own reply stays open until a later task or long quiet", () => {
  const t = sideTurn();
  t.feed(event("task.status", null, { session: "side", task_id: "t1", status: "running" }));
  t.expectFollowUp();
  t.acknowledge(sideAck("u2"), { followUp: true });
  t.feed(event("delta.message_done", "r1", { parent: "u1", session: "side", content: "Answer one" }));
  t.feed(event("task.status", null, { session: "side", task_id: "t1", status: "completed" }));
  assert.equal(t.complete(t.last_activity + 29.9), false);
  assert.equal(t.complete(t.last_activity + 30.01), true);
  t.feed(event("task.status", null, { session: "side", task_id: "t2", status: "running" }));
  assert.equal(t.complete(t.last_activity + 60), false);
  assert.deepEqual(t.feed(event("task.status", null, { session: "side", task_id: "t2", status: "completed" })), [TaskFinished()]);
  assert.equal(t.complete(t.last_activity), true);
});

test("display text waits for readiness and text after done is ignored", () => {
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("message.assistant", "r1", { parent: "u1", content: "Draft", display_text_ready: false })), [R("r1", "Draft", "", false, true)]);
  assert.deepEqual(t.feed(event("message.assistant", "r1", { parent: "u1", display_text: "Final" })), [R("r1", "Final", "", true, true)]);
  assert.deepEqual(t.feed(event("delta.text_append", "r1", { parent: "u1", text: " extra" })), [R("r1", "Final", "", true, true)]);
});

test("completed message reads its own text from a structured transcript", () => {
  const transcript = { messages: [
    { id: "r0", role: "assistant", content: [{ type: "text", text: "Prior answer" }] },
    { id: "r1", role: "assistant", content: [{ type: "text", text: "Current answer" }] }] };
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", transcript })), [R("r1", "Current answer", "", true, true)]);
});

test("abandoned reply counts as done", () => {
  const t = sharedTurn();
  t.feed(event("delta.text_append", "r1", { parent: "u1", text: "{broken" }));
  t.feed(event("task.status", null, { parent: "u1", status: "completed" }));
  assert.equal(t.complete(t.last_activity + 10), false);
  t.abandonReply("r1");
  assert.deepEqual(replies(t), { r1: R("r1", "{broken", "{broken", true, true) });
  assert.equal(t.complete(t.last_activity), true);
});

test("unusable acknowledgements are rejected", () => {
  for (const [session, ownsChat, response, problem] of [
    ["side", true, { result: { message_id: "u1", session_id: "chat", is_thread: true } }, /dedicated side chat/],
    ["side", true, { result: { message_id: "u1", session_id: "side", is_thread: false } }, /dedicated side chat/],
    ["chat", false, { message_id: "" }, /acknowledgement/],
  ]) assert.throws(() => new MuseTurn(session, { ownsChat }).acknowledge(response), problem);
});

test("held events and reply text are bounded", () => {
  const t = new MuseTurn("chat");
  for (let i = 0; i < 64; i++) t.feed(event("delta.message_start", "r1", { parent: "u1" }));
  assert.throws(() => t.feed(event("delta.message_start", "r1", { parent: "u1" })), /too many chat events/);
  assert.throws(() => sharedTurn().feed(event("delta.text_append", "r1", { parent: "u1", text: "é".repeat(33000) })), /64 KiB/);
});

test("transcript reads only assistant text", () => {
  assert.equal(transcriptText({ messages: [
    { role: "user", content: [{ type: "text", text: "Question" }] },
    { role: "tool", content: [{ type: "text", text: "Private tool data" }] },
    { role: "assistant", content: [{ type: "text", text: "Hello." }, { type: "image", text: "Do not read this" }, { type: "text", text: "Goodbye." }] }] }),
  "Hello.\nGoodbye.");
});

test("shared chat: an unrelated status does not change the turn (all parametrizations)", () => {
  for (const parentKey of ["reply_to_message_id", "parent_message_id"]) {
    for (const [name, payload] of [["task.status", { status: "completed" }], ["task.status", { status: "running" }], ["agent.status", { activity_code: "idle" }], ["agent.status", { activity_code: "working" }]]) {
      for (const finished of [false, true]) {
        const t = sharedTurn();
        t.feed(event("task.status", null, { parent: "u1", status: finished ? "completed" : "running" }));
        const before = [t.busy, t.task_finished, t.activity_code, t.last_activity];
        assert.deepEqual(t.feed(event(name, null, { [parentKey]: "another-request", ...payload })), []);
        assert.deepEqual([t.busy, t.task_finished, t.activity_code, t.last_activity], before);
        assert.equal(t.complete(t.last_activity), finished);
      }
    }
  }
});

test("shared chat: unrelated status held before ack is ignored", () => {
  const t = new MuseTurn("chat");
  t.feed(event("task.status", null, { parent: "u1", status: "running" }));
  t.feed(event("task.status", null, { parent: "another-request", status: "completed" }));
  assert.deepEqual(t.acknowledge({ message_id: "u1" }), []);
  assert.ok(t.busy && !t.task_finished);
});

test("shared chat: parentless status keeps legacy behaviour", () => {
  const t = sharedTurn();
  t.feed(event("task.status", null, { status: "running" }));
  assert.equal(t.busy, true);
  assert.deepEqual(t.feed(event("task.status", null, { status: "completed" })), [TaskFinished()]);
  assert.equal(t.complete(t.last_activity), true);
});

test("shared chat: status can reference a bound reply; a foreign parent overrides it", () => {
  let t = sharedTurn();
  t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Answer" }));
  assert.deepEqual(t.feed(event("agent.status", null, { parent: "r1", activity_code: "working" })), [AgentStatus("working", null)]);
  assert.deepEqual(t.feed(event("task.status", null, { parent: "r1", status: "completed" })), [TaskFinished()]);
  assert.equal(t.complete(t.last_activity), true);
  t = sharedTurn();
  t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Answer" }));
  t.feed(event("task.status", null, { parent: "u1", status: "running" }));
  assert.deepEqual(t.feed(event("task.status", "r1", { parent: "another-request", status: "completed" })), []);
  assert.ok(t.busy && !t.task_finished);
});

test("shared chat: unrelated status does not release a follow-up", () => {
  const t = sharedTurn();
  t.expectFollowUp();
  t.acknowledge({ message_id: "u2" }, { followUp: true });
  t.feed(event("task.status", null, { parent: "another-request", status: "completed" }));
  assert.equal(t.complete(t.last_activity + 10), false);
  assert.deepEqual(t.feed(event("task.status", null, { parent: "u2", status: "completed" })), [TaskFinished()]);
  assert.equal(t.complete(t.last_activity), true);
});

test("turn is not complete before its first acknowledgement", () => {
  const t = new MuseTurn("chat");
  t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Answer" }));
  t.feed(event("task.status", null, { parent: "u1", status: "completed" }));
  assert.ok(!t.complete(t.last_activity + 60) && !t.settled(t.last_activity + 60));
  assert.deepEqual(t.acknowledge({ message_id: "u1" }), [R("r1", "Answer", "", true, true), TaskFinished()]);
  assert.ok(t.complete(t.last_activity) && t.settled(t.last_activity + 1.01));
});

test("pending follow-up holds a finished turn open until its own answer", () => {
  const t = sharedTurn();
  t.feed(event("delta.message_done", "r1", { parent: "u1", content: "Answer one" }));
  t.feed(event("task.status", null, { parent: "u1", status: "completed" }));
  assert.ok(t.complete(t.last_activity) && t.settled(t.last_activity + 1.01));
  t.expectFollowUp();
  assert.ok(!t.complete(t.last_activity + 60) && !t.settled(t.last_activity + 60));
  assert.deepEqual(t.feed(event("delta.text_append", "r2", { parent: "u2", text: "Answer" })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "r2", { parent: "u2", content: "Answer two" })), []);
  assert.deepEqual(t.feed(event("task.status", null, { parent: "u2", status: "completed" })), []);
  assert.deepEqual(t.acknowledge({ message_id: "u2" }, { followUp: true }), [
    R("r2", "Answer", "Answer", false, true), R("r2", "Answer two", "Answer", true, true), TaskFinished()]);
  assert.equal(t.complete(t.last_activity), true);
  assert.ok(!t.settled(t.last_activity + 0.9) && t.settled(t.last_activity + 1.01));
});

test("an unready row for a done reply does not answer a follow-up", () => {
  const t = sideTurn();
  t.expectFollowUp();
  t.acknowledge(sideAck("u2"), { followUp: true });
  t.feed(event("delta.message_done", "r2", { session: "side", content: "Answer" }));
  assert.ok(t._unansweredFollowUpIds.has("u2"));
  t.feed(event("message.assistant", "r2", { parent: "u2", session: "side", content: "Answer", display_text_ready: false }));
  assert.ok(t._unansweredFollowUpIds.has("u2"));
  t.feed(event("message.assistant", "r2", { parent: "u2", session: "side", display_text: "Answer" }));
  assert.ok(!t._unansweredFollowUpIds.has("u2"));
});

test("a lone surrogate reads the same held or not", () => {
  const a = new MuseTurn("chat");
  a.acknowledge({ result: { message_id: "u1" } });
  assert.deepEqual(a.feed(event("delta.text_append", "r1", { parent: "u1", text: "Done \ud83c" })), [R("r1", "Done ", "Done ", false, true)]);
  const b = new MuseTurn("chat");
  assert.deepEqual(b.feed(event("delta.text_append", "r1", { parent: "u1", text: "Done \ud83c" })), []);
  assert.deepEqual(b.acknowledge({ result: { message_id: "u1" } }), [R("r1", "Done ", "Done ", false, true)]);
});

// ---- service._ReplyReader (test_send_and_wait.py shapes) -------------------

function ev2(name, messageId = null, { parent = null, session = "main", ...payload } = {}) {
  const data = { session_id: session, ...payload };
  if (messageId !== null) data.message_id = messageId;
  if (parent !== null) data.parent_message_id = parent;
  return { type: "event", event: name, payload: data };
}
const NOTE = { type: "event", event: "message.user", payload: { session_id: "main", message_id: "u1", role: "user", text: "what is 2 + 2?" } };
const ANSWER = [NOTE, ev2("agent.status", null, { activity_code: "thinking" }), ev2("delta.message_start", "r1"),
  ev2("delta.text_append", "r1", { parent: "r1", text: "Four" }), ev2("delta.text_append", "r1", { parent: "r1", text: "." }),
  ev2("delta.message_done", "r1", { display_text: "Four." }), ev2("task.status", null, { status: "completed" }),
  ev2("agent.status", null, { activity_code: "idle" })];

test("ReplyReader: the main-chat answer after the request's own message.user", () => {
  const r = new ReplyReader(new MuseTurn(null));
  for (const e of ANSWER.slice(0, 3)) r.take(e); // held until the ack
  r.acknowledge({ message_id: "u1", session_id: "main" });
  for (const e of ANSWER.slice(3)) r.take(e);
  assert.equal(replyText(r.turn), "Four.");
  assert.ok(r.turn.complete(r.turn.last_activity) && r.turn.settled(r.turn.last_activity + 1.01));
});

test("ReplyReader: a reply to another message is not the answer", () => {
  const r = new ReplyReader(new MuseTurn(null));
  r.acknowledge({ message_id: "u1", session_id: "main" });
  for (const e of [NOTE, ev2("delta.message_start", "other", { parent: "someone-else" }),
    ev2("delta.text_append", "other", { parent: "other", text: "Not yours" }),
    ev2("delta.message_done", "other", { display_text: "Not yours" }),
    ev2("message.assistant", "elsewhere", { session: "side", display_text: "Wrong chat" }), ...ANSWER.slice(1)]) r.take(e);
  assert.equal(replyText(r.turn), "Four.");
});

test("ReplyReader: another message.user closes the answer; repeated seq is dropped", () => {
  const r = new ReplyReader(new MuseTurn(null));
  r.acknowledge({ message_id: "u1", session_id: "main" });
  r.take({ ...NOTE, seq: 1 });
  r.take({ ...ev2("delta.message_done", "r1", { display_text: "Mine" }), seq: 5 });
  r.take({ ...ev2("delta.message_done", "r1", { display_text: "Replayed" }), seq: 5 });
  r.take({ type: "event", event: "message.user", seq: 2, payload: { session_id: "main", message_id: "u9", role: "user" } });
  r.take({ ...ev2("delta.message_done", "r7", { display_text: "Someone else's" }), seq: 6 });
  assert.equal(replyText(r.turn), "Mine");
});

test("the user's own row (a voice note's transcription) is never taken as a reply", () => {
  // watch 2026-12-13: Muse once answered by repeating the question
  const t = sharedTurn();
  assert.deepEqual(t.feed(event("delta.message_done", "u1", { content: "Q1?\n[file:audio/wav voice_note.wav]" })), []);
  assert.deepEqual(t.feed(event("message.assistant", "u1", { display_text: "Q1?" })), []);
  assert.deepEqual(t.feed(event("delta.message_done", "r1", { parent: "u1", content: "A1." })), [R("r1", "A1.", "", true, true)]);
  assert.equal(replyText(t), "A1.");
  const s = sideTurn();
  assert.deepEqual(s.feed(event("delta.message_done", "u1", { session: "side", content: "echo" })), []);
});
