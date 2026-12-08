/**
 * GET /api/health — 배포 및 Be My Agent 2.1.0 프록시 설정 상태 확인 (비밀키 원문 비노출).
 */

const DEFAULT_AGENT_URL = "https://medipass-9579a2.agent.be-myagent.ai/agent/v1/run";

export default function handler(req, res) {
  if (req.method !== "GET" && req.method !== "HEAD") {
    res.setHeader("Allow", "GET, HEAD");
    return res.status(405).json({ error: "Method Not Allowed" });
  }

  const runUrl = (process.env.BE_MY_AGENT_RUN_URL || DEFAULT_AGENT_URL).trim();
  const hasApiKey = Boolean((process.env.BE_MY_AGENT_API_KEY || "").trim());
  // NCP Maps Web Dynamic Map JS API(ncpKeyId)용 공개 Client ID만 전달 (Client Secret은 절대 미노출)
  const naverMapClientId = (process.env.NCP_MAP_CLIENT_ID || "").trim();
  let endpointHost = "";
  try {
    endpointHost = new URL(runUrl).host;
  } catch {
    endpointHost = "invalid-url";
  }

  res.setHeader("Cache-Control", "no-store");
  return res.status(200).json({
    status: "ok",
    service: "medipass-web",
    release: "2.1.0",
    endpoint_host: endpointHost,
    be_my_agent_proxy_ready: hasApiKey,
    naver_map_ready: Boolean(naverMapClientId),
    naver_map_client_id: naverMapClientId,
  });
}
