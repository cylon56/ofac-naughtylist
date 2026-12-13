/**
 * OFAC Naughty List — zero-dependency Cloudflare Worker API & MCP Server.
 * Lazily loads static JSON build artifacts from env.ASSETS and caches them per isolate.
 */

const PROTOCOL_VERSION = "2025-03-26";
const SERVER_INFO = { name: "ofac-naughtylist", version: "1.0.0" };
const MAX_BATCH_SIZE = 1000;
const EVM_RE = /^0x[0-9a-fA-F]{40}$/;
const BECH32_RE = /^(?:bc1|tb1|ltc1)[0-9a-zA-Z]+$/i;
const HASH_PREFIX_RE = /^[0-9a-fA-F]{5}$/;

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Accept, Mcp-Session-Id",
};
const CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=86400";

const encoder = new TextEncoder();
const assetCache = new Map();
let hashIndexPromise = null;
let entityIndexPromise = null;

export function _resetCache() {
  assetCache.clear();
  hashIndexPromise = null;
  entityIndexPromise = null;
}

export function normalizeAddress(addr) {
  if (typeof addr !== "string") return "";
  const trimmed = addr.trim();
  return EVM_RE.test(trimmed) || BECH32_RE.test(trimmed) ? trimmed.toLowerCase() : trimmed;
}

function loadAssetJson(env, path, { optional = false } = {}) {
  if (assetCache.has(path)) return assetCache.get(path);
  const promise = (async () => {
    const res = await env.ASSETS.fetch(new Request(`https://assets.local${path}`));
    if (res.status === 404 && optional) return null;
    if (!res.ok) throw new Error(`Failed to load ${path}: HTTP ${res.status}`);
    return res.json();
  })().catch((err) => {
    assetCache.delete(path);
    throw err;
  });
  assetCache.set(path, promise);
  return promise;
}

async function sha256Hex(value) {
  const digest = await crypto.subtle.digest("SHA-256", encoder.encode(value));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

function getHashPrefixIndex(env) {
  if (hashIndexPromise) return hashIndexPromise;
  hashIndexPromise = (async () => {
    const byAddress = await loadAssetJson(env, "/by-address.json");
    const index = new Map();
    const hashes = await Promise.all(Object.keys(byAddress).map(sha256Hex));
    for (const hex of hashes) {
      const prefix = hex.slice(0, 5);
      let list = index.get(prefix);
      if (!list) index.set(prefix, (list = []));
      list.push(hex);
    }
    for (const list of index.values()) list.sort();
    return index;
  })().catch((err) => {
    hashIndexPromise = null;
    throw err;
  });
  return hashIndexPromise;
}

// Address records carry compact entity summaries; aliases, comments and
// related_entities live only in /entities.json and are joined in here.
function getEntityIndex(env) {
  if (entityIndexPromise) return entityIndexPromise;
  entityIndexPromise = loadAssetJson(env, "/entities.json", { optional: true })
    .then((doc) => new Map((doc?.entities || []).map((e) => [String(e.entity_id), e])))
    .catch((err) => {
      entityIndexPromise = null;
      throw err;
    });
  return entityIndexPromise;
}

function enrichEntity(summary, entityIndex) {
  const full = entityIndex.get(String(summary?.entity_id));
  if (!full) return summary;
  return {
    ...summary,
    aliases: full.aliases ?? [],
    comments: full.comments ?? [],
    related_entities: full.related_entities ?? [],
  };
}

async function loadLookup(env) {
  const [byAddress, entityIndex] = await Promise.all([
    loadAssetJson(env, "/by-address.json"),
    getEntityIndex(env).catch(() => new Map()),
  ]);
  return { byAddress, entityIndex };
}

function buildProvenance(meta) {
  return {
    ofac_date_of_issue: meta?.ofac_date_of_issue ?? null,
    dataset_sha256: meta?.dataset_sha256 ?? null,
    last_updated: meta?.last_updated ?? null,
    schema_version: meta?.schema_version ?? null,
  };
}

function buildHeaders(meta, extra = {}) {
  const headers = {
    ...CORS_HEADERS,
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": CACHE_CONTROL,
    ...extra,
  };
  if (meta?.dataset_sha256) headers.ETag = `"${meta.dataset_sha256}"`;
  return headers;
}

function jsonResponse(body, meta, status = 200, request = null, extraHeaders = {}) {
  const headers = buildHeaders(meta, extraHeaders);
  if (
    status === 200 &&
    request?.method === "GET" &&
    headers.ETag &&
    request.headers.get("If-None-Match") === headers.ETag
  ) {
    return new Response(null, { status: 304, headers });
  }
  return new Response(JSON.stringify(body), { status, headers });
}

function checkRecord(query, { byAddress, entityIndex }) {
  const address_normalized = normalizeAddress(query);
  const record = address_normalized ? (byAddress[address_normalized] ?? null) : null;
  const match = record && Array.isArray(record.entities)
    ? { ...record, entities: record.entities.map((e) => enrichEntity(e, entityIndex)) }
    : record;
  return {
    sanctioned: match !== null,
    query,
    address_normalized,
    match,
    evm_cross_chain_warning: Boolean(match?.evm_compatible),
  };
}

function aliasText(alias) {
  return typeof alias === "string" ? alias : String(alias?.name ?? "");
}

const MCP_TOOLS = [
  {
    name: "check_address",
    description: "Check whether a cryptocurrency address appears on the OFAC SDN sanctioned list.",
    annotations: { readOnlyHint: true },
    inputSchema: {
      type: "object",
      properties: { address: { type: "string", description: "Blockchain address to screen" } },
      required: ["address"],
    },
  },
  {
    name: "search_entities",
    description: "Search OFAC-sanctioned entities by name, alias, sanctions program, or entity ID.",
    annotations: { readOnlyHint: true },
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", description: "Case-insensitive search substring" },
        limit: { type: "integer", minimum: 1, maximum: 100, default: 20 },
      },
      required: ["query"],
    },
  },
  {
    name: "get_entity_wallets",
    description: "Retrieve all sanctioned cryptocurrency wallets associated with a specific entity ID or name.",
    annotations: { readOnlyHint: true },
    inputSchema: {
      type: "object",
      properties: {
        entity_id_or_name: { type: "string", description: "OFAC entity ID, exact name, alias, or substring" },
      },
      required: ["entity_id_or_name"],
    },
  },
  {
    name: "get_recent_changes",
    description: "Return the most recent OFAC digital currency address additions and delistings.",
    annotations: { readOnlyHint: true },
    inputSchema: { type: "object", properties: {} },
  },
];

async function runMcpTool(name, args, env, meta) {
  const provenance = buildProvenance(meta);
  if (name === "check_address") {
    if (typeof args?.address !== "string" || !args.address.trim()) {
      throw { code: -32602, message: "Missing required string parameter: address" };
    }
    return { ...checkRecord(args.address, await loadLookup(env)), provenance };
  }
  if (name === "search_entities") {
    if (typeof args?.query !== "string" || !args.query.trim()) {
      throw { code: -32602, message: "Missing required string parameter: query" };
    }
    const limit = Math.min(100, Math.max(1, Number.isInteger(args.limit) ? args.limit : 20));
    const q = args.query.trim().toLowerCase();
    const { entities = [] } = await loadAssetJson(env, "/entities.json");
    const matches = entities.filter((e) => {
      if (String(e.entity_id ?? "").toLowerCase().includes(q)) return true;
      if (String(e.entity_name ?? "").toLowerCase().includes(q)) return true;
      if ((e.programs || []).some((p) => String(p).toLowerCase().includes(q))) return true;
      return (e.aliases || []).some((a) => aliasText(a).toLowerCase().includes(q));
    });
    const sliced = matches.slice(0, limit);
    return { query: args.query, total_matches: matches.length, returned: sliced.length, entities: sliced, provenance };
  }
  if (name === "get_entity_wallets") {
    const raw = args?.entity_id_or_name;
    const key = typeof raw === "number" ? String(raw) : typeof raw === "string" ? raw.trim() : "";
    if (!key) throw { code: -32602, message: "Missing required parameter: entity_id_or_name" };
    const q = key.toLowerCase();
    const { entities = [] } = await loadAssetJson(env, "/entities.json");
    const entity =
      entities.find((e) => String(e.entity_id) === key) ||
      entities.find(
        (e) =>
          String(e.entity_name ?? "").toLowerCase() === q ||
          (e.aliases || []).some((a) => aliasText(a).toLowerCase() === q)
      ) ||
      entities.find(
        (e) =>
          String(e.entity_name ?? "").toLowerCase().includes(q) ||
          (e.aliases || []).some((a) => aliasText(a).toLowerCase().includes(q))
      ) ||
      null;
    return { found: entity !== null, query: key, entity, provenance };
  }
  if (name === "get_recent_changes") {
    const latest = await loadAssetJson(env, "/changelog/latest.json", { optional: true });
    return latest
      ? { available: true, ...latest, provenance }
      : { available: false, date: null, ofac_date_of_issue: null, added_count: 0, removed_count: 0, added: [], removed: [], provenance };
  }
  throw { code: -32602, message: `Unknown tool: ${name}` };
}

async function handleMcp(request, env, meta) {
  if (request.method === "GET") {
    return jsonResponse(
      { ...SERVER_INFO, protocolVersion: PROTOCOL_VERSION, transport: "streamable-http", capabilities: { tools: {} }, tools: MCP_TOOLS },
      meta,
      200,
      request
    );
  }
  if (request.method !== "POST") {
    return jsonResponse({ error: "Method not allowed" }, meta, 405, null, { Allow: "GET, POST, OPTIONS" });
  }
  let rpc;
  try {
    rpc = await request.json();
  } catch {
    return jsonResponse({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } }, meta, 400);
  }
  const { id = null, method, params = {} } = rpc || {};
  if (method === "notifications/initialized") {
    return rpc.id === undefined || rpc.id === null
      ? new Response(null, { status: 202, headers: buildHeaders(meta) })
      : jsonResponse({ jsonrpc: "2.0", id, result: {} }, meta);
  }
  if (method === "initialize") {
    return jsonResponse(
      { jsonrpc: "2.0", id, result: { protocolVersion: PROTOCOL_VERSION, capabilities: { tools: {} }, serverInfo: SERVER_INFO } },
      meta
    );
  }
  if (method === "ping") return jsonResponse({ jsonrpc: "2.0", id, result: {} }, meta);
  if (method === "tools/list") return jsonResponse({ jsonrpc: "2.0", id, result: { tools: MCP_TOOLS } }, meta);
  if (method === "tools/call") {
    try {
      const payload = await runMcpTool(params?.name, params?.arguments || {}, env, meta);
      return jsonResponse(
        {
          jsonrpc: "2.0",
          id,
          result: {
            content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
            structuredContent: payload,
            isError: false,
          },
        },
        meta
      );
    } catch (err) {
      const code = typeof err?.code === "number" ? err.code : -32603;
      return jsonResponse({ jsonrpc: "2.0", id, error: { code, message: err?.message || "Internal error" } }, meta);
    }
  }
  return jsonResponse({ jsonrpc: "2.0", id, error: { code: -32601, message: `Method not found: ${method}` } }, meta);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const { pathname } = url;
    const isApiRoute =
      pathname === "/v1/check/batch" ||
      pathname.startsWith("/v1/check/") ||
      pathname.startsWith("/v1/hash-prefix/") ||
      pathname === "/v1/shields.json" ||
      pathname === "/mcp";

    if (!isApiRoute) return env.ASSETS.fetch(request);
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: { ...CORS_HEADERS, "Access-Control-Max-Age": "86400" } });
    }

    if (env.API_LIMIT) {
      const ip = request.headers.get("CF-Connecting-IP") || "unknown";
      const { success } = await env.API_LIMIT.limit({ key: ip });
      if (!success) {
        return new Response(JSON.stringify({ error: "Rate limit exceeded" }), {
          status: 429,
          headers: { ...CORS_HEADERS, "Content-Type": "application/json; charset=utf-8", "Retry-After": "60" },
        });
      }
    }

    const meta = await loadAssetJson(env, "/metadata.json");
    if (pathname === "/mcp") return handleMcp(request, env, meta);

    if (pathname === "/v1/shields.json") {
      if (request.method !== "GET") return jsonResponse({ error: "Method not allowed" }, meta, 405, null, { Allow: "GET, OPTIONS" });
      const chains = Array.isArray(meta.chains)
        ? meta.chains.length
        : Object.entries(meta.chains || {}).filter(([, v]) =>
            typeof v === "number" ? v > 0 : (v?.count ?? v?.address_count ?? 1) > 0
          ).length;
      return jsonResponse(
        { schemaVersion: 1, label: "OFAC sanctioned", message: `${meta.total_addresses ?? 0} addresses (${chains} chains)`, color: "red" },
        meta,
        200,
        request
      );
    }

    if (pathname === "/v1/check/batch") {
      if (request.method !== "POST") return jsonResponse({ error: "Method not allowed" }, meta, 405, null, { Allow: "POST, OPTIONS" });
      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ error: "Invalid JSON body" }, meta, 400);
      }
      if (!Array.isArray(body?.addresses) || body.addresses.some((a) => typeof a !== "string")) {
        return jsonResponse({ error: "Expected JSON body { addresses: string[] }" }, meta, 400);
      }
      if (body.addresses.length > MAX_BATCH_SIZE) {
        return jsonResponse({ error: `Batch exceeds maximum of ${MAX_BATCH_SIZE} addresses` }, meta, 400);
      }
      const lookup = await loadLookup(env);
      const results = body.addresses.map((addr) => checkRecord(addr, lookup));
      const sanctioned_count = results.reduce((n, r) => n + (r.sanctioned ? 1 : 0), 0);
      return jsonResponse({ checked: results.length, sanctioned_count, results, provenance: buildProvenance(meta) }, meta);
    }

    if (pathname.startsWith("/v1/check/")) {
      if (request.method !== "GET") return jsonResponse({ error: "Method not allowed" }, meta, 405, null, { Allow: "GET, OPTIONS" });
      let query;
      try {
        query = decodeURIComponent(pathname.slice("/v1/check/".length));
      } catch {
        return jsonResponse({ error: "Malformed address encoding" }, meta, 400);
      }
      if (!query.trim()) return jsonResponse({ error: "Address parameter is required" }, meta, 400);
      return jsonResponse({ ...checkRecord(query, await loadLookup(env)), provenance: buildProvenance(meta) }, meta, 200, request);
    }

    if (pathname.startsWith("/v1/hash-prefix/")) {
      if (request.method !== "GET") return jsonResponse({ error: "Method not allowed" }, meta, 405, null, { Allow: "GET, OPTIONS" });
      const rawPrefix = pathname.slice("/v1/hash-prefix/".length);
      if (!HASH_PREFIX_RE.test(rawPrefix)) {
        return jsonResponse({ error: "Hash prefix must be exactly 5 hexadecimal characters" }, meta, 400);
      }
      const prefix = rawPrefix.toLowerCase();
      const index = await getHashPrefixIndex(env);
      const hashes = index.get(prefix) || [];
      return jsonResponse({ prefix, count: hashes.length, hashes, provenance: buildProvenance(meta) }, meta, 200, request);
    }

    return env.ASSETS.fetch(request);
  },
};
