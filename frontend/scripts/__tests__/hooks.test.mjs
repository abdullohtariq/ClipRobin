import assert from "node:assert/strict";
import { test } from "node:test";
import { generateHooks } from "../../../supabase/functions/cliprobin-billing/hooks.mjs";

const body = {
  durationSeconds: 30, clipSeconds: 30, clipCount: 7,
  segments: Array.from({ length: 6 }, (_, index) => ({
    start: index * 5, end: (index + 1) * 5, text: `Synthetic speech segment ${index}.`,
  })),
};
const suggestion = { title: "A complete idea", start: 0, end: 30, score: 8, reason: "A clear opening and ending." };
const response = (clips = [suggestion], extra = {}) => ({
  candidates: [{ finishReason: "STOP", content: { parts: [{ text: JSON.stringify({ clips }) }] } }],
  usageMetadata: { promptTokenCount: 100, candidatesTokenCount: 150, thoughtsTokenCount: 25 },
  ...extra,
});

async function run(t, options = {}) {
  const requests = [];
  const ledger = [];
  const diagnostics = [];
  t.mock.method(console, "warn", (...args) => diagnostics.push(args));
  t.mock.method(globalThis, "fetch", async (url, init) => {
    const payload = JSON.parse(init.body);
    requests.push({ url, payload });
    assert.equal(init.headers["x-goog-api-key"], "fixture-gemini-key");
    if (options.failAt && url.endsWith(`:${options.failAt}`)) {
      if (options.error) throw options.error;
      return new Response("Private provider diagnostic that must not be logged.", { status: options.status });
    }
    return Response.json(url.endsWith(":countTokens")
      ? { totalTokens: options.tokens ?? 100 }
      : options.response ?? response());
  });
  const result = await generateHooks(options.body ?? body,
    { id: "fixture-account", providerId: "fixture-subscription", periodStartedAt: "2026-11-01" },
    { testMode: true, key: "fixture-gemini-key", budget: 5_000_000 },
    async (path, values) => {
      ledger.push({ path, values });
      return path === "rpc/reserve_billing_hook" ? options.reservation ?? "reserved" : null;
    });
  return { result, requests, ledger, diagnostics, finished: ledger.find((entry) => entry.path === "rpc/finish_billing_hook")?.values };
}

test("included hooks align rounded model times to real speech boundaries and request structured JSON", async (t) => {
  const { result, requests, finished } = await run(t, {
    response: response([{ ...suggestion, start: 0.2, end: 29.8 }]),
  });
  assert.equal(result.status, 200);
  assert.deepEqual(result.data.clips, [suggestion]);
  assert.equal(result.data.creditsUsed, 1);
  const config = requests[1].payload.generationConfig;
  assert.equal(config.responseMimeType, "application/json");
  assert.equal(config.responseJsonSchema.properties.clips.maxItems, 7);
  assert.deepEqual(config.responseJsonSchema.properties.clips.items.required, ["title", "start", "end", "score", "reason"]);
  assert.equal(config.maxOutputTokens, 2000);
  assert.equal(finished.p_completed, true);
  assert.equal(finished.p_output_tokens, 175);
});

test("included hooks preserve original high-precision transcript boundaries", async (t) => {
  const input = { ...body, segments: [
    { start: 1.234567, end: 11.234567, text: "First complete sentence." },
    { start: 11.3, end: 29.876543, text: "Second complete sentence." },
  ] };
  const { result } = await run(t, { body: input,
    response: response([{ ...suggestion, start: 1.235, end: 29.877 }]) });
  assert.equal(result.status, 200);
  assert.equal(result.data.clips[0].start, 1.234567);
  assert.equal(result.data.clips[0].end, 29.876543);
});

test("included hooks handle fenced JSON and exclude thought parts without accepting duplicate clips", async (t) => {
  const modelResponse = response();
  modelResponse.candidates[0].content.parts = [
    { thought: true, text: "This private thought is not an output document." },
    { text: `\x60\x60\x60json\n${JSON.stringify({ clips: [suggestion, { ...suggestion, start: 0.1, end: 29.9 }] })}\n\x60\x60\x60` },
  ];
  const { result } = await run(t, { response: modelResponse });
  assert.equal(result.status, 200);
  assert.equal(result.data.clips.length, 1);
});

test("alignment keeps the requested maximum duration at an actual speech ending", async (t) => {
  const input = { ...body, durationSeconds: 16, clipSeconds: 15, segments: [
    { start: 0, end: 10, text: "Opening." },
    { start: 10.1, end: 14.9, text: "A complete ending." },
    { start: 15, end: 16, text: "Next sentence." },
  ] };
  const { result } = await run(t, { body: input, response: response([{ ...suggestion, end: 15.7 }]) });
  assert.equal(result.status, 200);
  assert.equal(result.data.clips[0].end, 14.9);
});

test("out-of-source, distant, reversed and oversized model timings do not spend credits", async (t) => {
  for (const times of [
    { start: -1, end: 20 }, { start: 0, end: 31 }, { start: 20, end: 5 },
    { start: "0", end: 20 }, { start: 0, end: null },
  ]) {
    await t.test(JSON.stringify(times), async (t) => {
      const { result, finished } = await run(t, { response: response([{ ...suggestion, ...times }]) });
      assert.equal(result.status, 502);
      assert.equal(result.data.code, "gemini_invalid_boundaries");
      assert.equal(finished.p_completed, false);
    });
  }
  await t.test("distant timestamps in a speech gap", async (t) => {
    const input = { ...body, durationSeconds: 100, segments: [
      { start: 0, end: 5, text: "Opening." }, { start: 50, end: 55, text: "Ending." },
    ] };
    const { result, finished } = await run(t, { body: input, response: response([{ ...suggestion, start: 25, end: 53 }]) });
    assert.equal(result.status, 502);
    assert.equal(finished.p_completed, false);
  });
  await t.test("clip far beyond the requested length", async (t) => {
    const input = { ...body, durationSeconds: 100, segments: [{ start: 0, end: 100, text: "Long source." }] };
    const { result, finished } = await run(t, { body: input, response: response([{ ...suggestion, end: 100 }]) });
    assert.equal(result.status, 502);
    assert.equal(finished.p_completed, false);
  });
});

test("cut-off Gemini responses keep credits and give a useful retry instruction", async (t) => {
  const modelResponse = response();
  modelResponse.candidates[0].finishReason = "MAX_TOKENS";
  modelResponse.candidates[0].content.parts[0].text = '{"clips":[';
  const { result, finished } = await run(t, { response: modelResponse });
  assert.equal(result.data.code, "gemini_output_limit");
  assert.match(result.data.error, /fewer clips/);
  assert.equal(finished.p_completed, false);
  assert.equal(finished.p_output_tokens, 175);
});

test("blocked and malformed responses are distinguished and never complete a credit charge", async (t) => {
  for (const [name, modelResponse, expected] of [
    ["blocked", response([], { candidates: [], promptFeedback: { blockReason: "SAFETY" } }), "gemini_blocked"],
    ["invalid JSON", response([], { candidates: [{ content: { parts: [{ text: "unfinished {" }] } }] }), "gemini_invalid_json"],
    ["missing clips", response([], { candidates: [{ content: { parts: [{ text: "{}" }] } }] }), "gemini_invalid_hooks"],
  ]) {
    await t.test(name, async (t) => {
      const { result, finished, diagnostics } = await run(t, { response: modelResponse });
      assert.equal(result.data.code, expected);
      assert.equal(finished.p_completed, false);
      assert.deepEqual(diagnostics, [["Hook Finder failed", { code: expected }]]);
    });
  }
});

test("provider quota, availability and configuration failures have distinct safe errors", async (t) => {
  for (const [status, expected, returnedStatus] of [
    [429, "gemini_rate_limit", 429], [503, "gemini_unavailable", 503], [403, "gemini_configuration", 503],
  ]) {
    await t.test(String(status), async (t) => {
      const { result, finished, requests, diagnostics } = await run(t, { failAt: "countTokens", status });
      assert.equal(result.status, returnedStatus);
      assert.equal(result.data.code, expected);
      assert.equal(finished.p_completed, false);
      assert.equal(requests.length, 1);
      assert.deepEqual(diagnostics, [["Hook Finder failed", { code: expected, operation: "countTokens", providerStatus: status }]]);
      assert.doesNotMatch(JSON.stringify({ result, diagnostics }), /Private provider|fixture-gemini-key/);
    });
  }
});

test("generation failure after token counting releases credits and records input usage", async (t) => {
  const { result, finished, requests } = await run(t, { failAt: "generateContent", status: 503 });
  assert.equal(result.status, 503);
  assert.equal(requests.length, 2);
  assert.equal(finished.p_input_tokens, 100);
  assert.equal(finished.p_completed, false);
});

test("timeouts and token limits preserve the existing spend controls", async (t) => {
  await t.test("timeout", async (t) => {
    const { result, finished } = await run(t, { failAt: "generateContent", error: new DOMException("Private timeout detail", "TimeoutError") });
    assert.equal(result.status, 504);
    assert.equal(result.data.code, "gemini_timeout");
    assert.equal(finished.p_completed, false);
  });
  await t.test("input token cap", async (t) => {
    const { result, finished, requests } = await run(t, { tokens: 20_001 });
    assert.equal(result.status, 422);
    assert.equal(requests.length, 1);
    assert.equal(finished.p_completed, false);
  });
  await t.test("exhausted credits", async (t) => {
    const { result, finished, requests } = await run(t, { reservation: "credits" });
    assert.equal(result.status, 402);
    assert.equal(finished, undefined);
    assert.equal(requests.length, 0);
  });
});
