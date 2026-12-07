/**
 * OmniAPI Pass — lightweight Cloudflare Worker relay (OpenRouter gateway).
 *
 * Holds a single master `OPENROUTER_API_KEY` secret inside Cloudflare edge
 * and meters per-invite-code budgets stored in `PASS_KV`. Clients never see
 * the upstream API key.
 *
 * Endpoints:
 *   GET  /health
 *   GET  /v1/status
 *   POST /v1/chat/completions   (streaming & non-streaming)
 *   POST /v1/images
 *   POST /v1/videos             (only when code.modalities includes "video")
 *   GET  /v1/videos/:id
 *   GET  /v1/videos/:id/content
 */

const DEFAULT_OPENROUTER_BASE = "https://openrouter.ai/api/v1";
const DEFAULT_MODALITIES = ["text", "image"];
const DEFAULT_MODELS = {
  cheap: "deepseek/deepseek-chat",
  standard: "google/gemini-2.5-flash",
  strong: "anthropic/claude-sonnet-4.5",
  image: "black-forest-labs/flux-2-pro",
};

// Conservative fallback cost estimates if upstream omits usage.cost
const FALLBACK_TEXT_COST_USD = 0.002;
const FALLBACK_IMAGE_COST_USD = 0.04;
const FALLBACK_VIDEO_COST_USD = 0.25;

function jsonResponse(body, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Title",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      ...extraHeaders,
    },
  });
}

function errorResponse(status, code, message, extra = {}) {
  return jsonResponse({ error: { code, message, ...extra } }, status);
}

function extractBearer(request) {
  const auth = request.headers.get("Authorization") || "";
  const match = auth.match(/^Bearer\s+(.+)$/i);
  return match ? match[1].trim() : "";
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
    ? raw.modalities.filter((m) => ["text", "image", "video"].includes(m))
    : [...DEFAULT_MODALITIES];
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
    label: raw.label || "朋友試玩券",
    budget_usd: budget,
    spent_usd: Number(spent.toFixed(6)),
    remaining_usd: remaining,
    modalities,
    allowed_models,
    default_models,
    billed_videos,
    status,
  };
}

function quotaHeaders(rec) {
  return {
    "X-OmniAPI-Pass-Budget": rec.budget_usd.toFixed(6),
    "X-OmniAPI-Pass-Spent": rec.spent_usd.toFixed(6),
    "X-OmniAPI-Pass-Remaining": rec.remaining_usd.toFixed(6),
  };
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
  if (modelId && rec.allowed_models.length > 0 && !rec.allowed_models.includes(modelId)) {
    return errorResponse(
      403,
      "model_not_allowed",
      `這組試玩邀請碼未開放模型 ${modelId}`,
      { model: modelId, allowed_models: rec.allowed_models },
    );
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
    status: rec.status,
    label: rec.label,
    budget_usd: rec.budget_usd,
    spent_usd: rec.spent_usd,
    remaining_usd: rec.remaining_usd,
    modalities: rec.modalities,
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

  const upstreamBody = {
    ...body,
    usage: { ...(body.usage || {}), include: true },
  };
  const base = (env.OPENROUTER_BASE_URL || DEFAULT_OPENROUTER_BASE).replace(/\/+$/, "");
  const upstreamResp = await fetch(`${base}/chat/completions`, {
    method: "POST",
    headers: upstreamHeaders(env, { "Content-Type": "application/json" }),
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
  return jsonResponse(payload, 200, quotaHeaders(updated));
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
  return jsonResponse(payload, 200, quotaHeaders(updated));
}

async function handleVideos(request, env, code, pathname, search) {
  const rec = await loadRecord(env, code);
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

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          "Access-Control-Allow-Origin": "*",
          "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Title",
          "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        },
      });
    }

    const url = new URL(request.url);
    const { pathname, search } = url;

    if (request.method === "GET" && (pathname === "/health" || pathname === "/")) {
      return jsonResponse({ ok: true, service: "omniapi-pass-worker" });
    }

    if (!env.OPENROUTER_API_KEY) {
      return errorResponse(500, "misconfigured", "Worker 尚未設定 OPENROUTER_API_KEY");
    }
    if (!env.PASS_KV) {
      return errorResponse(500, "misconfigured", "Worker 尚未綁定 PASS_KV");
    }

    const code = extractBearer(request);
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
    if (pathname === "/v1/videos" || pathname.startsWith("/v1/videos/")) {
      return handleVideos(request, env, code, pathname, search);
    }

    return errorResponse(404, "not_found", `未知的路徑：${pathname}`);
  },
};
