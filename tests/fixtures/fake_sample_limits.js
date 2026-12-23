/* What Claude's `sample` capability accepts, for the fake Claudes in our tests (contract 0.2.111, read 23 Dec 2026).
 * The real one refuses a whole request that breaks any of these, so a fake that takes everything hides the fault:
 * the live Hub's chat answered nothing while every test passed (#292 row 42). Fake Claudes call request() with what
 * the page sent and result() with what a tool returned. Both throw what a real host rejects with: a plain object,
 * never the question or a figure in it. Works in Node (require) and in a page (window.FakeSampleLimits). */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.FakeSampleLimits = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  // The guide writes KB for tools and KiB for the prompt, so a KB here is 1,000 bytes: the stricter reading.
  var LIMITS = { description: 1000, inputSchema: 4000, result: 32000, prompt: 256 * 1024 };
  function bytes(s) { return new TextEncoder().encode(s).length; }
  function refuse(message, code) { throw { code: code || "invalid_request", message: message }; }
  function plain(o) { return !!o && typeof o === "object" && Object.getPrototypeOf(o) === Object.prototype; }

  // A JSON Schema good enough for the API: known types, lists where lists belong, required names that exist.
  var TYPES = ["object", "array", "string", "number", "integer", "boolean", "null"];
  function schema(s, at) {
    if (!plain(s)) refuse(at + " is not an object");
    if (s.type !== undefined && TYPES.indexOf(s.type) < 0) refuse(at + ".type is not a JSON Schema type");
    if (s["enum"] !== undefined && (!Array.isArray(s["enum"]) || !s["enum"].length || new Set(s["enum"]).size !== s["enum"].length)) refuse(at + ".enum must be a list of different values");
    if (s.description !== undefined && typeof s.description !== "string") refuse(at + ".description is not text");
    if (s.properties !== undefined) {
      if (!plain(s.properties)) refuse(at + ".properties is not an object");
      Object.keys(s.properties).forEach(function (k) { schema(s.properties[k], at + "." + k); });
    }
    if (s.items !== undefined) schema(s.items, at + ".items");
    if (s.required !== undefined && (!Array.isArray(s.required) || !s.required.every(function (k) { return s.properties && k in s.properties; }))) refuse(at + ".required names a missing property");
  }
  function tool(t, i, seen) {
    var at = "tools[" + i + "]";
    if (!plain(t)) refuse(at + " is not an object");
    if (typeof t.name !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(t.name)) refuse(at + ".name must be 1-128 of A-Z a-z 0-9 _ -");
    if (seen[t.name]) refuse(at + ".name " + t.name + " is used twice");
    seen[t.name] = 1;
    if (typeof t.description !== "string" || !t.description.trim()) refuse(at + " (" + t.name + ") has no description");
    if (bytes(t.description) > LIMITS.description) refuse(at + " (" + t.name + ").description is " + bytes(t.description) + " bytes; at most " + LIMITS.description);
    if (typeof t.execute !== "function") refuse(at + " (" + t.name + ") has no execute()");
    if (t.inputSchema === undefined) return;
    if (!plain(t.inputSchema) || t.inputSchema.type !== "object") refuse(at + " (" + t.name + ").inputSchema must be {type: \"object\", ...}");
    if (bytes(JSON.stringify(t.inputSchema)) > LIMITS.inputSchema) refuse(at + " (" + t.name + ").inputSchema is " + bytes(JSON.stringify(t.inputSchema)) + " bytes; at most " + LIMITS.inputSchema);
    schema(t.inputSchema, at + " (" + t.name + ").inputSchema");
  }
  function request(turns, opts, limits) {
    if (typeof turns === "string") turns = turns ? [{ role: "user", content: turns }] : [];      // a plain prompt is one user turn
    if (!Array.isArray(turns) || !turns.length) refuse("input is empty");
    turns.forEach(function (t, i) {
      if (!t || (t.role !== "user" && t.role !== "assistant")) refuse("turn " + i + " has another role");
      if (typeof t.content !== "string" || !t.content) refuse("turn " + i + " has no content");
    });
    if (turns[0].role !== "user" || turns[turns.length - 1].role !== "user") refuse("turns must start and end on a user turn");
    if (turns.reduce(function (n, t) { return n + bytes(t.content); }, 0) > LIMITS.prompt) refuse("over 256 KiB of text", "prompt_too_large");
    if (!plain(opts)) refuse("options is not a plain object");
    if (opts.signal !== undefined && !(opts.signal instanceof AbortSignal)) refuse("signal is not an AbortSignal");
    if (opts.onText !== undefined && typeof opts.onText !== "function") refuse("onText is not a function");
    if (opts.modelTier !== undefined && ["quick", "default", "complex"].indexOf(opts.modelTier) < 0) refuse("unknown modelTier");
    if (opts.tools === undefined) return;
    if (!Array.isArray(opts.tools)) refuse("tools is not an array");
    if (opts.cache !== undefined && opts.cache !== false) refuse("cache passed with tools");
    if (!limits || !limits.tools) refuse("this view cannot run page tools", "tools_unavailable");
    if (limits.tools.maxCount > 0 && opts.tools.length > limits.tools.maxCount) refuse("more than " + limits.tools.maxCount + " tools");
    var seen = {};
    opts.tools.forEach(function (t, i) { tool(t, i, seen); });
  }
  function result(r) {
    var n = bytes(typeof r === "string" ? r : JSON.stringify(r));
    if (n > LIMITS.result) throw new Error("the tool result is " + n + " bytes; at most " + LIMITS.result);
    return r;
  }
  return { LIMITS: LIMITS, request: request, result: result };
});
