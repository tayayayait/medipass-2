/**
 * POST /api/agent/run — Be My Agent 2.1.0 운영 엔드포인트 서버 전용 프록시.
 *
 * 보안 원칙:
 * 1. BE_MY_AGENT_API_KEY는 서버 환경변수에서만 읽고 브라우저에 절대 노출하지 않습니다.
 * 2. Zero-Storage: 사용자 질문·응답 원문을 로그/DB/파일에 일절 저장하지 않습니다.
 * 3. IP 기준 슬라이딩 윈도우 레이트 리밋 + 입력 길이 제한 + 업스트림 타임아웃 적용.
 */

const DEFAULT_AGENT_URL = "https://medipass-9579a2.agent.be-myagent.ai/agent/v1/run";
const MAX_INPUT_CHARS = 1500;
const SESSION_ID_RE = /^[A-Za-z0-9_-]{4,80}$/;

function createRateLimiter(limitPerMin) {
  const buckets = new Map();
  return function allow(ip, nowMs = Date.now()) {
    const windowMs = 60_000;
    const prev = buckets.get(ip) || [];
    const recent = prev.filter((ts) => nowMs - ts < windowMs);
    if (recent.length >= limitPerMin) {
      buckets.set(ip, recent);
      return { allowed: false, retryAfterSec: Math.max(1, Math.ceil((windowMs - (nowMs - recent[0])) / 1000)) };
    }
    recent.push(nowMs);
    buckets.set(ip, recent);
    // 메모리 누수 방지
    if (buckets.size > 500) {
      for (const [k, arr] of buckets.entries()) {
        if (!arr.length || nowMs - arr[arr.length - 1] >= windowMs) buckets.delete(k);
      }
    }
    return { allowed: true, retryAfterSec: 0 };
  };
}

function getClientIp(req) {
  const xff = req.headers?.["x-forwarded-for"];
  if (typeof xff === "string" && xff.trim()) {
    return xff.split(",")[0].trim();
  }
  const realIp = req.headers?.["x-real-ip"];
  if (typeof realIp === "string" && realIp.trim()) {
    return realIp.trim();
  }
  return req.socket?.remoteAddress || "unknown";
}

function extractAgentOutput(raw) {
  const topOut = raw?.outputs?.[0]?.outputs?.[0];
  const msg = topOut?.results?.message;
  const data = msg?.data || {};
  const text =
    (typeof data.text === "string" && data.text) ||
    (typeof msg?.text === "string" && msg.text) ||
    (typeof topOut?.artifacts?.message === "string" && topOut.artifacts.message) ||
    "";
  const sessionId =
    (typeof data.session_id === "string" && data.session_id) ||
    (typeof raw?.session_id === "string" && raw.session_id) ||
    "";
  const timestamp = typeof data.timestamp === "string" ? data.timestamp : new Date().toISOString();
  return { text, sessionId, timestamp };
}

function isGuardrailBlockText(text) {
  return (
    text.includes("개인정보(이름·주민등록번호·연락처 등)") ||
    text.includes("보안·안전 기준에 위배되는 내용이 감지되어 요청을 처리할 수 없습니다")
  );
}

export function createAgentRunHandler(options = {}) {
  const getEnv = options.getEnv || (() => process.env);
  const fetchImpl = options.fetchImpl || fetch;
  const rpmLimit = Number(options.rpmLimit ?? (Number(process.env.AGENT_PROXY_RPM_LIMIT) || 10));
  const timeoutMs = Number(options.timeoutMs ?? (Number(process.env.AGENT_PROXY_TIMEOUT_MS) || 115_000));
  const checkLimit = createRateLimiter(Math.max(1, rpmLimit));

  return async function handler(req, res) {
    res.setHeader("Cache-Control", "no-store, max-age=0");

    if (req.method !== "POST") {
      res.setHeader("Allow", "POST");
      return res.status(405).json({ error: "POST 요청만 허용됩니다." });
    }

    const env = getEnv();
    const apiKey = (env.BE_MY_AGENT_API_KEY || "").trim();
    const runUrl = (env.BE_MY_AGENT_RUN_URL || DEFAULT_AGENT_URL).trim();

    if (!apiKey) {
      return res.status(503).json({
        error: "서버에 Be My Agent API 키(BE_MY_AGENT_API_KEY)가 설정되지 않았습니다.",
      });
    }

    const ip = getClientIp(req);
    const rate = checkLimit(ip);
    if (!rate.allowed) {
      res.setHeader("Retry-After", String(rate.retryAfterSec));
      return res.status(429).json({
        error: `요청이 너무 많습니다. ${rate.retryAfterSec}초 후에 다시 시도해 주세요.`,
      });
    }

    let body = req.body;
    if (typeof body === "string") {
      try {
        body = JSON.parse(body);
      } catch {
        return res.status(400).json({ error: "올바른 JSON 본문이 아닙니다." });
      }
    }
    if (!body || typeof body !== "object") {
      return res.status(400).json({ error: "요청 본문이 비어 있습니다." });
    }

    const inputValue = typeof body.input_value === "string" ? body.input_value.trim() : "";
    if (!inputValue) {
      return res.status(422).json({ error: "질문 내용을 입력해 주세요." });
    }
    if (inputValue.length > MAX_INPUT_CHARS) {
      return res.status(422).json({
        error: `질문은 최대 ${MAX_INPUT_CHARS.toLocaleString()}자까지 입력할 수 있습니다.`,
      });
    }

    let sessionId = "";
    if (typeof body.session_id === "string" && body.session_id.trim()) {
      const candidate = body.session_id.trim();
      if (!SESSION_ID_RE.test(candidate)) {
        return res.status(422).json({ error: "유효하지 않은 session_id 형식입니다." });
      }
      sessionId = candidate;
    }

    const upstreamPayload = { input_value: inputValue };
    if (sessionId) {
      upstreamPayload.session_id = sessionId;
    }

    const startedAt = Date.now();
    try {
      const upstreamRes = await fetchImpl(runUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "x-api-key": apiKey,
        },
        body: JSON.stringify(upstreamPayload),
        signal: AbortSignal.timeout(timeoutMs),
      });

      const latencyMs = Date.now() - startedAt;

      if (!upstreamRes.ok) {
        if (upstreamRes.status === 401 || upstreamRes.status === 403) {
          return res.status(502).json({
            error: "Be My Agent 운영 엔드포인트 인증에 실패했습니다. 운영자 키 상태를 확인해 주세요.",
            upstream_status: upstreamRes.status,
          });
        }
        return res.status(502).json({
          error: `Be My Agent 운영 엔드포인트 응답 오류 (HTTP ${upstreamRes.status}). 잠시 후 다시 시도해 주세요.`,
          upstream_status: upstreamRes.status,
        });
      }

      const rawJson = await upstreamRes.json();
      const parsed = extractAgentOutput(rawJson);
      if (!parsed.text) {
        return res.status(502).json({
          error: "에이전트 응답 본문을 해석하지 못했습니다. 잠시 후 다시 시도해 주세요.",
        });
      }

      let endpointHost = "medipass-9579a2.agent.be-myagent.ai";
      try {
        endpointHost = new URL(runUrl).host;
      } catch {
        // 기본값 유지
      }

      return res.status(200).json({
        text: parsed.text,
        session_id: parsed.sessionId || sessionId,
        latency_ms: latencyMs,
        release_label: "Be My Agent 2.1.0",
        endpoint_host: endpointHost,
        blocked_by_guardrail: isGuardrailBlockText(parsed.text),
        timestamp: parsed.timestamp,
      });
    } catch (err) {
      const isTimeout =
        err?.name === "TimeoutError" ||
        err?.name === "AbortError" ||
        String(err?.message || "").toLowerCase().includes("timeout");
      if (isTimeout) {
        return res.status(504).json({
          error: "에이전트 분석 시간이 초과되었습니다(115초). 질문을 조금 더 구체화해 다시 시도해 주세요.",
        });
      }
      return res.status(502).json({
        error: "Be My Agent 운영 서버 연결 중 일시적인 네트워크 오류가 발생했습니다.",
      });
    }
  };
}

export default createAgentRunHandler();
