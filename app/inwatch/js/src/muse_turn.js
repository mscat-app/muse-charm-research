// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// One request sent to Muse, followed through its chat event stream.
// A faithful JS port of the Muse Gadgets SDK's
//   linux/src/musegadget/muse_turn.py  (MuseTurn, ReplayScope, transcript_text)
//   linux/src/musegadget/service.py    (_ReplyReader, _reply_text, send_and_wait's loop)
// (Apache-2.0, Meta). Times are seconds from ``clock()`` (monotonic in Python).
// Copied from the cloud relay (muse-app/cloud/src/muse_turn.js); only the
// TextEncoder use was replaced for the watch (QuickJS has no TextEncoder).

import { utf8Length } from "./bytes.js";

export const REPLY_QUIET_S = 3.0;
export const DETAIL_REPLY_QUIET_S = 30.0;
export const EMPTY_REPLY_GRACE_S = 1.0;

const ACTIVITY_CODES = new Set(["working", "responding", "idle", "online", "thinking", "researching",
  "planning", "listening", "speaking", "processing", "generating", "executing"]);
const TERMINAL = new Set(["completed", "failed", "errored", "cancelled", "canceled"]);
const STATUS_EVENTS = ["agent.status", "task.status"];
const MESSAGE_EVENTS = ["delta.message_start", "delta.text_append", "delta.message_done", "message.assistant"];
const MAX_ID_BYTES = 512;
const MAX_PENDING_EVENTS = 64;
const MAX_TEXT_BYTES = 64 * 1024;
const MAX_MESSAGES = 32;
const MAX_OBSERVED_IDS = 256;
const MAX_IGNORED_MESSAGES = 256;
const CONTROL_CHARACTERS = /[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]/gu;

const utf8Len = utf8Length; // TextEncoder-compatible byte count (lone surrogates count 3)
const isStr = (v) => typeof v === "string";
const isDict = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
export const stripControls = (s) => s.replace(CONTROL_CHARACTERS, "");
export const defaultClock = () => Date.now() / 1000;

export const Reply = (message_id, text = "", streamed = "", done = false, bound = false) =>
  ({ type: "reply", message_id, text, streamed, done, bound });
export const AgentStatus = (activity_code, activity_text) => ({ type: "status", activity_code, activity_text });
export const TaskFinished = () => ({ type: "finished" });

export function transcriptText(value, messageId = null) {
  if (isStr(value)) return value;
  if (!isDict(value)) return "";
  const messages = value.messages ?? [];
  if (!Array.isArray(messages)) return "";
  let assistants = messages.filter((m) => isDict(m) && m.role === "assistant");
  if (messageId !== null) assistants = assistants.filter((m) => m.id === messageId);
  if (!assistants.length) return "";
  const content = assistants[assistants.length - 1].content ?? [];
  if (!Array.isArray(content)) return "";
  return content.filter((i) => isDict(i) && i.type === "text" && isStr(i.text)).map((i) => i.text).join("\n");
}

function updateReply(reply, name, payload) {
  let { text, streamed, done } = reply;
  if (name === "delta.text_append" && payload.text && !done) {
    if (isStr(payload.text)) {
      const delta = stripControls(payload.text);
      text += delta; streamed += delta;
    }
  }
  if (name === "delta.message_done" || name === "message.assistant") {
    let completed = payload.display_text;
    if (!isStr(completed)) {
      const transcript = payload.transcript;
      completed = isStr(transcript) ? transcript : transcriptText(transcript, reply.message_id);
      if (!completed && !isStr(transcript)) completed = payload.content;
    }
    if (isStr(completed)) text = stripControls(completed);
    if (name === "delta.message_done" || payload.display_text_ready !== false) done = true;
  }
  const out = Reply(reply.message_id, text, streamed, done, reply.bound);
  if (utf8Len(text) > MAX_TEXT_BYTES || utf8Len(streamed) > MAX_TEXT_BYTES) throw new Error("Muse returned more than 64 KiB of reply text");
  return out;
}

const key = (kind, v) => `${kind}\u0000${v}`;

export class ReplayScope {
  constructor(limit = 2048) { this.limit = limit; this.ids = new Set(); this.order = []; }

  static eventIds(event, includeParents = true) {
    const payload = event.payload;
    if (!isDict(payload)) return new Set();
    const result = new Set();
    const keys = ["message_id", "id", "task_id", ...(includeParents ? ["reply_to_message_id", "parent_message_id"] : [])];
    for (const k of keys) {
      const v = payload[k];
      if (isStr(v) && v) {
        if (v.length > MAX_ID_BYTES) throw new Error("Muse returned an oversized chat identifier");
        result.add(key(k === "task_id" ? "task" : "message", v));
      }
    }
    const v = event.message_id;
    if (isStr(v) && v) {
      if (v.length > MAX_ID_BYTES) throw new Error("Muse returned an oversized chat identifier");
      result.add(key("message", v));
    }
    return result;
  }

  retire(ids) {
    for (const id of ids) if (!this.ids.has(id)) { this.ids.add(id); this.order.push(id); }
    while (this.order.length > this.limit) this.ids.delete(this.order.shift());
  }

  retireRequest(response) { this.retire([...acknowledgedMessageIds(response)].map((v) => key("message", v))); }

  observeIdle(event, sessionId) {
    const p = event.payload;
    if (event.type === "event" && isDict(p) && sessionId && (p.session_id || event.session_id) === sessionId
      && [...STATUS_EVENTS, ...MESSAGE_EVENTS].includes(event.event)) this.retire(ReplayScope.eventIds(event));
  }
}

export function acknowledgedMessageIds(response) {
  const result = "result" in response ? response.result : response;
  if (!isDict(result)) throw new Error("Muse returned an invalid chat acknowledgement");
  const ids = new Set();
  for (const k of ["message_id", "reply_to_message_id"]) if (isStr(result[k]) && result[k]) ids.add(result[k]);
  if (!ids.size) throw new Error("Muse chat acknowledgement omitted the user message ID");
  return ids;
}

export class MuseTurn {
  constructor(sessionId = null, { ownsChat = false, replayScope = null, ignoreParentlessUntil = 0, clock = defaultClock } = {}) {
    this.session_id = sessionId;
    this.owns_chat = ownsChat;
    this.acknowledged = false;
    this.busy = false;
    this.task_finished = false;
    this.activity_code = null;
    this.clock = clock;
    this.last_activity = clock();
    this._replayScope = replayScope;
    this._ignoreParentlessUntil = ignoreParentlessUntil;
    this._userIds = new Set();
    this._replies = new Map();
    this._pending = [];
    this._pendingTextBytes = 0;
    this._observedIds = new Set();
    this._runningTaskIds = new Set();
    this._unansweredFollowUpIds = new Set();
    this._followUpTaskIds = new Set();
    this._ignoredMessages = new Map();
  }

  get replies() { return this._replies; }

  acknowledge(response, { followUp = false } = {}) {
    const userIds = acknowledgedMessageIds(response);
    if (this.owns_chat && [...userIds].some((v) => v.length > MAX_ID_BYTES)) throw new Error("Muse returned an oversized chat identifier");
    const result = "result" in response ? response.result : response;
    if (followUp) {
      for (const v of userIds) { this._userIds.add(v); this._unansweredFollowUpIds.add(v); }
      this.task_finished = false;
      this.last_activity = this.clock();
    } else {
      this._userIds = new Set(userIds);
    }
    const ackSession = result.session_id;
    if (this.owns_chat && (!this.session_id || ackSession !== this.session_id || result.is_thread !== true)) {
      throw new Error("Muse did not acknowledge the gadget's dedicated side chat");
    }
    if (this.session_id === null && isStr(ackSession)) this.session_id = ackSession;
    this.acknowledged = true;
    const held = [];
    const pending = this._pending;
    this._pending = []; this._pendingTextBytes = 0;
    for (const ev of pending) held.push(...this.feed(ev));
    return held;
  }

  expectFollowUp() { this.acknowledged = false; }

  feed(event) {
    if (event.type !== "event") return [];
    const payload = event.payload;
    if (!isDict(payload)) return [];
    const eventSession = payload.session_id || event.session_id;
    if (this.owns_chat) {
      if (!this.session_id || eventSession !== this.session_id) return [];
      const identifiers = ReplayScope.eventIds(event);
      if (this._replayScope !== null) {
        const own = ReplayScope.eventIds(event, false);
        for (const id of own) if (this._replayScope.ids.has(id)) return [];
        const authorized = new Set([...this._userIds].map((v) => key("message", v)));
        if (this.acknowledged) {
          for (const id of identifiers) if (!own.has(id) && !authorized.has(id) && this._replayScope.ids.has(id)) return [];
        }
      }
      for (const id of identifiers) this._observedIds.add(id);
      if (this._observedIds.size > MAX_OBSERVED_IDS) throw new Error("Muse returned too many activity identifiers for one turn");
    }
    if (eventSession && this.session_id && eventSession !== this.session_id) return [];
    if (!this.acknowledged) {
      if (this._pending.length >= MAX_PENDING_EVENTS) throw new Error("too many chat events before Muse acknowledged the turn");
      for (const k of ["text", "display_text", "content", "transcript"]) if (isStr(payload[k])) this._pendingTextBytes += utf8Len(payload[k]);
      if (this._pendingTextBytes > MAX_TEXT_BYTES) throw new Error("Muse returned more than 64 KiB of pending reply text");
      this._pending.push(event);
      return [];
    }
    const scoped = !!(this.owns_chat && this.session_id && eventSession === this.session_id);
    const name = event.event;
    if (STATUS_EVENTS.includes(name)) return this._status(name, payload, scoped);
    if (MESSAGE_EVENTS.includes(name)) return this._message(name, event, payload, scoped);
    return [];
  }

  abandonReply(messageId) {
    const r = this._replies.get(messageId);
    this._replies.set(messageId, { ...r, done: true });
  }

  _allDone() { for (const r of this._replies.values()) if (!r.done) return false; return true; }

  complete(now) {
    return this.acknowledged && !this.busy
      && (!this._unansweredFollowUpIds.size || now - this.last_activity >= DETAIL_REPLY_QUIET_S)
      && this._allDone()
      && (this.task_finished || now - this.last_activity >= REPLY_QUIET_S);
  }

  settled(now) {
    return this.acknowledged && this.task_finished && !this.busy && !this._unansweredFollowUpIds.size
      && this._allDone()
      && now - this.last_activity >= (this._replies.size ? EMPTY_REPLY_GRACE_S : REPLY_QUIET_S);
  }

  retire() {
    if (this.owns_chat && this._replayScope !== null) {
      this._replayScope.retire(this._observedIds);
      this._replayScope.retire([...this._userIds].map((v) => key("message", v)));
      for (const ev of this._pending) this._replayScope.retire(ReplayScope.eventIds(ev));
    }
  }

  _status(name, payload, scoped) {
    const activity = payload.activity_code;
    const status = payload.status;
    const parent = payload.reply_to_message_id || payload.parent_message_id;
    const messageId = payload.message_id;
    const reply = isStr(messageId) ? this._replies.get(messageId) : undefined;
    const parentReply = isStr(parent) ? this._replies.get(parent) : undefined;
    const parentLinked = this._userIds.has(parent) || (parentReply !== undefined && parentReply.bound);
    if (!scoped && parent && !parentLinked) return [];
    const explicitlyLinked = parentLinked || (reply !== undefined && reply.bound);
    const terminal = isStr(status) && TERMINAL.has(status);
    const wasFinished = this.task_finished;
    const taskId = isStr(payload.task_id) ? payload.task_id : null;
    if (this.owns_chat && name === "task.status") {
      if (terminal && !this._runningTaskIds.has(taskId) && !explicitlyLinked) return [];
      if (status === "running" && taskId) {
        if (this._unansweredFollowUpIds.size && !this._runningTaskIds.has(taskId)) this._followUpTaskIds.add(taskId);
        this._runningTaskIds.add(taskId);
      }
      if (terminal) this._runningTaskIds.delete(taskId);
    }
    if (terminal && (this._unansweredFollowUpIds.has(parent) || this._followUpTaskIds.has(taskId))) {
      this._unansweredFollowUpIds.delete(parent);
      if (this._followUpTaskIds.has(taskId)) this._unansweredFollowUpIds.clear();
    }
    if (name === "task.status" && isStr(status)) this.task_finished = terminal && !(this.owns_chat && this._runningTaskIds.size);
    if (isStr(activity)) {
      this.busy = !["", "online", "idle"].includes(activity) && !TERMINAL.has(activity);
      if (name === "agent.status") this.activity_code = ACTIVITY_CODES.has(activity) ? activity : "other";
    } else if (isStr(status)) {
      this.busy = !["", "idle"].includes(status) && !terminal;
    }
    if (this.owns_chat && this._runningTaskIds.size) { this.task_finished = false; this.busy = true; }
    else if (name === "task.status" && this.task_finished) this.busy = false;
    this.last_activity = this.clock();
    if (name === "agent.status" && (scoped || explicitlyLinked) && !this.task_finished) {
      const text = payload.activity_text;
      return [AgentStatus(isStr(activity) ? activity : null, isStr(text) ? stripControls(text) : null)];
    }
    return this.task_finished && !wasFinished ? [TaskFinished()] : [];
  }

  _message(name, event, payload, scoped) {
    const messageId = payload.message_id || event.message_id || payload.id;
    if (!isStr(messageId) || !messageId || payload.role === "user") return [];
    // Never our own message: a voice note's transcription can come back as an update of the user's
    // row ("<transcript>\n[file:audio/wav ...]"), and taken as a reply its TTS repeats the question
    // (watch, 2026-12-13). The SDK's ESP32 voice client reads only message.assistant rows (muse_chat_link.c).
    if (this._userIds.has(messageId) || payload.role === "system") return [];
    const parent = payload.reply_to_message_id || payload.parent_message_id;
    let reply = this._replies.get(messageId);
    if (parent && !this._userIds.has(parent) && !this._replies.has(parent) && !(scoped && parent === messageId)) {
      if (reply === undefined) this._ignore(messageId);
      return [];
    }
    if (reply === undefined) {
      if (this._ignoredMessages.has(messageId) || (!parent && this.clock() < this._ignoreParentlessUntil)) {
        this._ignore(messageId);
        return [];
      }
      if (this._replies.size >= MAX_MESSAGES) throw new Error("Muse returned too many messages for one request");
      reply = Reply(messageId);
    }
    let bound = reply.bound || scoped;
    if (parent) {
      const pr = this._replies.get(parent);
      bound = scoped || this._userIds.has(parent) || (pr !== undefined && pr.bound);
    }
    this.last_activity = this.clock();
    reply = updateReply({ ...reply, bound }, name, payload);
    this._replies.set(messageId, reply);
    if (name === "delta.message_done" || (name === "message.assistant" && payload.display_text_ready !== false)) {
      this._unansweredFollowUpIds.delete(parent);
    }
    return [reply];
  }

  _ignore(messageId) {
    this._ignoredMessages.delete(messageId);
    this._ignoredMessages.set(messageId, null);
    if (this._ignoredMessages.size > MAX_IGNORED_MESSAGES) this._ignoredMessages.delete(this._ignoredMessages.keys().next().value);
  }
}

/** service._reply_text */
export function replyText(turn) {
  return [...turn.replies.values()].map((r) => r.text.trim()).filter(Boolean).join("\n\n");
}

const MAX_HELD_EVENTS = 64;
const MAX_HELD_TEXT_BYTES = 64 * 1024;

/**
 * service._ReplyReader: passes MuseTurn the events that follow one request's
 * own message (message.user opens the answer, another message.user closes it).
 */
export class ReplyReader {
  constructor(turn) {
    this.turn = turn; this.userIds = null; this.afterNote = false;
    this.lastSeq = 0; this.lastRowSeq = 0; this.held = []; this.heldText = 0;
    this.onChange = () => {};
  }

  take(event) {
    const seq = event.seq;
    if (Number.isInteger(seq)) {
      if (event.event === "message.user" || event.event === "message.assistant") {
        if (seq <= this.lastRowSeq) return;
        this.lastRowSeq = seq;
      } else {
        if (seq <= this.lastSeq) return;
        this.lastSeq = seq;
      }
    }
    if (this.userIds === null) {
      if (this.held.length >= MAX_HELD_EVENTS) throw new Error("too many chat events before Muse acknowledged the message");
      this.heldText += textBytes(event);
      if (this.heldText > MAX_HELD_TEXT_BYTES) throw new Error("more than 64 KiB of chat text before Muse acknowledged the message");
      this.held.push(event);
      return;
    }
    this._route(event);
    this.onChange();
  }

  acknowledge(response, { fresh = false } = {}) {
    this.turn.acknowledge(response);
    this.userIds = acknowledgedMessageIds(response);
    this.afterNote = fresh;
    const held = this.held;
    this.held = [];
    for (const ev of held) this._route(ev);
    this.onChange();
  }

  _route(event) {
    const payload = event.payload;
    if (event.type !== "event" || !isDict(payload)) return;
    const chat = payload.session_id || event.session_id;
    if (chat && this.turn.session_id && chat !== this.turn.session_id) return;
    let messageId = payload.message_id || event.message_id || payload.id;
    messageId = isStr(messageId) ? messageId : null;
    if (event.event === "message.user") { this.afterNote = this.userIds.has(messageId); return; }
    let parent = payload.reply_to_message_id || payload.parent_message_id;
    parent = isStr(parent) ? parent : null;
    if (this.afterNote || this.userIds.has(parent) || this.turn.replies.has(messageId) || this.turn.replies.has(parent)) {
      this.turn.feed(event);
    }
  }
}

function textBytes(event) {
  const p = event.payload;
  if (!isDict(p)) return 0;
  let n = 0;
  for (const k of ["text", "display_text", "content", "transcript"]) if (isStr(p[k])) n += utf8Len(p[k]);
  return n;
}
