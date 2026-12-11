// Speech to text for the watch's MP3 recordings.
//   workers-ai : the Workers AI binding (env.AI), Whisper, free daily allocation
//   http       : a whisper.cpp whisper-server /inference endpoint (STT_URL)

import { b64 } from "./link.js";

export const DEFAULT_AI_MODEL = "@cf/openai/whisper-large-v3-turbo";

export async function transcribe(mp3, env, fetchImpl = fetch) {
  const mode = (env.STT || "workers-ai").toLowerCase();
  const lang = env.STT_LANG || "ja";
  if (mode === "workers-ai") {
    if (!env.AI || typeof env.AI.run !== "function") throw new Error("STT=workers-ai needs the AI binding");
    const model = env.STT_MODEL || DEFAULT_AI_MODEL;
    // whisper-large-v3-turbo takes base64 audio; the older @cf/openai/whisper a byte array.
    const input = model.includes("large-v3-turbo")
      ? { audio: b64(mp3), language: lang, task: "transcribe" }
      : { audio: [...mp3] };
    const out = await env.AI.run(model, input);
    return cleanText(out && out.text);
  }
  if (mode === "http") {
    if (!env.STT_URL) throw new Error("STT=http needs STT_URL");
    const form = new FormData();
    form.append("file", new Blob([mp3], { type: "audio/mpeg" }), "watch.mp3");
    form.append("response_format", "json");
    form.append("language", lang);
    form.append("temperature", "0.0");
    const headers = env.STT_AUTH ? { Authorization: env.STT_AUTH } : {};
    const resp = await fetchImpl(env.STT_URL, { method: "POST", body: form, headers });
    if (!resp.ok) throw new Error(`STT HTTP ${resp.status}`);
    const out = await resp.json();
    return cleanText(out && out.text);
  }
  throw new Error(`STT mode ${mode} cannot read MP3; send WAV or audio/L16 for voice mode`);
}

function cleanText(t) {
  if (typeof t !== "string") throw new Error("STT returned no text");
  return t.replace(/\s+/g, " ").trim();
}
