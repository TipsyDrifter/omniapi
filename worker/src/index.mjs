/**
 * OmniAPI Pass — universal cloud quota gateway (Cloudflare Worker, 1.5-M4 → 1.6-M5).
 *
 * Holds master upstream keys inside Cloudflare edge and meters per-ticket budgets
 * stored in `PASS_KV`. Clients never see any upstream API key.
 *
 * Manifest v2 & Endpoints:
 *   GET  /health
 *   GET  /v1/status                      (returns full Manifest v2 capabilities)
 *   POST /v1/chat/completions            (text — streaming & non-streaming)
 *   POST /v1/images                      (image generation)
 *   POST /v1/audio/speech                (speech TTS, requires "speech" modality)
 *   POST /v1/audio/transcriptions        (audio STT, requires "transcription" modality)
 *   POST /v1/music                       (music generation, requires "music" modality)
 *   POST /v1/videos (+ /:id, /:id/content) (video generation, requires "video" modality)
 *   POST /v1/anthropic/v1/messages       (Claude Code dispatch gateway, requires "dispatch")
 *   POST /v1/responses                   (Codex CLI dispatch gateway, requires "dispatch")
 *   POST /v1/gemini/*                    (Gemini CLI dispatch gateway, requires "dispatch")
 */

const MANIFEST_VERSION = 2;
const DEFAULT_OPENROUTER_BASE = "https://openrouter.ai/api/v1";
const DEFAULT_OPENAI_BASE = "https://api.openai.com/v1";
const DEFAULT_ANTHROPIC_BASE = "https://api.anthropic.com";
const DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com";
const DEFAULT_ELEVENLABS_BASE = "https://api.elevenlabs.io/v1";

const ALL_MODALITIES = ["text", "image", "speech", "transcription", "music", "video", "dispatch"];
const DEFAULT_MODALITIES = ["text", "image"];
const DEFAULT_PROVIDERS = ["openrouter"];
const ALL_DISPATCH_HARNESSES = ["claude", "codex", "gemini", "qwen", "kimi", "vibe", "grok"];
const DEFAULT_ROUTES = {
  text: "/chat/completions",
  image: "/images",
  speech: "/audio/speech",
  transcription: "/audio/transcriptions",
  music: "/music",
  video: "/videos",
  dispatch_anthropic: "/anthropic",
  dispatch_openai: "",
  dispatch_gemini: "/gemini",
};
const DEFAULT_MODELS = {
  cheap: "deepseek/deepseek-chat",
  standard: "google/gemini-2.5-flash",
  strong: "anthropic/claude-sonnet-4.5",
  image: "black-forest-labs/flux-2-pro",
  speech: "gpt-4o-mini-tts",
  transcription: "gpt-transcribe",
  music: "music_v1",
};

// Conservative fallback cost estimates if upstream omits usage.cost
const FALLBACK_TEXT_COST_USD = 0.002;
const FALLBACK_IMAGE_COST_USD = 0.04;
const FALLBACK_SPEECH_COST_USD = 0.005;
const FALLBACK_TRANSCRIPTION_COST_USD = 0.006;
const FALLBACK_MUSIC_COST_USD = 0.08;
const FALLBACK_VIDEO_COST_USD = 0.25;
const FALLBACK_DISPATCH_COST_USD = 0.01;

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Title, X-OmniAPI-Pass-Provider, x-api-key, x-goog-api-key, anthropic-version",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
};

function jsonResponse(body, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      ...CORS_HEADERS,
      ...extraHeaders,
    },
  });
}

function errorResponse(status, code, message, extra = {}) {
  return jsonResponse({ error: { code, message, ...extra } }, status);
}

function extractPassCode(request) {
  const auth = request.headers.get("Authorization") || "";
  const match = auth.match(/^Bearer\s+(.+)$/i);
  if (match && match[1].trim()) return match[1].trim();
  const xApi = (request.headers.get("x-api-key") || "").trim();
  if (xApi) return xApi;
  const xGoog = (request.headers.get("x-goog-api-key") || "").trim();
  if (xGoog) return xGoog;
  return "";
}

function kvKeyForCode(code) {
  return `pass:${code.trim().toUpperCase()}`;
}

function normalizeRecord(raw) {
  if (!raw || typeof raw !== "object") return null;
  const budget = Math.max(0, Number(raw.budget_usd ?? 2.0));
  const spent = Math.max(0, Number(raw.spent_usd ?? 0));
  const remaining = Math.max(0, Number((budget - spent).toFixed(6)));
  const modalities = Array.isArray(raw.modalities) && raw.modalities.length
    ? raw.modalities.filter((m) => ALL_MODALITIES.includes(m))
    : [...DEFAULT_MODALITIES];
  const providers = Array.isArray(raw.providers) && raw.providers.length
    ? raw.providers.map((p) => String(p).trim().toLowerCase()).filter(Boolean)
    : [...DEFAULT_PROVIDERS];
  const dispatch_harnesses = Array.isArray(raw.dispatch_harnesses)
    ? raw.dispatch_harnesses.map((h) => String(h).trim().toLowerCase()).filter((h) => ALL_DISPATCH_HARNESSES.includes(h))
    : [];
  const routes = { ...DEFAULT_ROUTES, ...(raw.routes && typeof raw.routes === "object" ? raw.routes : {}) };
  const allowed_models = Array.isArray(raw.allowed_models) ? raw.allowed_models : [];
  const default_models = { ...DEFAULT_MODELS, ...(raw.default_models || {}) };
  const billed_videos = Array.isArray(raw.billed_videos) ? raw.billed_videos : [];

  const now = Date.now();
  const expired = Boolean(raw.expires_at && Number.isFinite(Date.parse(raw.expires_at)) && Date.parse(raw.expires_at) <= now);
  let status = "active";
  if (raw.revoked) status = "revoked";
  else if (expired) status = "expired";
  else if (remaining <= 0) status = "exhausted";

  return {
    ...raw,
    manifest_version: MANIFEST_VERSION,
    label: raw.label || "朋友試玩券",
    budget_usd: budget,
    spent_usd: Number(spent.toFixed(6)),
    remaining_usd: remaining,
    modalities: modalities.length ? modalities : [...DEFAULT_MODALITIES],
    providers: providers.length ? providers : [...DEFAULT_PROVIDERS],
    routes,
    dispatch_harnesses,
    allowed_models,
    default_models,
    billed_videos,
    status,
  };
}

function quotaHeaders(rec, callCost = null) {
  const hdrs = {
    "X-OmniAPI-Pass-Budget": rec.budget_usd.toFixed(6),
    "X-OmniAPI-Pass-Spent": rec.spent_usd.toFixed(6),
    "X-OmniAPI-Pass-Remaining": rec.remaining_usd.toFixed(6),
  };
  if (typeof callCost === "number" && Number.isFinite(callCost) && callCost >= 0) {
    hdrs["X-OmniAPI-Pass-Call-Cost"] = callCost.toFixed(6);
  }
  return hdrs;
}

async function loadRecord(env, code) {
  if (!code) return null;
  const raw = await env.PASS_KV.get(kvKeyForCode(code), "json");
  return normalizeRecord(raw);
}

async function persistSpend(env, code, deltaUsd, extraMutator) {
  const charge = Math.max(0, Number(deltaUsd || 0));
  const cur = await loadRecord(env, code);
  if (!cur) return null;
  const nextSpent = Math.min(cur.budget_usd, Number((cur.spent_usd + charge).toFixed(6)));
  const next = {
    ...cur,
    spent_usd: nextSpent,
    updated_at: new Date().toISOString(),
  };
  delete next.remaining_usd;
  delete next.status;
  if (typeof extraMutator === "function") {
    extraMutator(next);
  }
  await env.PASS_KV.put(kvKeyForCode(code), JSON.stringify(next));
  return normalizeRecord(next);
}

function canonicalModelId(id) {
  const s = String(id || "").trim();
  const idx = s.indexOf("/");
  return idx >= 0 ? s.slice(idx + 1) : s;
}

function checkCodeAccess(rec, modality, modelId) {
  if (!rec) {
    return errorResponse(401, "pass_invalid", "查無這組試玩邀請碼");
  }
  if (rec.status === "revoked") {
    return errorResponse(403, "pass_revoked", "這組試玩邀請碼已停用");
  }
  if (rec.status === "expired") {
    return errorResponse(403, "pass_expired", "這組試玩邀請碼已超過有效期限");
  }
  if (rec.status === "exhausted" || rec.remaining_usd <= 0) {
    return errorResponse(402, "pass_exhausted", "這組試玩邀請碼的體驗額度已用完", {
      remaining_usd: 0,
      budget_usd: rec.budget_usd,
    });
  }
  if (modality && !rec.modalities.includes(modality)) {
    return errorResponse(
      403,
      "modality_not_allowed",
      `這組試玩邀請碼尚未開放 ${modality} 模態`,
      { modality, allowed_modalities: rec.modalities },
    );
  }
  if (modelId && rec.allowed_models.length > 0) {
    const canon = canonicalModelId(modelId);
    const hit = rec.allowed_models.some((m) => m === modelId || canonicalModelId(m) === canon);
    if (!hit) {
      return errorResponse(
        403,
        "model_not_allowed",
        `這組試玩邀請碼未開放模型 ${modelId}`,
        { model: modelId, allowed_models: rec.allowed_models },
      );
    }
  }
  return null;
}

function extractUsageCost(payload, fallback) {
  const usage = payload && typeof payload === "object" ? payload.usage : null;
  if (usage && typeof usage.cost === "number" && Number.isFinite(usage.cost) && usage.cost >= 0) {
    return usage.cost;
  }
  return fallback;
}

function upstreamHeaders(env, extra = {}) {
  return {
    Authorization: `Bearer ${env.OPENROUTER_API_KEY}`,
    "HTTP-Referer": env.REFERER_URL || "https://github.com/TipsyDrifter/omniapi",
    "X-Title": "OmniAPI Pass",
    ...extra,
  };
}

/** Resolve direct-vendor OpenAI-compatible text upstream when Worker holds that vendor's master key. */
function resolveTextUpstream(request, env) {
  const hint = (request.headers.get("X-OmniAPI-Pass-Provider") || "").trim().toLowerCase();
  if (hint === "openai" && env.OPENAI_API_KEY) {
    return {
      url: `${(env.OPENAI_BASE_URL || DEFAULT_OPENAI_BASE).replace(/\/+$/, "")}/chat/completions`,
      headers: { Authorization: `Bearer ${env.OPENAI_API_KEY}`, "Content-Type": "application/json" },
      includeUsageCost: false,
    };
  }
  if (hint === "deepseek" && env.DEEPSEEK_API_KEY) {
    return {
      url: `${(env.DEEPSEEK_BASE_URL || "https://api.deepseek.com/v1").replace(/\/+$/, "")}/chat/completions`,
      headers: { Authorization: `Bearer ${env.DEEPSEEK_API_KEY}`, "Content-Type": "application/json" },
      includeUsageCost: false,
    };
  }
  if (!env.OPENROUTER_API_KEY) return null;
  const base = (env.OPENROUTER_BASE_URL || DEFAULT_OPENROUTER_BASE).replace(/\/+$/, "");
  return {
    url: `${base}/chat/completions`,
    headers: upstreamHeaders(env, { "Content-Type": "application/json" }),
    includeUsageCost: true,
  };
}

async function handleStatus(env, code) {
  const rec = await loadRecord(env, code);
  if (!rec) {
    return errorResponse(401, "pass_invalid", "體驗伺服器無法辨識這組邀請碼");
  }
  if (rec.status === "revoked") {
    return errorResponse(403, "pass_revoked", "這組邀請碼已被停用");
  }
  if (rec.status === "expired") {
    return errorResponse(403, "pass_expired", "這組邀請碼已超過使用期限");
  }
  return jsonResponse({
    ok: true,
    manifest_version: rec.manifest_version,
    status: rec.status,
    label: rec.label,
    budget_usd: rec.budget_usd,
    spent_usd: rec.spent_usd,
    remaining_usd: rec.remaining_usd,
    modalities: rec.modalities,
    providers: rec.providers,
    routes: rec.routes,
    dispatch_harnesses: rec.dispatch_harnesses,
    allowed_models: rec.allowed_models,
    default_models: rec.default_models,
    expires_at: rec.expires_at || null,
  }, 200, quotaHeaders(rec));
}

async function handleChat(request, env, ctx, code) {
  let body;
  try {
    body = await request.json();
  } catch {
    return errorResponse(400, "invalid_json", "請求內容不是合法的 JSON");
  }
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "text", body?.model);
  if (denied) return denied;

  const target = resolveTextUpstream(request, env);
  if (!target) {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定文字模型上游金鑰");
  }
  const upstreamBody = target.includeUsageCost
    ? { ...body, usage: { ...(body.usage || {}), include: true } }
    : body;
  const upstreamResp = await fetch(target.url, {
    method: "POST",
    headers: target.headers,
    body: JSON.stringify(upstreamBody),
  });

  if (!upstreamResp.ok) {
    const errText = await upstreamResp.text();
    return new Response(errText, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
        ...quotaHeaders(rec),
      },
    });
  }

  // SSE streaming path: pipe through while capturing final usage.cost
  if (upstreamBody.stream && upstreamResp.body) {
    const { readable, writable } = new TransformStream();
    const writer = writable.getWriter();
    const reader = upstreamResp.body.getReader();
    const decoder = new TextDecoder();
    let tail = "";
    let reportedCost = null;

    const pump = (async () => {
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          await writer.write(value);
          const text = tail + decoder.decode(value, { stream: true });
          const lines = text.split("\n");
          tail = lines.pop() || "";
          for (const line of lines) {
            const trimmed = line.trim();
            if (!trimmed.startsWith("data:")) continue;
            const data = trimmed.slice(5).trim();
            if (!data || data === "[DONE]") continue;
            try {
              const parsed = JSON.parse(data);
              if (parsed?.usage && typeof parsed.usage.cost === "number") {
                reportedCost = parsed.usage.cost;
              }
            } catch {
              // ignore partial/non-JSON SSE lines
            }
          }
        }
      } finally {
        await writer.close();
        await persistSpend(env, code, reportedCost ?? FALLBACK_TEXT_COST_USD);
      }
    })();

    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(pump);
    }

    return new Response(readable, {
      status: 200,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache",
        ...quotaHeaders(rec),
      },
    });
  }

  // Non-streaming JSON path
  const payload = await upstreamResp.json();
  const cost = extractUsageCost(payload, FALLBACK_TEXT_COST_USD);
  const updated = (await persistSpend(env, code, cost)) || rec;
  return jsonResponse(payload, 200, quotaHeaders(updated, cost));
}

async function handleImages(request, env, code) {
  let body;
  try {
    body = await request.json();
  } catch {
    return errorResponse(400, "invalid_json", "請求內容不是合法的 JSON");
  }
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "image", body?.model);
  if (denied) return denied;

  if (!env.OPENROUTER_API_KEY) {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定圖片上游金鑰");
  }
  const base = (env.OPENROUTER_BASE_URL || DEFAULT_OPENROUTER_BASE).replace(/\/+$/, "");
  const upstreamResp = await fetch(`${base}/images`, {
    method: "POST",
    headers: upstreamHeaders(env, { "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  if (!upstreamResp.ok) {
    const errText = await upstreamResp.text();
    return new Response(errText, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
        ...quotaHeaders(rec),
      },
    });
  }
  const payload = await upstreamResp.json();
  const n = Math.max(1, Number(body?.n || 1));
  const cost = extractUsageCost(payload, FALLBACK_IMAGE_COST_USD * n);
  const updated = (await persistSpend(env, code, cost)) || rec;
  return jsonResponse(payload, 200, quotaHeaders(updated, cost));
}

async function handleSpeech(request, env, code) {
  let body;
  try {
    body = await request.json();
  } catch {
    return errorResponse(400, "invalid_json", "請求內容不是合法的 JSON");
  }
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "speech", body?.model);
  if (denied) return denied;

  const customUrl = (env.SPEECH_UPSTREAM_URL || "").trim();
  let url = "";
  let headers = { "Content-Type": "application/json" };
  let payloadBody = body;

  if (customUrl) {
    url = customUrl;
    if (env.SPEECH_UPSTREAM_KEY || env.OPENAI_API_KEY) {
      headers.Authorization = `Bearer ${env.SPEECH_UPSTREAM_KEY || env.OPENAI_API_KEY}`;
    }
  } else if (env.OPENAI_API_KEY) {
    url = `${(env.OPENAI_BASE_URL || DEFAULT_OPENAI_BASE).replace(/\/+$/, "")}/audio/speech`;
    headers.Authorization = `Bearer ${env.OPENAI_API_KEY}`;
  } else if (env.ELEVENLABS_API_KEY) {
    const voiceId = encodeURIComponent(body?.voice || "21m00Tcm4TlvDq8ikWAM");
    url = `${(env.ELEVENLABS_BASE_URL || DEFAULT_ELEVENLABS_BASE).replace(/\/+$/, "")}/text-to-speech/${voiceId}`;
    headers["xi-api-key"] = env.ELEVENLABS_API_KEY;
    payloadBody = { text: body?.input || body?.text || "", model_id: body?.model || "eleven_multilingual_v2" };
  } else {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定語音上游金鑰（OPENAI_API_KEY / ELEVENLABS_API_KEY）");
  }

  const upstreamResp = await fetch(url, {
    method: "POST",
    headers,
    body: JSON.stringify(payloadBody),
  });
  if (!upstreamResp.ok) {
    const errText = await upstreamResp.text();
    return new Response(errText, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
        ...quotaHeaders(rec),
      },
    });
  }

  const chars = String(body?.input || body?.text || "").length;
  const cost = Math.max(FALLBACK_SPEECH_COST_USD, Number(((chars / 1000) * 0.015).toFixed(6)));
  const updated = (await persistSpend(env, code, cost)) || rec;
  return new Response(upstreamResp.body, {
    status: 200,
    headers: {
      "Content-Type": upstreamResp.headers.get("Content-Type") || "audio/mpeg",
      ...CORS_HEADERS,
      ...quotaHeaders(updated, cost),
    },
  });
}

async function handleTranscriptions(request, env, code) {
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "transcription", null);
  if (denied) return denied;

  const customUrl = (env.TRANSCRIPTION_UPSTREAM_URL || "").trim();
  const apiKey = env.TRANSCRIPTION_UPSTREAM_KEY || env.OPENAI_API_KEY;
  if (!customUrl && !apiKey) {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定轉錄上游金鑰（OPENAI_API_KEY）");
  }
  const url = customUrl || `${(env.OPENAI_BASE_URL || DEFAULT_OPENAI_BASE).replace(/\/+$/, "")}/audio/transcriptions`;
  const contentType = request.headers.get("Content-Type") || "multipart/form-data";
  const upstreamResp = await fetch(url, {
    method: "POST",
    headers: {
      ...(apiKey ? { Authorization: `Bearer ${apiKey}` } : {}),
      "Content-Type": contentType,
    },
    body: request.body,
  });

  if (!upstreamResp.ok) {
    const errText = await upstreamResp.text();
    return new Response(errText, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
        ...quotaHeaders(rec),
      },
    });
  }

  const respType = upstreamResp.headers.get("Content-Type") || "application/json";
  const rawText = await upstreamResp.text();
  let cost = FALLBACK_TRANSCRIPTION_COST_USD;
  if (respType.includes("json")) {
    try {
      const parsed = JSON.parse(rawText);
      const dur = Number(parsed?.duration);
      if (Number.isFinite(dur) && dur > 0) {
        cost = Math.max(0.001, Number(((dur / 60) * 0.006).toFixed(6)));
      }
      cost = extractUsageCost(parsed, cost);
    } catch {
      // keep fallback cost
    }
  }
  const updated = (await persistSpend(env, code, cost)) || rec;
  return new Response(rawText, {
    status: 200,
    headers: {
      "Content-Type": respType,
      ...CORS_HEADERS,
      ...quotaHeaders(updated, cost),
    },
  });
}

async function handleMusic(request, env, code) {
  let body;
  try {
    body = await request.json();
  } catch {
    return errorResponse(400, "invalid_json", "請求內容不是合法的 JSON");
  }
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "music", body?.model);
  if (denied) return denied;

  const customUrl = (env.MUSIC_UPSTREAM_URL || "").trim();
  let url = "";
  let headers = { "Content-Type": "application/json" };
  let payloadBody = body;

  if (customUrl) {
    url = customUrl;
    if (env.MUSIC_UPSTREAM_KEY) {
      headers.Authorization = `Bearer ${env.MUSIC_UPSTREAM_KEY}`;
    }
  } else if (env.ELEVENLABS_API_KEY) {
    url = `${(env.ELEVENLABS_BASE_URL || DEFAULT_ELEVENLABS_BASE).replace(/\/+$/, "")}/music`;
    headers["xi-api-key"] = env.ELEVENLABS_API_KEY;
    payloadBody = {
      prompt: body?.prompt || "",
      ...(body?.music_length_ms ? { music_length_ms: body.music_length_ms } : {}),
      ...(body?.instrumental ? { force_instrumental: true } : {}),
    };
  } else {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定音樂上游金鑰（ELEVENLABS_API_KEY / MUSIC_UPSTREAM_URL）");
  }

  const upstreamResp = await fetch(url, {
    method: "POST",
    headers,
    body: JSON.stringify(payloadBody),
  });
  if (!upstreamResp.ok) {
    const errText = await upstreamResp.text();
    return new Response(errText, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
        ...quotaHeaders(rec),
      },
    });
  }

  const respType = upstreamResp.headers.get("Content-Type") || "audio/mpeg";
  if (respType.includes("json")) {
    const payload = await upstreamResp.json();
    const cost = extractUsageCost(payload, FALLBACK_MUSIC_COST_USD);
    const updated = (await persistSpend(env, code, cost)) || rec;
    return jsonResponse(payload, 200, quotaHeaders(updated, cost));
  }
  const updated = (await persistSpend(env, code, FALLBACK_MUSIC_COST_USD)) || rec;
  return new Response(upstreamResp.body, {
    status: 200,
    headers: {
      "Content-Type": respType,
      ...CORS_HEADERS,
      ...quotaHeaders(updated, FALLBACK_MUSIC_COST_USD),
    },
  });
}

async function handleVideos(request, env, code, pathname, search) {
  const rec = await loadRecord(env, code);
  if (!env.OPENROUTER_API_KEY) {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定影片上游金鑰");
  }
  const base = (env.OPENROUTER_BASE_URL || DEFAULT_OPENROUTER_BASE).replace(/\/+$/, "");

  if (request.method === "POST" && pathname === "/v1/videos") {
    let body;
    try {
      body = await request.json();
    } catch {
      return errorResponse(400, "invalid_json", "請求內容不是合法的 JSON");
    }
    const denied = checkCodeAccess(rec, "video", body?.model);
    if (denied) return denied;

    const upstreamResp = await fetch(`${base}/videos`, {
      method: "POST",
      headers: upstreamHeaders(env, { "Content-Type": "application/json" }),
      body: JSON.stringify(body),
    });
    const text = await upstreamResp.text();
    return new Response(text, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
        ...quotaHeaders(rec),
      },
    });
  }

  // Polling or downloading an already-submitted video job
  if (!rec) return errorResponse(401, "pass_invalid", "查無這組試玩邀請碼");
  if (!rec.modalities.includes("video")) {
    return errorResponse(403, "modality_not_allowed", "這組試玩邀請碼尚未開放 video 模態");
  }

  const subPath = pathname.replace(/^\/v1/, "");
  const upstreamResp = await fetch(`${base}${subPath}${search || ""}`, {
    method: "GET",
    headers: upstreamHeaders(env),
  });
  if (subPath.endsWith("/content")) {
    return new Response(upstreamResp.body, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "video/mp4",
        ...quotaHeaders(rec),
      },
    });
  }
  const payload = await upstreamResp.json();
  let latest = rec;
  const jobId = payload?.id || subPath.split("/").pop();
  if (upstreamResp.ok && payload?.status === "completed" && jobId && !rec.billed_videos.includes(jobId)) {
    const cost = extractUsageCost(payload, FALLBACK_VIDEO_COST_USD);
    latest = (await persistSpend(env, code, cost, (next) => {
      next.billed_videos = [...(next.billed_videos || []), jobId].slice(-50);
    })) || rec;
  }
  return jsonResponse(payload, upstreamResp.status, quotaHeaders(latest));
}

async function handleDispatchAnthropic(request, env, ctx, code, pathname, search) {
  let body;
  try {
    body = await request.json();
  } catch {
    return errorResponse(400, "invalid_json", "請求內容不是合法的 JSON");
  }
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "dispatch", body?.model);
  if (denied) return denied;

  const subPath = pathname.replace(/^\/v1\/anthropic/, "") || "/v1/messages";
  let url = "";
  let headers = {
    "Content-Type": "application/json",
    "anthropic-version": request.headers.get("anthropic-version") || "2023-06-01",
  };
  if (env.ANTHROPIC_API_KEY && !String(body?.model || "").includes("/")) {
    url = `${(env.ANTHROPIC_BASE_URL || DEFAULT_ANTHROPIC_BASE).replace(/\/+$/, "")}${subPath}${search || ""}`;
    headers["x-api-key"] = env.ANTHROPIC_API_KEY;
  } else if (env.OPENROUTER_API_KEY) {
    const orRoot = (env.OPENROUTER_BASE_URL || DEFAULT_OPENROUTER_BASE).replace(/\/api\/v1\/?$/, "").replace(/\/+$/, "");
    url = `${orRoot}/api${subPath}${search || ""}`;
    headers = { ...headers, ...upstreamHeaders(env) };
  } else {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定派工上游金鑰（ANTHROPIC_API_KEY / OPENROUTER_API_KEY）");
  }

  const upstreamResp = await fetch(url, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
  if (!upstreamResp.ok) {
    const errText = await upstreamResp.text();
    return new Response(errText, {
      status: upstreamResp.status,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
        ...quotaHeaders(rec),
      },
    });
  }
  if (body?.stream && upstreamResp.body) {
    const { readable, writable } = new TransformStream();
    const pump = (async () => {
      try {
        await upstreamResp.body.pipeTo(writable);
      } finally {
        await persistSpend(env, code, FALLBACK_DISPATCH_COST_USD);
      }
    })();
    if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(pump);
    return new Response(readable, {
      status: 200,
      headers: {
        "Content-Type": upstreamResp.headers.get("Content-Type") || "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache",
        ...quotaHeaders(rec),
      },
    });
  }
  const payload = await upstreamResp.json();
  const cost = extractUsageCost(payload, FALLBACK_DISPATCH_COST_USD);
  const updated = (await persistSpend(env, code, cost)) || rec;
  return jsonResponse(payload, 200, quotaHeaders(updated, cost));
}

async function handleDispatchResponses(request, env, code) {
  let body;
  try {
    body = await request.json();
  } catch {
    return errorResponse(400, "invalid_json", "請求內容不是合法的 JSON");
  }
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "dispatch", body?.model);
  if (denied) return denied;

  const apiKey = env.OPENAI_API_KEY || env.OPENROUTER_API_KEY;
  if (!apiKey) {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定派工上游金鑰（OPENAI_API_KEY）");
  }
  const base = env.OPENAI_API_KEY
    ? (env.OPENAI_BASE_URL || DEFAULT_OPENAI_BASE).replace(/\/+$/, "")
    : (env.OPENROUTER_BASE_URL || DEFAULT_OPENROUTER_BASE).replace(/\/+$/, "");
  const upstreamResp = await fetch(`${base}/responses`, {
    method: "POST",
    headers: { Authorization: `Bearer ${apiKey}`, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const text = await upstreamResp.text();
  let updated = rec;
  if (upstreamResp.ok) {
    let cost = FALLBACK_DISPATCH_COST_USD;
    try {
      cost = extractUsageCost(JSON.parse(text), FALLBACK_DISPATCH_COST_USD);
    } catch {}
    updated = (await persistSpend(env, code, cost)) || rec;
  }
  return new Response(text, {
    status: upstreamResp.status,
    headers: {
      "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
      ...quotaHeaders(updated),
    },
  });
}

async function handleDispatchGemini(request, env, code, pathname, search) {
  const rec = await loadRecord(env, code);
  const denied = checkCodeAccess(rec, "dispatch", null);
  if (denied) return denied;

  if (!env.GEMINI_API_KEY) {
    return errorResponse(503, "upstream_not_configured", "閘道尚未設定 Gemini 上游金鑰（GEMINI_API_KEY）");
  }
  const subPath = pathname.replace(/^\/v1\/gemini/, "") || "/";
  const base = (env.GEMINI_BASE_URL || DEFAULT_GEMINI_BASE).replace(/\/+$/, "");
  const upstreamResp = await fetch(`${base}${subPath}${search || ""}`, {
    method: request.method,
    headers: {
      "Content-Type": request.headers.get("Content-Type") || "application/json",
      "x-goog-api-key": env.GEMINI_API_KEY,
    },
    body: request.method === "GET" ? undefined : request.body,
  });
  const updated = upstreamResp.ok ? ((await persistSpend(env, code, FALLBACK_DISPATCH_COST_USD)) || rec) : rec;
  return new Response(upstreamResp.body, {
    status: upstreamResp.status,
    headers: {
      "Content-Type": upstreamResp.headers.get("Content-Type") || "application/json",
      ...CORS_HEADERS,
      ...quotaHeaders(updated),
    },
  });
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    const url = new URL(request.url);
    const { pathname, search } = url;

    if (request.method === "GET" && (pathname === "/health" || pathname === "/")) {
      return jsonResponse({ ok: true, service: "omniapi-pass-worker", manifest_version: MANIFEST_VERSION });
    }

    if (!env.PASS_KV) {
      return errorResponse(500, "misconfigured", "Worker 尚未綁定 PASS_KV");
    }

    const code = extractPassCode(request);
    if (!code) {
      return errorResponse(401, "missing_code", "請在 Authorization Header 帶入邀請碼");
    }

    if (request.method === "GET" && pathname === "/v1/status") {
      return handleStatus(env, code);
    }
    if (request.method === "POST" && pathname === "/v1/chat/completions") {
      return handleChat(request, env, ctx, code);
    }
    if (request.method === "POST" && pathname === "/v1/images") {
      return handleImages(request, env, code);
    }
    if (request.method === "POST" && pathname === "/v1/audio/speech") {
      return handleSpeech(request, env, code);
    }
    if (request.method === "POST" && pathname === "/v1/audio/transcriptions") {
      return handleTranscriptions(request, env, code);
    }
    if (request.method === "POST" && pathname === "/v1/music") {
      return handleMusic(request, env, code);
    }
    if (pathname === "/v1/videos" || pathname.startsWith("/v1/videos/")) {
      return handleVideos(request, env, code, pathname, search);
    }
    if (request.method === "POST" && (pathname === "/v1/anthropic" || pathname.startsWith("/v1/anthropic/"))) {
      return handleDispatchAnthropic(request, env, ctx, code, pathname, search);
    }
    if (request.method === "POST" && pathname === "/v1/responses") {
      return handleDispatchResponses(request, env, code);
    }
    if (pathname === "/v1/gemini" || pathname.startsWith("/v1/gemini/")) {
      return handleDispatchGemini(request, env, code, pathname, search);
    }

    return errorResponse(404, "not_found", `未知的路徑：${pathname}`);
  },
};
