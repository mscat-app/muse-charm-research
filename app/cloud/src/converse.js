// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// One request and its answer (service.send_and_wait in the SDK's
// linux/src/musegadget/service.py), on a LinkSession. No Workers-only APIs,
// so the same code runs in workerd and in Node (test/bench_node.mjs).

import { HttpStreamError } from "./link.js";
import { MuseTurn, ReplyReader, replyText } from "./muse_turn.js";

export const REPLY_POLL_MS = 500; // service.py REPLY_POLL_S
const now = () => Date.now();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Error text safe to show the watch and the log: never a token. */
export function safeError(e) {
  const m = (e && e.message ? e.message : String(e))
    .replace(/(Bearer|hatch_refresh:)\s*\S+/gi, "$1 ***")
    .replace(/mgst_[A-Za-z0-9_-]+/g, "mgst_***");
  return m.slice(0, 200);
}

/**
 * Subscribe first, send, bind the turn to Muse's acknowledgement, then wait
 * until Muse is done (settled, or reply text and complete) or ``deadline``
 * (ms epoch). Returns { reply, partial?, detail?, turn }; reply null when no
 * answer came. ``timing.ack_ms`` is filled in.
 */
export async function sendAndWait(link, send, sessionId, deadline, timing = {}, started = now()) {
  const reader = new ReplyReader(new MuseTurn(sessionId));
  let changed = null;
  reader.onChange = () => { if (changed) { const f = changed; changed = null; f(); } };
  let sub = null, fresh = false, streamEnd = null;
  const follow = async () => {
    sub = await link.subscribeChat(sessionId, (ev) => reader.take(ev), { timeoutMs: Math.max(1, deadline - now()) });
    sub.done.then(() => "Muse closed the reply stream", (e) => `the reply stream failed (${safeError(e)})`)
      .then((why) => { streamEnd = why; reader.onChange(); });
  };
  try {
    try { await follow(); } catch (e) {
      if (sessionId && e instanceof HttpStreamError && e.status === 404) fresh = true; // the message creates the side chat
      else throw new Error(`could not follow Muse's replies (${safeError(e)}); the message was not sent`);
    }
    const ts = now();
    const result = await Promise.race([send(), sleep(Math.max(0, deadline - now())).then(() => null)]);
    if (result === null) throw new Error("Muse did not acknowledge the message in time");
    timing.ack_ms = now() - ts;
    if (!result.ok) throw new Error(`Muse rejected the message: HTTP ${result.status}`);
    if (!result.response || typeof result.response !== "object") throw new Error("Muse did not acknowledge the request");
    reader.acknowledge(result.response, { fresh });
    if (fresh) await follow();
    const turn = reader.turn;
    for (;;) {
      const t = now() / 1000;
      if (turn.settled(t) || (replyText(turn) && turn.complete(t))) return { reply: replyText(turn), turn };
      const remaining = deadline - now();
      const ended = streamEnd;
      if (ended || remaining <= 0) {
        const detail = ended || `no answer within ${Math.round((deadline - started) / 1000)} seconds`;
        const text = replyText(turn);
        return text ? { reply: text, partial: true, detail, turn } : { reply: null, detail, turn };
      }
      await new Promise((r) => { changed = r; setTimeout(r, Math.min(remaining, REPLY_POLL_MS)); });
      changed = null;
    }
  } finally {
    if (sub) sub.close().catch(() => {});
  }
}
