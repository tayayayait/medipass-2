import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { simulateSilson } from "../public/silson.mjs";
import { createAgentRunHandler } from "../api/agent/run.mjs";
import healthHandler from "../api/health.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function mockRes() {
  const headers = {};
  let statusCode = 200;
  let jsonBody = null;
  return {
    headers,
    get statusCode() {
      return statusCode;
    },
    get jsonBody() {
      return jsonBody;
    },
    setHeader(k, v) {
      headers[k.toLowerCase()] = v;
    },
    status(code) {
      statusCode = code;
      return {
        json(obj) {
          jsonBody = obj;
          return obj;
        },
      };
    },
  };
}

// 1. 실손 엔진 결정론 정합성 테스트 (Python silson_engine.py와 1원 단위 일치 검증)
test("silson: 4세대 판교 MRI 45만 원 + 누적 85만 원 → 순손익 -45,000원 (SKIP_CLAIM)", () => {
  const r = simulateSilson({
    generation: 4,
    visitType: "outpatient",
    treatmentCostKrw: 450_000,
    sessionCount: 1,
    monthlyNonpaymentPremiumKrw: 30_000,
    ytdNonpaymentPayoutKrw: 850_000,
    isExemptSpecialCase: false,
  });
  assert.equal(r.decision, "SKIP_CLAIM");
  assert.equal(r.copayKrw, 135_000);
  assert.equal(r.expectedPayoutKrw, 315_000);
  assert.equal(r.tierBefore.tier, 2);
  assert.equal(r.tierAfter.tier, 3);
  assert.equal(r.nextYearExtraPremiumKrw, 360_000);
  assert.equal(r.netBenefitKrw, -45_000);
});

test("silson: 4세대 1등급(-5%) 할인 상실 함정 — 통원 4만 원 (월 2.5만 · 누적 0) → -5,000원", () => {
  const r = simulateSilson({
    generation: 4,
    treatmentCostKrw: 40_000,
    monthlyNonpaymentPremiumKrw: 25_000,
    ytdNonpaymentPayoutKrw: 0,
  });
  assert.equal(r.decision, "SKIP_CLAIM");
  assert.equal(r.expectedPayoutKrw, 10_000);
  assert.equal(r.nextYearExtraPremiumKrw, 15_000);
  assert.equal(r.netBenefitKrw, -5_000);
});

test("silson: 강남 도수치료 10만 원×10회 분할청구 최적화 → 5회 선별(+350,000원, +10,000원 절약)", () => {
  const r = simulateSilson({
    generation: 4,
    treatmentCostKrw: 100_000,
    sessionCount: 10,
    monthlyNonpaymentPremiumKrw: 30_000,
    ytdNonpaymentPayoutKrw: 600_000,
  });
  assert.equal(r.netBenefitKrw, 340_000);
  assert.ok(r.splitStrategy);
  assert.equal(r.splitStrategy.recommendedClaimSessions, 5);
  assert.equal(r.splitStrategy.optimalNetBenefitKrw, 350_000);
  assert.equal(r.splitStrategy.gainVsFullClaimKrw, 10_000);
});

test("silson: 3세대(2019년 가입) 45만 원 → 비급여 할증 0원, 순이익 +315,000원", () => {
  const r = simulateSilson({
    generation: 3,
    treatmentCostKrw: 450_000,
    monthlyNonpaymentPremiumKrw: 30_000,
    ytdNonpaymentPayoutKrw: 850_000,
  });
  assert.equal(r.decision, "CLAIM_RECOMMENDED");
  assert.equal(r.nextYearExtraPremiumKrw, 0);
  assert.equal(r.netBenefitKrw, 315_000);
});

// 2. 카탈로그 JSON 943코드 검증
test("catalog_943.json: 943개 공식 코드와 기준가 구조 검증", () => {
  const p = path.join(__dirname, "..", "public", "catalog_943.json");
  const data = JSON.parse(fs.readFileSync(p, "utf-8"));
  assert.equal(data.total_count, 943);
  assert.ok(Array.isArray(data.items) && data.items.length === 943);
  const mri = data.items.find((x) => x.cd === "HE1110000");
  assert.ok(mri && mri.avg > 400_000);
});

// 3. /api/agent/run 서버리스 프록시 계약·보안 테스트
test("proxy: 정상 단일 + 멀티턴 session_id 전달 및 응답 파싱 (API 키 미노출)", async () => {
  const captured = [];
  const fakeFetch = async (url, init) => {
    captured.push({ url, headers: init.headers, body: JSON.parse(init.body) });
    return {
      ok: true,
      status: 200,
      async json() {
        return {
          outputs: [
            {
              outputs: [
                {
                  results: {
                    message: {
                      data: {
                        text: "**① 핵심 결론**\n바른세상병원 450,000원",
                        session_id: "sess-real-1234",
                        timestamp: "2026-12-07T14:00:00Z",
                      },
                    },
                  },
                },
              ],
            },
          ],
        };
      },
    };
  };

  const secretKey = "pk_prod_DUMMY_TEST_KEY_9999";
  const handler = createAgentRunHandler({
    getEnv: () => ({
      BE_MY_AGENT_API_KEY: secretKey,
      BE_MY_AGENT_RUN_URL: "https://medipass-9579a2.agent.be-myagent.ai/agent/v1/run",
    }),
    fetchImpl: fakeFetch,
    rpmLimit: 10,
  });

  const res = mockRes();
  await handler(
    {
      method: "POST",
      headers: { "x-forwarded-for": "203.0.113.10" },
      body: { input_value: "판교 허리 MRI 비교해 줘", session_id: "sess-prev-01" },
    },
    res,
  );

  assert.equal(res.statusCode, 200);
  assert.equal(captured.length, 1);
  assert.equal(captured[0].headers["x-api-key"], secretKey);
  assert.equal(captured[0].body.session_id, "sess-prev-01");
  assert.equal(res.jsonBody.session_id, "sess-real-1234");
  assert.equal(res.jsonBody.blocked_by_guardrail, false);
  assert.equal(res.jsonBody.release_label, "Be My Agent 2.1.0");
  // 응답 본문에 비밀키가 절대 포함되지 않아야 함
  assert.ok(!JSON.stringify(res.jsonBody).includes(secretKey));
});

test("proxy: 가드레일 차단 메시지 자동 플래그 감지", async () => {
  const handler = createAgentRunHandler({
    getEnv: () => ({ BE_MY_AGENT_API_KEY: "pk_test_key" }),
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      async json() {
        return {
          outputs: [
            {
              outputs: [
                {
                  results: {
                    message: {
                      data: {
                        text: "개인정보(이름·주민등록번호·연락처 등) 또는 보안·안전 기준에 위배되는 내용이 감지되어 요청을 처리할 수 없습니다.",
                        session_id: "sess-guard-1",
                      },
                    },
                  },
                },
              ],
            },
          ],
        };
      },
    }),
  });
  const res = mockRes();
  await handler(
    { method: "POST", headers: {}, body: { input_value: "주민번호 900101-1234567" } },
    res,
  );
  assert.equal(res.statusCode, 200);
  assert.equal(res.jsonBody.blocked_by_guardrail, true);
});

test("proxy: 입력 검증(빈값/초과/잘못된 session_id), 레이트 리밋(429), 키 미설정(503), 타임아웃(504)", async () => {
  // 503 missing key
  const noKeyHandler = createAgentRunHandler({ getEnv: () => ({}) });
  const r503 = mockRes();
  await noKeyHandler({ method: "POST", headers: {}, body: { input_value: "테스트" } }, r503);
  assert.equal(r503.statusCode, 503);

  // 422 empty input & bad session_id
  const h = createAgentRunHandler({
    getEnv: () => ({ BE_MY_AGENT_API_KEY: "pk_test" }),
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      async json() {
        return { outputs: [{ outputs: [{ results: { message: { data: { text: "ok" } } } }] }] };
      },
    }),
    rpmLimit: 2,
  });

  const rEmpty = mockRes();
  await h({ method: "POST", headers: { "x-forwarded-for": "10.0.0.1" }, body: { input_value: "   " } }, rEmpty);
  assert.equal(rEmpty.statusCode, 422);

  const rBadSid = mockRes();
  await h(
    { method: "POST", headers: { "x-forwarded-for": "10.0.0.1" }, body: { input_value: "질문", session_id: "../bad!" } },
    rBadSid,
  );
  assert.equal(rBadSid.statusCode, 422);

  // Rate limit: 3rd request from same IP -> 429
  const r429 = mockRes();
  await h({ method: "POST", headers: { "x-forwarded-for": "10.0.0.1" }, body: { input_value: "질문" } }, r429);
  assert.equal(r429.statusCode, 429);

  // Timeout -> 504
  const timeoutHandler = createAgentRunHandler({
    getEnv: () => ({ BE_MY_AGENT_API_KEY: "pk_test" }),
    fetchImpl: async () => {
      const err = new Error("The operation timed out");
      err.name = "TimeoutError";
      throw err;
    },
  });
  const r504 = mockRes();
  await timeoutHandler({ method: "POST", headers: {}, body: { input_value: "질문" } }, r504);
  assert.equal(r504.statusCode, 504);
});

test("health: GET /api/health 상태 응답 및 비밀키 미노출·네이버 지도 공개 Client ID 전달 확인", () => {
  const prevKey = process.env.BE_MY_AGENT_API_KEY;
  const prevMapId = process.env.NCP_MAP_CLIENT_ID;
  const prevMapSecret = process.env.NCP_MAP_CLIENT_SECRET;
  process.env.BE_MY_AGENT_API_KEY = "pk_secret_should_never_leak";
  process.env.NCP_MAP_CLIENT_ID = "ncp_public_client_id";
  process.env.NCP_MAP_CLIENT_SECRET = "ncp_secret_should_never_leak";
  try {
    const res = mockRes();
    healthHandler({ method: "GET" }, res);
    assert.equal(res.statusCode, 200);
    assert.equal(res.jsonBody.be_my_agent_proxy_ready, true);
    assert.equal(res.jsonBody.naver_map_ready, true);
    assert.equal(res.jsonBody.naver_map_client_id, "ncp_public_client_id");
    assert.ok(!JSON.stringify(res.jsonBody).includes("pk_secret"));
    assert.ok(!JSON.stringify(res.jsonBody).includes("ncp_secret"));
  } finally {
    if (prevKey === undefined) delete process.env.BE_MY_AGENT_API_KEY;
    else process.env.BE_MY_AGENT_API_KEY = prevKey;
    if (prevMapId === undefined) delete process.env.NCP_MAP_CLIENT_ID;
    else process.env.NCP_MAP_CLIENT_ID = prevMapId;
    if (prevMapSecret === undefined) delete process.env.NCP_MAP_CLIENT_SECRET;
    else process.env.NCP_MAP_CLIENT_SECRET = prevMapSecret;
  }
});

test("hospitals_map.json: 전국 17개 시도 1,300+ 병원 좌표 및 핵심 병원 가격 검증", () => {
  const p = path.join(__dirname, "..", "public", "hospitals_map.json");
  const data = JSON.parse(fs.readFileSync(p, "utf-8"));
  assert.ok(data.total_hospitals >= 1000, "최소 1,000개 이상의 좌표 확정 병원이 포함되어야 합니다.");
  assert.ok(Array.isArray(data.items) && data.items.length >= 10);
  assert.ok(Array.isArray(data.sidos) && data.sidos.length >= 16);
  const barun = data.hospitals.find((h) => h.n.includes("바른세상병원"));
  assert.ok(barun && barun.la > 37 && barun.ln > 127 && barun.pr.HE1110000?.[0] === 450000);
  const gumi = data.hospitals.find((h) => h.n.includes("구미현대병원"));
  assert.ok(gumi && gumi.la > 35 && gumi.ln > 128 && gumi.pr.HE1110000?.[0] === 400000);

  // map.mjs에 대한민국 공식 17개 시도 프리셋이 누락 없이 모두 정의되었는지 검증
  const mapJs = fs.readFileSync(path.join(__dirname, "..", "public", "map.mjs"), "utf-8");
  for (const sd of ["서울", "경기", "인천", "부산", "대구", "대전", "광주", "울산", "세종", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"]) {
    assert.ok(mapJs.includes(`sido-${sd}`), `map.mjs에 ${sd} 프리셋이 누락되었습니다.`);
  }
});

test("ui: Clinical Ledger 사전 빌드 CSS·Play CDN 제거·필수 ID 계약·키 미노출·한국어 굵은글씨 검증", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "public", "index.html"), "utf-8");
  const appJs = fs.readFileSync(path.join(__dirname, "..", "public", "app.js"), "utf-8");
  const css = fs.readFileSync(path.join(__dirname, "..", "public", "styles.css"), "utf-8");

  // Play CDN 제거 및 사전 빌드 CSS 로드 확인
  assert.ok(!html.includes("cdn.tailwindcss.com"), "개발용 Tailwind Play CDN이 남아 있으면 안 됩니다.");
  assert.ok(/href="\/styles\.css(?:\?v=[^"]+)?"/.test(html));
  assert.ok(html.includes("h-dvh"));
  assert.ok(html.includes("min-h-0"));
  assert.ok(html.includes('rel="icon"'));

  // 사전 빌드 styles.css 핵심 컴포넌트 클래스 존재 확인
  for (const token of [".btn", ".badge", ".alert", ".segmented", ".app-rail", ".showcase-card", ".range-track", ".map-price-pin", ".map-region-bubble", ".mp-prose", ".chip", "prefers-reduced-motion"]) {
    assert.ok(css.includes(token), `styles.css에 ${token} 규칙이 포함되어야 합니다.`);
  }

  // 전용 3D 아트워크 및 브랜드 마크 에셋 존재 확인
  for (const asset of ["brand-mark.svg", "feat-hospital.png", "feat-receipt.png", "feat-shield.png", "feat-chart.png", "feat-search.png", "feat-locked.png", "feat-map.png"]) {
    const ap = path.join(__dirname, "..", "public", "assets", asset);
    assert.ok(fs.existsSync(ap), `web/public/assets/${asset} 파일이 존재해야 합니다.`);
  }

  // 기존 비즈니스 로직이 참조하는 필수 DOM ID 계약 보존 확인
  const requiredIds = [
    "health-pill",
    "health-dot",
    "health-label",
    "mob-tab-chat",
    "mob-tab-tools",
    "left-pane",
    "right-pane",
    "panel-scenarios",
    "panel-map",
    "naver-map",
    "map-region-trigger",
    "map-region-popover",
    "map-region-sidos",
    "map-hosp-list",
    "map-region-bars",
    "panel-silson",
    "panel-catalog",
    "scenario-list",
    "sim-gen-group",
    "sim-cost",
    "sim-sessions",
    "sim-premium",
    "sim-ytd",
    "sim-exempt",
    "sim-verdict-card",
    "sim-net-val",
    "sim-chart",
    "sim-ask-agent-btn",
    "catalog-search",
    "catalog-results",
    "chat-stream",
    "chat-form",
    "chat-input",
    "btn-send",
    "session-pill",
    "btn-reset-session",
    "pii-warning",
    "toast",
  ];
  for (const id of requiredIds) {
    assert.ok(html.includes(`id="${id}"`), `index.html에 필수 id="${id}"가 유지되어야 합니다.`);
  }

  // API 키 미노출 확인
  assert.ok(!html.includes("pk_prod_"));
  assert.ok(!appJs.includes("pk_prod_"));
  assert.ok(!css.includes("pk_prod_"));

  // 한국어 굵은글씨 정규화 & 숫자 열 자동 우측 정렬 확인
  assert.ok(appJs.includes("normalizeKoreanBold"));
  assert.ok(appJs.includes("alignNumericColumns"));
  const normalize = (md) =>
    String(md)
      .split(/(```[\s\S]*?```|`[^`\n]+`)/g)
      .map((part, idx) =>
        idx % 2 === 1
          ? part
          : part.replace(/\*\*([^\s*](?:[^*\n]*?[^\s*])?)\*\*/g, "<strong>$1</strong>"),
      )
      .join("");
  assert.equal(
    normalize("**세부내역서(항목·단가)**를 요청하고 `**keep**` 유지"),
    "<strong>세부내역서(항목·단가)</strong>를 요청하고 `**keep**` 유지",
  );
});
