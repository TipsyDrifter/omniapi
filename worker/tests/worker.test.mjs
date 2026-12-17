import test from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.mjs";
import { buildRecordFromFlags, generateInviteCode } from "../scripts/pass-admin.mjs";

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

test("Manifest v2 returns providers, routes, dispatch_harnesses and supports all 6 modalities + dispatch", async () => {
  const env = {
    OPENROUTER_API_KEY: "test-or-key",
    OPENAI_API_KEY: "test-oa-key",
    ANTHROPIC_API_KEY: "test-ant-key",
    GEMINI_API_KEY: "test-gem-key",
    ELEVENLABS_API_KEY: "test-el-key",
    PASS_KV: makeKv({
      "pass:OMNI-TRIAL-1111": { label: "基本試玩", budget_usd: 2.0, spent_usd: 0, modalities: ["text", "image"] },
      "pass:OMNI-PRO-9999": {
        label: "全通路方案",
        budget_usd: 10.0,
        spent_usd: 0,
        modalities: ["text", "image", "speech", "transcription", "music", "video", "dispatch"],
        providers: ["*"],
        dispatch_harnesses: ["claude", "codex", "gemini", "qwen", "kimi", "vibe", "grok"],
      },
    }),
  };

  // Status returns Manifest v2 fields
  const stRes = await worker.fetch(new Request("https://pass.test/v1/status", {
    headers: { Authorization: "Bearer OMNI-PRO-9999" },
  }), env, makeCtx());
  assert.equal(stRes.status, 200);
  const st = await stRes.json();
  assert.equal(st.manifest_version, 2);
  assert.deepEqual(st.providers, ["*"]);
  assert.equal(st.routes.speech, "/audio/speech");
  assert.equal(st.routes.dispatch_anthropic, "/anthropic");
  assert.ok(st.modalities.includes("dispatch"));

  // Trial ticket is blocked from speech, transcription, music, and dispatch
  const speechDenied = await worker.fetch(new Request("https://pass.test/v1/audio/speech", {
    method: "POST",
    headers: { Authorization: "Bearer OMNI-TRIAL-1111", "Content-Type": "application/json" },
    body: JSON.stringify({ model: "gpt-4o-mini-tts", input: "你好" }),
  }), env, makeCtx());
  assert.equal(speechDenied.status, 403);
  assert.equal((await speechDenied.json()).error.code, "modality_not_allowed");

  const dispatchDenied = await worker.fetch(new Request("https://pass.test/v1/anthropic/v1/messages", {
    method: "POST",
    headers: { "x-api-key": "OMNI-TRIAL-1111", "Content-Type": "application/json" },
    body: JSON.stringify({ model: "claude-sonnet-4-6", messages: [{ role: "user", content: "hi" }] }),
  }), env, makeCtx());
  assert.equal(dispatchDenied.status, 403);

  // Pro ticket can invoke speech, transcription, music, and all 3 dispatch gateways
  const origFetch = globalThis.fetch;
  const seenUrls = [];
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    seenUrls.push(u);
    if (u.endsWith("/audio/speech")) {
      return new Response(new Uint8Array([1, 2, 3]), { status: 200, headers: { "Content-Type": "audio/mpeg" } });
    }
    if (u.endsWith("/audio/transcriptions")) {
      return new Response(JSON.stringify({ text: "哈囉世界", duration: 12 }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    if (u.endsWith("/music")) {
      return new Response(new Uint8Array([4, 5, 6]), { status: 200, headers: { "Content-Type": "audio/mpeg" } });
    }
    if (u.includes("/v1/messages")) {
      return new Response(JSON.stringify({ id: "msg_1", content: [{ type: "text", text: "ok" }] }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    if (u.endsWith("/responses")) {
      return new Response(JSON.stringify({ id: "resp_1", output: [] }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    if (u.includes("generativelanguage.googleapis.com")) {
      return new Response(JSON.stringify({ candidates: [] }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    return new Response("not found", { status: 404 });
  };
  try {
    const rSpeech = await worker.fetch(new Request("https://pass.test/v1/audio/speech", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-PRO-9999", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "gpt-4o-mini-tts", input: "你好世界" }),
    }), env, makeCtx());
    assert.equal(rSpeech.status, 200);
    assert.ok(Number(rSpeech.headers.get("X-OmniAPI-Pass-Spent")) > 0);

    const rStt = await worker.fetch(new Request("https://pass.test/v1/audio/transcriptions", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-PRO-9999", "Content-Type": "multipart/form-data; boundary=abc" },
      body: "--abc--",
    }), env, makeCtx());
    assert.equal(rStt.status, 200);
    assert.equal((await rStt.json()).text, "哈囉世界");

    const rMusic = await worker.fetch(new Request("https://pass.test/v1/music", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-PRO-9999", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "music_v1", prompt: "lo-fi rain" }),
    }), env, makeCtx());
    assert.equal(rMusic.status, 200);

    const rAnt = await worker.fetch(new Request("https://pass.test/v1/anthropic/v1/messages", {
      method: "POST",
      headers: { "x-api-key": "OMNI-PRO-9999", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "claude-sonnet-4-6", messages: [{ role: "user", content: "hi" }] }),
    }), env, makeCtx());
    assert.equal(rAnt.status, 200);

    const rCodex = await worker.fetch(new Request("https://pass.test/v1/responses", {
      method: "POST",
      headers: { Authorization: "Bearer OMNI-PRO-9999", "Content-Type": "application/json" },
      body: JSON.stringify({ model: "gpt-5.2", input: "hi" }),
    }), env, makeCtx());
    assert.equal(rCodex.status, 200);

    const rGem = await worker.fetch(new Request("https://pass.test/v1/gemini/v1beta/models/gemini-2.5-flash:generateContent", {
      method: "POST",
      headers: { "x-goog-api-key": "OMNI-PRO-9999", "Content-Type": "application/json" },
      body: JSON.stringify({ contents: [] }),
    }), env, makeCtx());
    assert.equal(rGem.status, 200);

    assert.ok(seenUrls.some((u) => u.includes("/audio/speech")));
    assert.ok(seenUrls.some((u) => u.includes("/audio/transcriptions")));
    assert.ok(seenUrls.some((u) => u.includes("/music")));
    assert.ok(seenUrls.some((u) => u.includes("/v1/messages")));
    assert.ok(seenUrls.some((u) => u.includes("/responses")));
    assert.ok(seenUrls.some((u) => u.includes("generativelanguage.googleapis.com")));
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("pass-admin buildRecordFromFlags handles tiers and modality/provider/harness flags", () => {
  const pro = buildRecordFromFlags({ tier: "pro", label: "內部全開" });
  assert.equal(pro.budget_usd, 20);
  assert.deepEqual(pro.providers, ["*"]);
  assert.ok(pro.modalities.includes("speech"));
  assert.ok(pro.modalities.includes("dispatch"));
  assert.ok(pro.dispatch_harnesses.includes("claude"));

  const custom = buildRecordFromFlags({
    budget: "5",
    "allow-speech": true,
    "allow-music": true,
    providers: "openrouter,openai,elevenlabs",
  });
  assert.deepEqual(custom.modalities, ["text", "image", "speech", "music"]);
  assert.deepEqual(custom.providers, ["openrouter", "openai", "elevenlabs"]);
  assert.deepEqual(custom.dispatch_harnesses, []);
});
