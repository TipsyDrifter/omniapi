import test from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.mjs";
import { generateInviteCode } from "../scripts/pass-admin.mjs";

function makeKv(initial = {}) {
  const map = new Map(Object.entries(initial).map(([k, v]) => [k, JSON.stringify(v)]));
  return {
    async get(key, type) {
      const val = map.get(key);
      if (val === undefined) return null;
      return type === "json" ? JSON.parse(val) : val;
    },
    async put(key, val) {
      map.set(key, String(val));
    },
    _dump(key) {
      const val = map.get(key);
      return val ? JSON.parse(val) : null;
    },
  };
}

function makeCtx() {
  const pending = [];
  return {
    waitUntil(p) {
      pending.push(p);
    },
    async flush() {
      await Promise.all(pending);
    },
  };
}

function makeEnv(records = {}) {
  return {
    OPENROUTER_API_KEY: "test-master-token",
    PASS_KV: makeKv(records),
  };
}

test("generateInviteCode produces readable OMNI-XXXX-XXXX without ambiguous chars", () => {
  for (let i = 0; i < 20; i++) {
    const code = generateInviteCode();
    assert.match(code, /^OMNI-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}$/);
  }
});

test("GET /v1/status returns quota and rejects invalid / revoked / expired codes", async () => {
  const env = makeEnv({
    "pass:OMNI-OK-1111": { label: "測試券", budget_usd: 2.0, spent_usd: 0.5, modalities: ["text", "image"] },
    "pass:OMNI-REV-2222": { label: "已撤銷", budget_usd: 2.0, spent_usd: 0, revoked: true },
    "pass:OMNI-EXP-3333": { label: "已過期", budget_usd: 2.0, spent_usd: 0, expires_at: "2020-01-01T00:00:00Z" },
  });

  const r1 = await worker.fetch(new Request("https://pass.test/v1/status", { headers: { Authorization: "Bearer OMNI-OK-1111" } }), env, makeCtx());
  assert.equal(r1.status, 200);
  const b1 = await r1.json();
  assert.equal(b1.ok, true);
  assert.equal(b1.status, "active");
  assert.equal(b1.remaining_usd, 1.5);
  assert.deepEqual(b1.modalities, ["text", "image"]);
  assert.equal(r1.headers.get("X-OmniAPI-Pass-Remaining"), "1.500000");

  const r2 = await worker.fetch(new Request("https://pass.test/v1/status", { headers: { Authorization: "Bearer OMNI-NOPE-0000" } }), env, makeCtx());
  assert.equal(r2.status, 401);

  const r3 = await worker.fetch(new Request("https://pass.test/v1/status", { headers: { Authorization: "Bearer OMNI-REV-2222" } }), env, makeCtx());
  assert.equal(r3.status, 403);

  const r4 = await worker.fetch(new Request("https://pass.test/v1/status", { headers: { Authorization: "Bearer OMNI-EXP-3333" } }), env, makeCtx());
  assert.equal(r4.status, 403);
});

test("POST /v1/chat/completions deducts usage.cost and returns 402 when exhausted", async () => {
  const env = makeEnv({
    "pass:OMNI-CHAT-1111": { label: "聊天券", budget_usd: 0.05, spent_usd: 0, modalities: ["text", "image"] },
  });
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    assert.match(String(url), /\/chat\/completions$/);
    const body = JSON.parse(init.body);
    assert.equal(body.usage.include, true);
    return new Response(JSON.stringify({
      id: "chatcmpl-1",
      choices: [{ message: { role: "assistant", content: "你好！" }, finish_reason: "stop" }],
      usage: { prompt_tokens: 10, completion_tokens: 5, cost: 0.05 },
    }), { status: 200, headers: { "Content-Type": "application/json" } });
  };
  try {
    const r1 = await worker.fetch(new Request("https://pass.test/v1/chat/completions", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-CHAT-1111", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "deepseek/deepseek-chat", messages: [{ role: "user", content: "hi" }] }),
    }), env, makeCtx());
    assert.equal(r1.status, 200);
    assert.equal(r1.headers.get("X-OmniAPI-Pass-Remaining"), "0.000000");

    // Second call must be blocked with 402 pass_exhausted
    const r2 = await worker.fetch(new Request("https://pass.test/v1/chat/completions", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-CHAT-1111", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "deepseek/deepseek-chat", messages: [{ role: "user", content: "again" }] }),
    }), env, makeCtx());
    assert.equal(r2.status, 402);
    const err = await r2.json();
    assert.equal(err.error.code, "pass_exhausted");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("POST /v1/chat/completions supports SSE streaming and meters final usage.cost", async () => {
  const env = makeEnv({
    "pass:OMNI-SSE-1111": { label: "串流券", budget_usd: 1.0, spent_usd: 0, modalities: ["text"] },
  });
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    const enc = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(enc.encode('data: {"choices":[{"delta":{"content":"哈囉"}}]}\n\n'));
        controller.enqueue(enc.encode('data: {"choices":[],"usage":{"cost":0.0125}}\n\n'));
        controller.enqueue(enc.encode("data: [DONE]\n\n"));
        controller.close();
      },
    });
    return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  };
  try {
    const ctx = makeCtx();
    const res = await worker.fetch(new Request("https://pass.test/v1/chat/completions", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-SSE-1111", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "deepseek/deepseek-chat", stream: true, messages: [{ role: "user", content: "hi" }] }),
    }), env, ctx);
    assert.equal(res.status, 200);
    const bodyText = await res.text();
    assert.match(bodyText, /哈囉/);
    await ctx.flush();
    const saved = env.PASS_KV._dump("pass:OMNI-SSE-1111");
    assert.equal(saved.spent_usd, 0.0125);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("POST /v1/images deducts cost; POST /v1/videos blocked unless video modality unlocked", async () => {
  const env = makeEnv({
    "pass:OMNI-STD-1111": { label: "預設券", budget_usd: 2.0, spent_usd: 0, modalities: ["text", "image"] },
    "pass:OMNI-VID-2222": { label: "短片券", budget_usd: 5.0, spent_usd: 0, modalities: ["text", "image", "video"] },
  });
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url).endsWith("/images")) {
      return new Response(JSON.stringify({
        data: [{ b64_json: "AA==", media_type: "image/png" }],
        usage: { cost: 0.04 },
      }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    if (String(url).endsWith("/videos")) {
      return new Response(JSON.stringify({ id: "vid-1", status: "pending" }), { status: 202, headers: { "Content-Type": "application/json" } });
    }
    return new Response("not found", { status: 404 });
  };
  try {
    const imgRes = await worker.fetch(new Request("https://pass.test/v1/images", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-STD-1111", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "black-forest-labs/flux-2-pro", prompt: "cat" }),
    }), env, makeCtx());
    assert.equal(imgRes.status, 200);
    assert.equal(imgRes.headers.get("X-OmniAPI-Pass-Spent"), "0.040000");

    // Standard code cannot call /v1/videos
    const vidDenied = await worker.fetch(new Request("https://pass.test/v1/videos", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-STD-1111", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "alibaba/wan-3.0", prompt: "wave" }),
    }), env, makeCtx());
    assert.equal(vidDenied.status, 403);
    assert.equal((await vidDenied.json()).error.code, "modality_not_allowed");

    // Video-unlocked code can call /v1/videos
    const vidOk = await worker.fetch(new Request("https://pass.test/v1/videos", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-VID-2222", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "alibaba/wan-3.0", prompt: "wave" }),
    }), env, makeCtx());
    assert.equal(vidOk.status, 202);
  } finally {
    globalThis.fetch = origFetch;
  }
});
