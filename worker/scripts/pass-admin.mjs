#!/usr/bin/env node
/**
 * OmniAPI Pass invite code admin CLI (zero external dependencies).
 *
 * Wraps `npx wrangler kv key ...` so you can issue, inspect, top up, or revoke
 * trial invite codes in one command.
 *
 * Usage:
 *   node scripts/pass-admin.mjs create --budget 2 --label "小明試玩" --days 30 [--allow-video] [--dry-run]
 *   node scripts/pass-admin.mjs list
 *   node scripts/pass-admin.mjs inspect OMNI-XXXX-XXXX
 *   node scripts/pass-admin.mjs topup OMNI-XXXX-XXXX --add 2
 *   node scripts/pass-admin.mjs revoke OMNI-XXXX-XXXX
 *   node scripts/pass-admin.mjs delete OMNI-XXXX-XXXX
 */

import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"; // omits 0/O/1/I

function randomBlock(len = 4) {
  const bytes = crypto.randomBytes(len);
  let out = "";
  for (let i = 0; i < len; i++) {
    out += ALPHABET[bytes[i] % ALPHABET.length];
  }
  return out;
}

export function generateInviteCode(prefix = "OMNI") {
  return `${prefix.toUpperCase()}-${randomBlock(4)}-${randomBlock(4)}`;
}

function parseArgs(argv) {
  const cmd = argv[0];
  const pos = [];
  const flags = {};
  for (let i = 1; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const key = a.slice(2);
      const next = argv[i + 1];
      if (!next || next.startsWith("--")) {
        flags[key] = true;
      } else {
        flags[key] = next;
        i++;
      }
    } else {
      pos.push(a);
    }
  }
  return { cmd, pos, flags };
}

function quoteShellArg(arg) {
  const s = String(arg);
  if (/^[A-Za-z0-9_./:\\-]+$/.test(s)) return s;
  return `"${s.replace(/"/g, '\\"')}"`;
}

function runWrangler(args, dryRun = false) {
  const full = ["-y", "wrangler", ...args];
  if (dryRun) {
    console.log("[dry-run] npx", full.map(quoteShellArg).join(" "));
    return { status: 0, stdout: "" };
  }
  const res =
    process.platform === "win32"
      ? spawnSync(`npx ${full.map(quoteShellArg).join(" ")}`, { encoding: "utf-8", shell: true })
      : spawnSync("npx", full, { encoding: "utf-8" });
  if (res.status !== 0) {
    console.error(res.stderr || res.stdout || "wrangler 執行失敗");
    process.exit(res.status || 1);
  }
  return res;
}

function putKvJson(key, record, flags, dryRun = false) {
  const payload = JSON.stringify(record);
  if (dryRun) {
    console.log("[dry-run] KV payload:", payload);
    runWrangler(["kv", "key", "put", "--binding", "PASS_KV", ...kvScopeFlags(flags), key, "--path", "<tmp.json>"], true);
    return;
  }
  // Always upload via --path so Windows cmd.exe never strips quotes from JSON arguments.
  const tmpFile = path.join(os.tmpdir(), `omniapi-pass-${crypto.randomBytes(6).toString("hex")}.json`);
  try {
    fs.writeFileSync(tmpFile, payload, "utf-8");
    runWrangler(["kv", "key", "put", "--binding", "PASS_KV", ...kvScopeFlags(flags), key, "--path", tmpFile], false);
  } finally {
    try {
      fs.unlinkSync(tmpFile);
    } catch {}
  }
}

function kvScopeFlags(flags) {
  return flags.local ? ["--local"] : ["--remote"];
}

function main() {
  const { cmd, pos, flags } = parseArgs(process.argv.slice(2));
  const dry = Boolean(flags["dry-run"]);

  if (!cmd || cmd === "-h" || cmd === "--help") {
    console.log(`OmniAPI Pass 邀請碼管理工具

用法：
  node scripts/pass-admin.mjs create --budget 2 --label "朋友試玩" [--days 30] [--allow-video] [--code OMNI-...] [--dry-run]
  node scripts/pass-admin.mjs list
  node scripts/pass-admin.mjs inspect <CODE>
  node scripts/pass-admin.mjs topup <CODE> --add 2
  node scripts/pass-admin.mjs revoke <CODE>
  node scripts/pass-admin.mjs delete <CODE>

加上 --local 可改為操作本機 wrangler dev KV。`);
    return;
  }

  if (cmd === "list") {
    const res = runWrangler(["kv", "key", "list", "--binding", "PASS_KV", ...kvScopeFlags(flags), "--prefix", "pass:"], dry);
    if (!dry) {
      const items = JSON.parse(res.stdout || "[]");
      if (!items.length) {
        console.log("目前帳本內沒有任何邀請碼。");
        return;
      }
      console.log(`共 ${items.length} 組邀請碼：`);
      for (const item of items) {
        console.log(`  - ${String(item.name || "").replace(/^pass:/, "")}`);
      }
    }
    return;
  }

  if (cmd === "create") {
    const code = (flags.code || generateInviteCode(flags.prefix || "OMNI")).trim().toUpperCase();
    const budget = Number(flags.budget ?? 2);
    if (!Number.isFinite(budget) || budget <= 0) {
      console.error("錯誤：--budget 必須是大於 0 的美金數字");
      process.exit(2);
    }
    const days = Number(flags.days ?? 30);
    const expiresAt = days > 0 ? new Date(Date.now() + days * 86400 * 1000).toISOString() : null;
    const modalities = ["text", "image"];
    if (flags["allow-video"]) modalities.push("video");
    const allowedModels = flags.models ? String(flags.models).split(",").map((s) => s.trim()).filter(Boolean) : [];

    const record = {
      label: flags.label || "朋友試玩券",
      budget_usd: budget,
      spent_usd: 0,
      modalities,
      allowed_models: allowedModels,
      expires_at: expiresAt,
      revoked: false,
      created_at: new Date().toISOString(),
    };

    putKvJson(`pass:${code}`, record, flags, dry);
    console.log("\n已建立邀請碼：");
    console.log(`  邀請碼：${code}`);
    console.log(`  名稱  ：${record.label}`);
    console.log(`  額度  ：$${budget.toFixed(2)} USD`);
    console.log(`  模態  ：${modalities.join(", ")}`);
    console.log(`  效期  ：${expiresAt || "無期限"}`);
    return;
  }

  const code = (pos[0] || "").trim().toUpperCase();
  if (!code) {
    console.error(`錯誤：${cmd} 需要指定邀請碼`);
    process.exit(2);
  }
  const key = `pass:${code}`;

  if (cmd === "inspect") {
    const res = runWrangler(["kv", "key", "get", "--binding", "PASS_KV", ...kvScopeFlags(flags), key], dry);
    if (!dry) {
      console.log(JSON.stringify(JSON.parse(res.stdout), null, 2));
    }
    return;
  }

  if (cmd === "delete") {
    runWrangler(["kv", "key", "delete", "--binding", "PASS_KV", ...kvScopeFlags(flags), key], dry);
    console.log(`已刪除邀請碼 ${code}`);
    return;
  }

  if (cmd === "topup" || cmd === "revoke") {
    const res = runWrangler(["kv", "key", "get", "--binding", "PASS_KV", ...kvScopeFlags(flags), key], dry);
    const cur = dry ? { label: "dry-run", budget_usd: 2, spent_usd: 1, revoked: false } : JSON.parse(res.stdout);
    if (cmd === "topup") {
      const add = Number(flags.add ?? 0);
      if (!Number.isFinite(add) || add <= 0) {
        console.error("錯誤：topup 需要 --add <美金數值>");
        process.exit(2);
      }
      cur.budget_usd = Number((Number(cur.budget_usd || 0) + add).toFixed(6));
      cur.revoked = false;
    } else {
      cur.revoked = true;
    }
    cur.updated_at = new Date().toISOString();
    putKvJson(key, cur, flags, dry);
    console.log(cmd === "topup" ? `已為 ${code} 加額，總額度 $${cur.budget_usd.toFixed(2)}` : `已停用邀請碼 ${code}`);
    return;
  }

  console.error(`未知指令：${cmd}`);
  process.exit(2);
}

if (import.meta.url === `file://${process.argv[1].replace(/\\/g, "/")}` || process.argv[1]?.endsWith("pass-admin.mjs")) {
  main();
}
