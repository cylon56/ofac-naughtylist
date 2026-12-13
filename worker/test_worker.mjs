import { describe, it, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import worker, { normalizeAddress, _resetCache } from "./index.js";

const DATASET_SHA = "a".repeat(64);
const EVM_ADDR_RAW = "0x7F367cC41522cE07553e823bf3be79A889DEbe1B";
const EVM_ADDR_NORM = EVM_ADDR_RAW.toLowerCase();
const BTC_BECH32_RAW = "bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh";
const TRON_ADDR = "TNPeeaaFB7K9cmo4uQpcU32zGK8G1NYqeL";

const FIXTURES = {
  "/metadata.json": {
    schema_version: "2.0.0",
    ofac_date_of_issue: "2026-10-19",
    source_xml_sha256: "b".repeat(64),
    dataset_sha256: DATASET_SHA,
    last_updated: "2026-10-20T00:05:00Z",
    last_checked: "2026-10-20T00:05:00Z",
    total_addresses: 3,
    total_unique_entities: 2,
    chains: { ethereum: 1, bitcoin: 1, tron: 1 },
    ofac_tickers_found: ["ETH", "XBT", "USDT"],
  },
  // Address records carry compact entity summaries only (as published).
  "/by-address.json": {
    [EVM_ADDR_NORM]: {
      address: EVM_ADDR_RAW,
      address_normalized: EVM_ADDR_NORM,
      chain: "ethereum",
      chains: ["ethereum"],
      ofac_tickers: ["ETH"],
      evm_compatible: true,
      entity_id: 39498,
      entity_name: "LAZARUS GROUP",
      programs: ["CYBER2", "DPRK3"],
      date_listed: "2022-04-14",
      entity_designation_date: "2019-09-13",
      first_seen: "2022-04-14",
      entities: [
        {
          entity_id: 39498,
          entity_name: "LAZARUS GROUP",
          party_type: "Entity",
          programs: ["CYBER2", "DPRK3"],
          entity_designation_date: "2019-09-13",
        },
      ],
    },
    [BTC_BECH32_RAW]: {
      address: BTC_BECH32_RAW,
      address_normalized: BTC_BECH32_RAW,
      chain: "bitcoin",
      chains: ["bitcoin"],
      ofac_tickers: ["XBT"],
      evm_compatible: false,
      entity_id: 39498,
      entity_name: "LAZARUS GROUP",
      programs: ["CYBER2", "DPRK3"],
      date_listed: "2023-08-23",
      entity_designation_date: "2019-09-13",
      first_seen: "2023-08-23",
      entities: [
        {
          entity_id: 39498,
          entity_name: "LAZARUS GROUP",
          party_type: "Entity",
          programs: ["CYBER2", "DPRK3"],
          entity_designation_date: "2019-09-13",
        },
      ],
    },
    [TRON_ADDR]: {
      address: TRON_ADDR,
      address_normalized: TRON_ADDR,
      chain: "tron",
      chains: ["tron"],
      ofac_tickers: ["USDT"],
      evm_compatible: false,
      entity_id: 41001,
      entity_name: "GARANTEX EUROPE OU",
      programs: ["RUSSIA-EO14024"],
      date_listed: "2025-03-06",
      entity_designation_date: "2022-04-05",
      first_seen: "2025-03-06",
      entities: [
        {
          entity_id: 41001,
          entity_name: "GARANTEX EUROPE OU",
          party_type: "Entity",
          programs: ["RUSSIA-EO14024"],
          entity_designation_date: "2022-04-05",
        },
      ],
    },
  },
  "/entities.json": {
    total_entities: 2,
    entities: [
      {
        entity_id: 39498,
        entity_name: "LAZARUS GROUP",
        party_type: "Entity",
        programs: ["CYBER2", "DPRK3"],
        entity_designation_date: "2019-09-13",
        aliases: ["HIDDEN COBRA", "ZINC"],
        comments: ["North Korean state-sponsored cyber group."],
        related_entities: [{ entity_id: "40001", entity_name: "BLUENOROFF", relation_type: "Associate Of" }],
        address_count: 2,
        chains: ["ethereum", "bitcoin"],
        addresses: [EVM_ADDR_RAW, BTC_BECH32_RAW],
      },
      {
        entity_id: 41001,
        entity_name: "GARANTEX EUROPE OU",
        party_type: "Entity",
        programs: ["RUSSIA-EO14024"],
        entity_designation_date: "2022-04-05",
        aliases: ["GARANTEX"],
        comments: [],
        related_entities: [],
        address_count: 1,
        chains: ["tron"],
        addresses: [TRON_ADDR],
      },
    ],
  },
  "/changelog/latest.json": {
    date: "2026-10-20",
    ofac_date_of_issue: "2026-10-19",
    added_count: 1,
    removed_count: 0,
    added: [{ address: TRON_ADDR, chain: "tron", entity_name: "GARANTEX EUROPE OU" }],
    removed: [],
  },
};

function makeEnv(overrides = {}) {
  const files = { ...FIXTURES, ...overrides };
  const calls = [];
  return {
    calls,
    ASSETS: {
      async fetch(request) {
        const { pathname } = new URL(request.url);
        calls.push(pathname);
        if (!(pathname in files) || files[pathname] === null) {
          return new Response("Not Found", { status: 404 });
        }
        return new Response(JSON.stringify(files[pathname]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      },
    },
  };
}

async function req(env, path, init = {}) {
  return worker.fetch(new Request(`https://ofac.test${path}`, init), env);
}

describe("normalizeAddress", () => {
  it("normalizes EVM and Bech32 BTC addresses and preserves Base58 casing", () => {
    assert.equal(normalizeAddress(`  ${EVM_ADDR_RAW}  `), EVM_ADDR_NORM);
    assert.equal(normalizeAddress(BTC_BECH32_RAW.toUpperCase()), BTC_BECH32_RAW);
    assert.equal(normalizeAddress(` ${TRON_ADDR} `), TRON_ADDR);
  });
});

describe("GET /v1/check/:address", () => {
  beforeEach(() => _resetCache());

  it("matches case-insensitive EVM address with cross-chain warning, CORS, and ETag", async () => {
    const env = makeEnv();
    const res = await req(env, `/v1/check/${EVM_ADDR_RAW}`);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), "*");
    assert.equal(res.headers.get("ETag"), `"${DATASET_SHA}"`);
    assert.equal(res.headers.get("Cache-Control"), "public, max-age=300, stale-while-revalidate=86400");

    const data = await res.json();
    assert.equal(data.sanctioned, true);
    assert.equal(data.query, EVM_ADDR_RAW);
    assert.equal(data.address_normalized, EVM_ADDR_NORM);
    assert.equal(data.evm_cross_chain_warning, true);
    assert.equal(data.match.entity_id, 39498);
    assert.deepEqual(data.match.entities[0].aliases, ["HIDDEN COBRA", "ZINC"]);
    assert.deepEqual(data.match.entities[0].comments, ["North Korean state-sponsored cyber group."]);
    assert.equal(data.match.entities[0].related_entities[0].entity_name, "BLUENOROFF");
    assert.equal(data.match.entities[0].party_type, "Entity");
    assert.equal(data.provenance.dataset_sha256, DATASET_SHA);
    assert.equal(data.provenance.ofac_date_of_issue, "2026-10-19");

    // Verify ETag 304 conditional response
    const res304 = await req(env, `/v1/check/${EVM_ADDR_RAW}`, {
      headers: { "If-None-Match": `"${DATASET_SHA}"` },
    });
    assert.equal(res304.status, 304);
  });

  it("matches exact-case Tron and case-insensitive Bech32 Bitcoin without EVM warning", async () => {
    const env = makeEnv();
    const tronRes = await req(env, `/v1/check/${TRON_ADDR}`);
    const tronData = await tronRes.json();
    assert.equal(tronData.sanctioned, true);
    assert.equal(tronData.evm_cross_chain_warning, false);

    const btcRes = await req(env, `/v1/check/${BTC_BECH32_RAW.toUpperCase()}`);
    const btcData = await btcRes.json();
    assert.equal(btcData.sanctioned, true);
    assert.equal(btcData.address_normalized, BTC_BECH32_RAW);
    assert.equal(btcData.evm_cross_chain_warning, false);
  });

  it("falls back to the compact entity summary when entities.json lacks the entity", async () => {
    const env = makeEnv({ "/entities.json": { total_entities: 0, entities: [] } });
    const data = await (await req(env, `/v1/check/${TRON_ADDR}`)).json();
    assert.equal(data.sanctioned, true);
    assert.deepEqual(data.match.entities, FIXTURES["/by-address.json"][TRON_ADDR].entities);

    _resetCache();
    const missing = makeEnv({ "/entities.json": null });
    const res = await req(missing, `/v1/check/${TRON_ADDR}`);
    assert.equal(res.status, 200);
    assert.equal((await res.json()).match.entities[0].entity_name, "GARANTEX EUROPE OU");
  });

  it("returns sanctioned: false on miss and handles OPTIONS preflight", async () => {
    const env = makeEnv();
    const res = await req(env, "/v1/check/0x0000000000000000000000000000000000000000");
    assert.equal(res.status, 200);
    const data = await res.json();
    assert.equal(data.sanctioned, false);
    assert.equal(data.match, null);
    assert.equal(data.evm_cross_chain_warning, false);

    const opt = await req(env, "/v1/check/0x0000000000000000000000000000000000000000", { method: "OPTIONS" });
    assert.equal(opt.status, 204);
    assert.equal(opt.headers.get("Access-Control-Allow-Origin"), "*");
  });
});

describe("POST /v1/check/batch", () => {
  beforeEach(() => _resetCache());

  it("checks mixed hit/miss addresses and caches static assets in isolate", async () => {
    const env = makeEnv();
    const res = await req(env, "/v1/check/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        addresses: [EVM_ADDR_RAW, "0x0000000000000000000000000000000000000000", TRON_ADDR],
      }),
    });
    assert.equal(res.status, 200);
    const data = await res.json();
    assert.equal(data.checked, 3);
    assert.equal(data.sanctioned_count, 2);
    assert.equal(data.results[0].sanctioned, true);
    assert.equal(data.results[1].sanctioned, false);
    assert.equal(data.results[2].sanctioned, true);
    assert.deepEqual(data.results[2].match.entities[0].aliases, ["GARANTEX"]);
    assert.deepEqual(data.results[0].match.entities[0].aliases, ["HIDDEN COBRA", "ZINC"]);
    assert.equal(data.provenance.schema_version, "2.0.0");

    // Second request should reuse module-level cache without refetching ASSETS
    const callsBefore = env.calls.length;
    await req(env, `/v1/check/${TRON_ADDR}`);
    assert.equal(env.calls.length, callsBefore);
  });

  it("returns 400 when batch exceeds 1,000 addresses or payload is invalid", async () => {
    const env = makeEnv();
    const overLimit = Array.from({ length: 1001 }, (_, i) => `0x${String(i).padStart(40, "0")}`);
    const res1 = await req(env, "/v1/check/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ addresses: overLimit }),
    });
    assert.equal(res1.status, 400);

    const res2 = await req(env, "/v1/check/batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ addresses: "not-an-array" }),
    });
    assert.equal(res2.status, 400);
  });
});

describe("GET /v1/hash-prefix/:prefix", () => {
  beforeEach(() => _resetCache());

  it("returns matching full SHA-256 hashes for a valid 5-char hex prefix", async () => {
    const env = makeEnv();
    const expectedHash = createHash("sha256").update(EVM_ADDR_NORM).digest("hex");
    const upperPrefix = expectedHash.slice(0, 5).toUpperCase();

    const res = await req(env, `/v1/hash-prefix/${upperPrefix}`);
    assert.equal(res.status, 200);
    const data = await res.json();
    assert.equal(data.prefix, expectedHash.slice(0, 5));
    assert.ok(data.count >= 1);
    assert.ok(data.hashes.includes(expectedHash));
    assert.equal(data.provenance.dataset_sha256, DATASET_SHA);
  });

  it("returns 400 for invalid prefixes", async () => {
    const env = makeEnv();
    for (const bad of ["abcd", "abcdef", "zzzzz", "1234g"]) {
      const res = await req(env, `/v1/hash-prefix/${bad}`);
      assert.equal(res.status, 400, `Expected 400 for prefix "${bad}"`);
    }
  });
});

describe("GET /v1/shields.json", () => {
  beforeEach(() => _resetCache());

  it("returns Shields.io endpoint badge JSON", async () => {
    const env = makeEnv();
    const res = await req(env, "/v1/shields.json");
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("ETag"), `"${DATASET_SHA}"`);
    const badge = await res.json();
    assert.deepEqual(badge, {
      schemaVersion: 1,
      label: "OFAC sanctioned",
      message: "3 addresses (3 chains)",
      color: "red",
    });
  });
});

describe("MCP endpoint (/mcp)", () => {
  beforeEach(() => _resetCache());

  async function mcpCall(env, body) {
    return req(env, "/mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  it("serves GET discovery, initialize, notifications/initialized, and tools/list", async () => {
    const env = makeEnv();
    const infoRes = await req(env, "/mcp");
    assert.equal(infoRes.status, 200);
    const info = await infoRes.json();
    assert.equal(info.protocolVersion, "2025-03-26");
    assert.equal(info.tools.length, 4);

    const initRes = await mcpCall(env, { jsonrpc: "2.0", id: 1, method: "initialize", params: {} });
    assert.equal(initRes.status, 200);
    const init = await initRes.json();
    assert.equal(init.result.protocolVersion, "2025-03-26");
    assert.equal(init.result.serverInfo.name, "ofac-naughtylist");

    const notifRes = await mcpCall(env, { jsonrpc: "2.0", method: "notifications/initialized" });
    assert.equal(notifRes.status, 202);

    const listRes = await mcpCall(env, { jsonrpc: "2.0", id: 2, method: "tools/list" });
    const list = await listRes.json();
    assert.deepEqual(
      list.result.tools.map((t) => t.name),
      ["check_address", "search_entities", "get_entity_wallets", "get_recent_changes"]
    );
  });

  it("executes all 4 MCP tools/call tools including graceful 404 on missing changelog", async () => {
    const env = makeEnv();

    // 1. check_address
    const r1 = await (
      await mcpCall(env, {
        jsonrpc: "2.0",
        id: 10,
        method: "tools/call",
        params: { name: "check_address", arguments: { address: EVM_ADDR_RAW } },
      })
    ).json();
    const p1 = JSON.parse(r1.result.content[0].text);
    assert.equal(p1.sanctioned, true);
    assert.equal(p1.evm_cross_chain_warning, true);
    assert.deepEqual(p1.match.entities[0].aliases, ["HIDDEN COBRA", "ZINC"]);
    assert.equal(p1.match.entities[0].related_entities[0].entity_name, "BLUENOROFF");

    // 2. search_entities (alias substring + limit)
    const r2 = await (
      await mcpCall(env, {
        jsonrpc: "2.0",
        id: 11,
        method: "tools/call",
        params: { name: "search_entities", arguments: { query: "hidden cobra", limit: 5 } },
      })
    ).json();
    const p2 = JSON.parse(r2.result.content[0].text);
    assert.equal(p2.total_matches, 1);
    assert.equal(p2.entities[0].entity_id, 39498);

    // 3. get_entity_wallets (by ID and by name)
    const r3 = await (
      await mcpCall(env, {
        jsonrpc: "2.0",
        id: 12,
        method: "tools/call",
        params: { name: "get_entity_wallets", arguments: { entity_id_or_name: "41001" } },
      })
    ).json();
    const p3 = JSON.parse(r3.result.content[0].text);
    assert.equal(p3.found, true);
    assert.deepEqual(p3.entity.addresses, [TRON_ADDR]);

    // 4. get_recent_changes (present)
    const r4 = await (
      await mcpCall(env, {
        jsonrpc: "2.0",
        id: 13,
        method: "tools/call",
        params: { name: "get_recent_changes", arguments: {} },
      })
    ).json();
    const p4 = JSON.parse(r4.result.content[0].text);
    assert.equal(p4.available, true);
    assert.equal(p4.added_count, 1);

    // 4b. get_recent_changes when /changelog/latest.json is 404
    _resetCache();
    const envNoLog = makeEnv({ "/changelog/latest.json": null });
    const r4b = await (
      await mcpCall(envNoLog, {
        jsonrpc: "2.0",
        id: 14,
        method: "tools/call",
        params: { name: "get_recent_changes", arguments: {} },
      })
    ).json();
    const p4b = JSON.parse(r4b.result.content[0].text);
    assert.equal(p4b.available, false);
    assert.equal(p4b.added_count, 0);
  });
});

describe("Static fallback and OpenAPI spec integrity", () => {
  beforeEach(() => _resetCache());

  it("delegates non-API routes directly to env.ASSETS", async () => {
    const env = makeEnv();
    const res = await req(env, "/metadata.json");
    assert.equal(res.status, 200);
    const meta = await res.json();
    assert.equal(meta.dataset_sha256, DATASET_SHA);
    assert.deepEqual(env.calls, ["/metadata.json"]);
  });

  it("static/openapi.json is valid OpenAPI 3.1.0 with all core paths", () => {
    const spec = JSON.parse(readFileSync(new URL("../static/openapi.json", import.meta.url), "utf8"));
    assert.equal(spec.openapi, "3.1.0");
    for (const p of [
      "/v1/check/{address}",
      "/v1/check/batch",
      "/v1/hash-prefix/{prefix}",
      "/v1/shields.json",
      "/mcp",
    ]) {
      assert.ok(spec.paths[p], `Missing OpenAPI path: ${p}`);
    }
  });

  it("returns 429 when API_LIMIT rate limiter blocks a request", async () => {
    const env = makeEnv();
    env.API_LIMIT = { async limit() { return { success: false }; } };
    const res = await req(env, "/v1/shields.json");
    assert.equal(res.status, 429);
    assert.equal(res.headers.get("Retry-After"), "60");
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), "*");
    const body = await res.json();
    assert.match(body.error, /Rate limit/i);
  });
});
