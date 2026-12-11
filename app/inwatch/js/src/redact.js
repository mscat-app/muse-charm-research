// Error text that is safe to show on the watch and to log: never a token.
// (Moved out of converse.js so link.js can use it without an import cycle.)

/** Error text safe to show the watch and the log: never a token. */
export function safeError(e) {
  const m = (e && e.message ? e.message : String(e))
    .replace(/(Bearer|hatch_refresh:)\s*\S+/gi, "$1 ***")
    .replace(/mgst_[A-Za-z0-9_-]+/g, "mgst_***");
  return m.slice(0, 200);
}
