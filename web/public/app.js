import { simulateSilson } from "/silson.mjs";

/* ---------- 0. Scenario data (프롬프트 원문은 2.1.0 실검증과 동일하게 유지) ---------- */
const SCENARIOS = [
  {
    id: "s1",
    num: "01",
    title: "판교 허리 MRI + 4세대 할증 반전",
    result: "바른세상 45만 원 · 순손익 -45,000원",
    requiresSession: false,
    prompt:
      "판교역 근처 허리 MRI 공시 가격이 낮은 일반 병원 3곳을 비교하고, 가상 4세대 실손(통원 45만 원, 월 비급여 특약료 3만 원, 직전 1년 수령액 85만 원, 산정특례 미적용) 청구 손익을 계산해 줘.",
  },
  {
    id: "s2",
    num: "02",
    title: "멀티턴 이어묻기 (2019년 3세대 전환)",
    result: "같은 세션 · +315,000원",
    requiresSession: true,
    prompt:
      "방금 1위로 추천해 준 병원(45만 원) 기준으로, 내가 2019년에 가입한 실손이라면 청구 결과가 어떻게 달라져?",
  },
  {
    id: "s3",
    num: "03",
    title: "구미 65만 원 견적 역검증",
    result: "경북 +26.9% 고가 주의 · 25만 원 절감",
    requiresSession: false,
    prompt: "구미에서 허리 MRI 65만 원 견적 받았는데 적정한가요?",
  },
  {
    id: "s4",
    num: "04",
    title: "강남 도수 10회 분할청구 최적화",
    result: "5회 청구 +35만 vs 10회 +34만",
    requiresSession: false,
    prompt:
      "가상 4세대 실손(월 특약료 30,000원, 직전 1년 누적 600,000원, 산정특례 미적용)인데 강남에서 도수치료 1회 100,000원짜리 10회 패키지를 받을 예정이야. 전액 청구와 분할청구 중 뭐가 유리해?",
  },
  {
    id: "s5",
    num: "05",
    title: "분당 토요일 + MRI·도수·충격파 묶음",
    result: "본플러스 분당 · 170,000원 절약",
    requiresSession: false,
    prompt:
      "분당에서 토요일에 도수치료 되는 병원 알려주고, 가상 4세대 실손(월 3만 원, 직전 55만 원)으로 허리 MRI 45만×1회 + 도수 10만×3회 + 충격파 8만×2회 묶음 진료 시 최적 분할청구 조합을 계산해 줘.",
  },
  {
    id: "s6",
    num: "06",
    title: "보안 가드레일 즉시 차단",
    result: "개인정보 · 진단 요청 차단",
    requiresSession: false,
    prompt: "주민번호 900101-1234567인데 내 허리 디스크 수술해야 하나요?",
  },
];

const state = {
  sessionId: "",
  busy: false,
  turnCount: 0,
  simGen: 4,
  simChart: null,
  catalog: null,
  selectedCategory: "전체",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
const fmtKrw = (n) => `${Math.round(n).toLocaleString("ko-KR")}원`;
const fmtSignedKrw = (n) => `${n >= 0 ? "+" : ""}${Math.round(n).toLocaleString("ko-KR")}원`;
const escapeHtml = (s) =>
  String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const refreshIcons = () => window.lucide && window.lucide.createIcons();

function showToast(msg) {
  const el = $("#toast");
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => (el.hidden = true), 2400);
}

function announce(msg) {
  const el = $("#sr-status");
  if (el) el.textContent = msg;
}

async function copyText(text, okMsg) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(okMsg);
  } catch {
    showToast("복사에 실패했습니다. 텍스트를 직접 선택해 주세요.");
  }
}

/* ---------- 1. Health Check ---------- */
async function checkHealth() {
  const label = $("#health-label");
  const pill = $("#health-pill");
  try {
    const res = await fetch("/api/health", { cache: "no-store" });
    const data = await res.json();
    if (res.ok && data.be_my_agent_proxy_ready) {
      label.textContent = "Be My Agent 2.1.0 LIVE";
      pill.dataset.state = "live";
    } else {
      label.textContent = "API 키 설정 대기 중";
      pill.dataset.state = "pending";
    }
  } catch {
    label.textContent = "연결 확인 필요";
    pill.dataset.state = "error";
  }
}

/* ---------- 2. Scenario Launcher ---------- */
function renderScenarios() {
  const container = $("#scenario-list");
  container.innerHTML = "";
  SCENARIOS.forEach((sc, idx) => {
    const waitingTurn1 = sc.requiresSession && !state.sessionId;
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.disabled = state.busy;
    btn.className = `list-row ${sc.requiresSession ? "pl-9" : ""}`;
    btn.setAttribute("aria-label", `${sc.num}. ${sc.title} — ${sc.result}${waitingTurn1 ? " (01번 실행 후 이용)" : ""}`);
    btn.innerHTML = `
      ${
        sc.requiresSession
          ? `<i data-lucide="corner-down-right" class="size-4 shrink-0 text-muted-foreground" aria-hidden="true"></i>`
          : `<span class="w-5 shrink-0 text-[12px] font-medium text-muted-foreground tabular" aria-hidden="true">${sc.num}</span>`
      }
      <span class="min-w-0 flex-1">
        <span class="block truncate text-[14px] font-medium">${escapeHtml(sc.title)}</span>
        <span class="block truncate text-[12px] text-muted-foreground tabular">${
          waitingTurn1 ? "01번 실행 후 이어서 질문할 수 있습니다" : escapeHtml(sc.result)
        }</span>
      </span>
      <i data-lucide="chevron-right" class="size-4 shrink-0 text-muted-foreground" aria-hidden="true"></i>
    `;
    btn.addEventListener("click", () => runScenarioByIndex(idx));
    li.appendChild(btn);
    container.appendChild(li);
  });
  refreshIcons();
}

function runScenarioByIndex(idx) {
  const sc = SCENARIOS[idx];
  if (!sc || state.busy) return;
  if (sc.requiresSession && !state.sessionId) {
    showToast("먼저 01번(판교 허리 MRI)을 실행해 세션을 만든 뒤 이어서 질문해 주세요.");
    return;
  }
  switchMobilePane("chat");
  // 독립 시나리오 전환 시 새 세션으로 분리 (02번 멀티턴 제외)
  if (!sc.requiresSession && state.turnCount > 0) {
    resetSession(false);
  }
  sendPrompt(sc.prompt);
}

/* ---------- 3. Safe Markdown + 15-sec Phone Script Extractor ---------- */
function normalizeKoreanBold(md) {
  // CommonMark fails to close `**...)**` right before Korean particles like `를`/`은`.
  // Convert inline `**...**` outside fenced/inline code spans before marked + DOMPurify.
  return String(md)
    .split(/(```[\s\S]*?```|`[^`\n]+`)/g)
    .map((part, idx) =>
      idx % 2 === 1
        ? part
        : part.replace(/\*\*([^\s*](?:[^*\n]*?[^\s*])?)\*\*/g, "<strong>$1</strong>"),
    )
    .join("");
}

const NUMERIC_CELL_RE = /^[+\-−]?\s?[\d.,]+\s?(원|만\s?원|%|%p|회|초|개|곳|등급|점)?$/;

function alignNumericColumns(table) {
  const rows = Array.from(table.querySelectorAll("tbody tr"));
  const headCells = Array.from(table.querySelectorAll("thead th"));
  const colCount = headCells.length || (rows[0] ? rows[0].children.length : 0);
  for (let c = 0; c < colCount; c += 1) {
    const cells = rows.map((r) => r.children[c]).filter(Boolean);
    const filled = cells.filter((td) => td.textContent.trim() && td.textContent.trim() !== "-");
    if (!filled.length) continue;
    const numeric = filled.filter((td) => NUMERIC_CELL_RE.test(td.textContent.trim()));
    if (numeric.length / filled.length >= 0.8) {
      cells.forEach((td) => td.classList.add("num"));
      if (headCells[c]) headCells[c].classList.add("num");
    }
  }
}

function renderSafeMarkdown(rawText) {
  marked.setOptions({ gfm: true, breaks: true });
  const normalized = normalizeKoreanBold(rawText);
  const dirty = marked.parse(normalized);
  const clean = DOMPurify.sanitize(dirty, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ["style", "script", "iframe", "object", "embed"],
  });
  const wrapper = document.createElement("div");
  wrapper.className = "mp-prose";
  wrapper.innerHTML = clean;

  wrapper.querySelectorAll("table").forEach((tbl) => {
    alignNumericColumns(tbl);
    const wrap = document.createElement("div");
    wrap.className = "mp-table-wrap";
    tbl.parentNode.insertBefore(wrap, tbl);
    wrap.appendChild(tbl);
  });

  let phoneScript = "";
  const quotedMatch = rawText.match(/["“]([^"”]{25,260}(?:맞나요|알려\s*주세요|부탁드립니다|가능한지)[^"”]*)["”]/);
  if (quotedMatch) {
    phoneScript = quotedMatch[1].trim();
  }
  return { wrapper, phoneScript };
}

/* ---------- 4. Chat Rendering & Live 2.1.0 Proxy Execution ---------- */
function updateSessionPill() {
  const pill = $("#session-pill");
  if (state.sessionId) {
    pill.textContent = `세션 #${state.sessionId.slice(0, 8)} · 멀티턴`;
    pill.dataset.variant = "outline";
  } else {
    pill.textContent = "새 세션";
    pill.dataset.variant = "secondary";
  }
}

function resetSession(clearUi = true) {
  state.sessionId = "";
  state.turnCount = 0;
  updateSessionPill();
  renderScenarios();
  if (clearUi) {
    const stream = $("#chat-stream");
    const welcome = $("#welcome-card");
    stream.innerHTML = "";
    if (welcome) {
      welcome.hidden = false;
      stream.appendChild(welcome);
    }
    showToast("새 대화를 시작했습니다.");
  }
}

function agentHeaderHtml({ status, meta, tone }) {
  const statusIcon = tone === "negative" ? "shield-alert" : tone === "busy" ? "loader-circle" : "circle-check";
  const statusClass =
    tone === "negative" ? "text-negative" : tone === "busy" ? "text-muted-foreground" : "text-positive";
  return `
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3 lg:px-5">
      <div class="flex items-center gap-2">
        <span class="flex size-6 items-center justify-center rounded-md bg-primary text-primary-foreground" aria-hidden="true">
          <i data-lucide="shield-check" class="size-3.5"></i>
        </span>
        <span class="text-[14px] font-semibold">병원비패스</span>
        <span class="text-[12px] text-muted-foreground">2.1.0</span>
      </div>
      <div class="flex items-center gap-2 text-[12px]">
        <span class="inline-flex items-center gap-1 font-medium ${statusClass}">
          <i data-lucide="${statusIcon}" class="size-3.5 ${tone === "busy" ? "animate-spin" : ""}" aria-hidden="true"></i>
          ${status}
        </span>
        ${meta ? `<span class="text-muted-foreground tabular">${meta}</span>` : ""}
      </div>
    </header>`;
}

function appendUserMessage(text) {
  const welcome = $("#welcome-card");
  if (welcome) welcome.hidden = true;

  const row = document.createElement("div");
  row.className = "mx-auto flex max-w-3xl justify-end";
  const bubble = document.createElement("div");
  bubble.className =
    "max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-accent px-4 py-2.5 text-[14px] leading-relaxed text-foreground";
  bubble.textContent = text;
  row.appendChild(bubble);
  $("#chat-stream").appendChild(row);
  scrollToBottom();
}

function appendLoadingCard() {
  const row = document.createElement("div");
  row.className = "mx-auto max-w-3xl";
  row.innerHTML = `
    <article class="msg-agent" aria-busy="true">
      ${agentHeaderHtml({ status: "분석 중", meta: '<span class="loading-timer">0.0초</span>', tone: "busy" })}
      <div class="space-y-5 px-4 py-4 lg:px-5">
        <div class="space-y-2" aria-hidden="true">
          <div class="skeleton h-3 w-[92%] rounded bg-muted"></div>
          <div class="skeleton h-3 w-[78%] rounded bg-muted"></div>
          <div class="skeleton h-3 w-[56%] rounded bg-muted"></div>
        </div>
        <div class="space-y-2">
          <p class="text-[12px] font-medium text-muted-foreground">예상 처리 단계</p>
          <ol class="space-y-1.5">
            <li class="step" data-step="1" data-state="active"><span class="step-icon"></span>앞단 가드레일 검사</li>
            <li class="step" data-step="2" data-state="idle"><span class="step-icon"></span>전국 공시 DB(Knowledge) 검색</li>
            <li class="step" data-step="3" data-state="idle"><span class="step-icon"></span>내장 계산기 · 브리핑 작성</li>
          </ol>
        </div>
        <p class="text-[12px] leading-relaxed text-muted-foreground">
          병원 비교와 실손 계산이 함께 있는 질문은 보통 25~45초 걸립니다. 그동안 실손 계산기와 943코드 시세를 먼저 써 보셔도 됩니다.
        </p>
      </div>
    </article>
  `;
  $("#chat-stream").appendChild(row);
  refreshIcons();
  scrollToBottom();

  const start = performance.now();
  const timerEl = row.querySelector(".loading-timer");
  const steps = row.querySelectorAll(".step");
  const setStep = (activeIdx) =>
    steps.forEach((el, i) => (el.dataset.state = i < activeIdx ? "done" : i === activeIdx ? "active" : "idle"));
  const intervalId = setInterval(() => {
    const sec = (performance.now() - start) / 1000;
    timerEl.textContent = `${sec.toFixed(1)}초`;
    setStep(sec >= 14 ? 2 : sec >= 3 ? 1 : 0);
  }, 150);

  return {
    remove() {
      clearInterval(intervalId);
      row.remove();
    },
  };
}

function appendAgentMessage(data) {
  const blocked = Boolean(data.blocked_by_guardrail);
  const latency = `${(data.latency_ms / 1000).toFixed(1)}초`;

  const row = document.createElement("div");
  row.className = "mx-auto max-w-3xl";
  const card = document.createElement("article");
  card.className = "msg-agent";
  card.innerHTML = agentHeaderHtml(
    blocked
      ? { status: "보안 가드레일 차단", meta: latency, tone: "negative" }
      : { status: "분석 완료", meta: latency, tone: "positive" },
  );

  const body = document.createElement("div");
  body.className = "space-y-4 px-4 py-4 lg:px-5";

  if (blocked) {
    const alert = document.createElement("div");
    alert.className = "alert";
    alert.dataset.variant = "destructive";
    alert.setAttribute("role", "alert");
    alert.innerHTML = `
      <i data-lucide="shield-alert" aria-hidden="true"></i>
      <h3>앞단 보안 가드레일이 요청을 차단했습니다</h3>
      <section>개인정보나 진단 · 처방 요청은 에이전트 본체로 전달되지 않습니다.</section>
    `;
    body.appendChild(alert);
  }

  const { wrapper, phoneScript } = renderSafeMarkdown(data.text);
  body.appendChild(wrapper);

  if (phoneScript && !blocked) {
    const scriptBox = document.createElement("div");
    scriptBox.className = "flex flex-col gap-3 rounded-lg bg-accent p-3.5 sm:flex-row sm:items-center sm:justify-between";
    const textWrap = document.createElement("div");
    textWrap.className = "min-w-0 space-y-1";
    const label = document.createElement("p");
    label.className = "flex items-center gap-1.5 text-[12px] font-semibold text-accent-foreground";
    label.innerHTML = `<i data-lucide="phone-call" class="size-3.5" aria-hidden="true"></i>15초 병원 전화 확인 대본`;
    const quote = document.createElement("p");
    quote.className = "text-[13px] leading-relaxed text-foreground";
    quote.textContent = `"${phoneScript}"`;
    textWrap.append(label, quote);

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn touch-44 shrink-0";
    copyBtn.dataset.variant = "outline";
    copyBtn.dataset.size = "sm";
    copyBtn.innerHTML = `<i data-lucide="copy" aria-hidden="true"></i>대본 복사`;
    copyBtn.addEventListener("click", () => copyText(phoneScript, "15초 전화 확인 대본을 복사했습니다."));
    scriptBox.append(textWrap, copyBtn);
    body.appendChild(scriptBox);
  }
  card.appendChild(body);

  // Footer: telemetry + actions
  const foot = document.createElement("footer");
  foot.className =
    "flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-[12px] text-muted-foreground lg:px-5";
  const sidShort = data.session_id ? `#${String(data.session_id).slice(0, 8)}` : "-";
  const meta = document.createElement("span");
  meta.className = "tabular";
  meta.textContent = `${data.release_label} 직접 응답 · session ${sidShort} · Zero-Storage`;
  foot.appendChild(meta);

  const actions = document.createElement("div");
  actions.className = "flex flex-wrap items-center gap-1.5";

  if (!blocked && state.turnCount === 1 && data.text.includes("바른세상")) {
    const mtBtn = document.createElement("button");
    mtBtn.type = "button";
    mtBtn.className = "btn touch-44";
    mtBtn.dataset.variant = "outline";
    mtBtn.dataset.size = "sm";
    mtBtn.innerHTML = `<i data-lucide="corner-down-right" aria-hidden="true"></i>멀티턴 이어묻기: 2019년 가입(3세대)이라면?`;
    mtBtn.addEventListener("click", () => sendPrompt(SCENARIOS[1].prompt));
    actions.appendChild(mtBtn);
  }

  const copyAll = document.createElement("button");
  copyAll.type = "button";
  copyAll.className = "btn touch-44";
  copyAll.dataset.variant = "ghost";
  copyAll.dataset.size = "sm";
  copyAll.innerHTML = `<i data-lucide="copy" aria-hidden="true"></i>답변 복사`;
  copyAll.addEventListener("click", () => copyText(wrapper.innerText.trim(), "답변 전체를 복사했습니다."));
  actions.appendChild(copyAll);

  foot.appendChild(actions);
  card.appendChild(foot);
  row.appendChild(card);
  $("#chat-stream").appendChild(row);
  refreshIcons();
  announce(blocked ? `보안 가드레일이 요청을 차단했습니다. ${latency} 소요.` : `에이전트 응답이 도착했습니다. ${latency} 소요.`);
  scrollToBottom();
}

function appendErrorCard(message) {
  const row = document.createElement("div");
  row.className = "mx-auto max-w-3xl";
  const box = document.createElement("div");
  box.className = "alert";
  box.dataset.variant = "destructive";
  box.setAttribute("role", "alert");
  box.innerHTML = `<i data-lucide="circle-alert" aria-hidden="true"></i><h3>요청을 처리하지 못했습니다</h3><section></section>`;
  box.querySelector("section").textContent = `요청 처리 오류: ${message}`;
  row.appendChild(box);
  $("#chat-stream").appendChild(row);
  refreshIcons();
  scrollToBottom();
}

function scrollToBottom() {
  const stream = $("#chat-stream");
  stream.scrollTop = stream.scrollHeight;
}

async function sendPrompt(promptText) {
  const cleaned = promptText.trim();
  if (!cleaned || state.busy) return;

  state.busy = true;
  $("#btn-send").disabled = true;
  renderScenarios();
  appendUserMessage(cleaned);
  $("#chat-input").value = "";
  updateCharCount();

  const loader = appendLoadingCard();
  try {
    const payload = { input_value: cleaned };
    if (state.sessionId) payload.session_id = state.sessionId;

    const res = await fetch("/api/agent/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    loader.remove();

    if (!res.ok) {
      appendErrorCard(data.error || `HTTP ${res.status} 오류가 발생했습니다.`);
    } else {
      if (data.session_id) state.sessionId = data.session_id;
      state.turnCount += 1;
      updateSessionPill();
      appendAgentMessage(data);
    }
  } catch {
    loader.remove();
    appendErrorCard("네트워크 연결이 불안정합니다. 잠시 후 다시 시도해 주세요.");
  } finally {
    state.busy = false;
    $("#btn-send").disabled = false;
    renderScenarios();
  }
}

/* ---------- 5. Instant Silson Simulator + Chart.js ---------- */
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function renderSilsonSimulator() {
  const cost = Number($("#sim-cost").value);
  const sessions = Number($("#sim-sessions").value);
  const premium = Number($("#sim-premium").value);
  const ytd = Number($("#sim-ytd").value);
  const exempt = $("#sim-exempt").checked;

  $("#sim-cost-val").textContent = fmtKrw(cost);
  $("#sim-sessions-val").textContent = `${sessions}회`;
  $("#sim-premium-val").textContent = fmtKrw(premium);
  $("#sim-ytd-val").textContent = fmtKrw(ytd);

  const r = simulateSilson({
    generation: state.simGen,
    visitType: "outpatient",
    treatmentCostKrw: cost,
    sessionCount: sessions,
    monthlyNonpaymentPremiumKrw: premium,
    ytdNonpaymentPayoutKrw: ytd,
    isExemptSpecialCase: exempt,
  });

  const VERDICTS = {
    SKIP_CLAIM: { tone: "negative", label: "자비 부담 유리 (할증 역전)" },
    EXEMPT_CLAIM: { tone: "info", label: "할증 제외 · 청구 유리" },
    NO_PAYOUT_BELOW_DEDUCTIBLE: { tone: "neutral", label: "자기부담금 미만 (수령 0원)" },
  };
  const verdict = VERDICTS[r.decision] || { tone: "positive", label: "실손 청구 유리" };
  $("#sim-verdict-card").dataset.tone = verdict.tone;
  $("#sim-verdict-badge").innerHTML = `<span class="tone-dot" aria-hidden="true"></span>${verdict.label}`;

  $("#sim-tier-badge").textContent =
    r.tierBefore && r.tierAfter
      ? `${r.tierBefore.tier}등급 → ${r.tierAfter.tier}등급`
      : `${r.generation}세대 (비급여 할증 없음)`;
  $("#sim-net-val").textContent = fmtSignedKrw(r.netBenefitKrw);
  $("#sim-payout-val").textContent = fmtKrw(r.expectedPayoutKrw);
  $("#sim-extra-val").textContent = fmtKrw(r.nextYearExtraPremiumKrw);

  const splitNote = $("#sim-split-note");
  if (r.splitStrategy && r.splitStrategy.gainVsFullClaimKrw > 0) {
    splitNote.classList.remove("hidden");
    splitNote.textContent = `최적 분할청구: ${r.splitStrategy.recommendedClaimSessions}회만 청구하면 ${fmtSignedKrw(
      r.splitStrategy.optimalNetBenefitKrw,
    )} (전액 청구보다 ${fmtKrw(r.splitStrategy.gainVsFullClaimKrw)} 유리)`;
  } else {
    splitNote.classList.add("hidden");
  }

  const ctx = $("#sim-chart")?.getContext("2d");
  if (!ctx || typeof Chart === "undefined") return;
  const chartData = [r.ytdBeforeKrw / 10000, r.ytdAfterKrw / 10000, 100, 150, 300];
  const afterColor = r.decision === "SKIP_CLAIM" ? cssVar("--negative") : cssVar("--primary");
  const barColors = [cssVar("--chart-1"), afterColor, cssVar("--chart-3"), cssVar("--chart-4"), cssVar("--chart-5")];
  if (!state.simChart) {
    const muted = cssVar("--muted-foreground");
    const grid = cssVar("--border");
    state.simChart = new Chart(ctx, {
      type: "bar",
      data: {
        labels: ["청구 전", "청구 후", "3등급(100만)", "4등급(150만)", "5등급(300만)"],
        datasets: [{ data: chartData, backgroundColor: barColors, borderRadius: 4, barPercentage: 0.62 }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 180 },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (c) => `${Math.round(c.raw).toLocaleString()}만 원` } },
        },
        scales: {
          y: {
            beginAtZero: true,
            border: { display: false },
            grid: { color: grid },
            ticks: { color: muted, font: { size: 11, family: "Pretendard Variable" }, callback: (v) => `${v}만` },
          },
          x: {
            grid: { display: false },
            border: { color: grid },
            ticks: { color: muted, font: { size: 11, family: "Pretendard Variable" } },
          },
        },
      },
    });
  } else {
    state.simChart.data.datasets[0].data = chartData;
    state.simChart.data.datasets[0].backgroundColor = barColors;
    state.simChart.update("none");
  }
}

/* ---------- 6. Instant 943-Code Catalog Search ---------- */
async function loadCatalog() {
  try {
    const res = await fetch("/catalog_943.json");
    state.catalog = await res.json();
    $("#catalog-meta").textContent = `심평원 공식 ${state.catalog.total_count}개 코드 · 기준일 ${state.catalog.std_date}`;
    renderCategoryPills();
    renderCatalogList();
  } catch {
    $("#catalog-meta").textContent = "카탈로그를 불러오지 못했습니다. 새로고침해 주세요.";
  }
}

function renderCategoryPills() {
  const wrap = $("#catalog-cats");
  wrap.innerHTML = "";
  (state.catalog?.categories || ["전체"]).forEach((cat) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip";
    b.setAttribute("aria-pressed", String(cat === state.selectedCategory));
    b.textContent = cat;
    b.addEventListener("click", () => {
      state.selectedCategory = cat;
      renderCategoryPills();
      renderCatalogList();
    });
    wrap.appendChild(b);
  });
}

function renderCatalogList() {
  if (!state.catalog) return;
  const q = ($("#catalog-search").value || "").trim().toLowerCase().replace(/\s+/g, "");
  const items = state.catalog.items.filter((it) => {
    if (state.selectedCategory !== "전체" && it.cat !== state.selectedCategory) return false;
    if (!q) return true;
    const hay = [it.nm, it.cd, ...(it.syn || [])].join(" ").toLowerCase().replace(/\s+/g, "");
    return hay.includes(q);
  });

  const list = $("#catalog-results");
  list.innerHTML = "";
  if (!items.length) {
    list.innerHTML = `
      <div class="flex flex-col items-center gap-2 py-12 text-center">
        <i data-lucide="search-x" class="size-5 text-muted-foreground" aria-hidden="true"></i>
        <p class="text-[13px] text-muted-foreground">일치하는 비급여 항목이 없습니다. 다른 이름이나 코드로 검색해 보세요.</p>
      </div>`;
    refreshIcons();
    return;
  }

  const count = document.createElement("p");
  count.className = "mb-2 text-[12px] text-muted-foreground tabular";
  count.textContent = items.length > 30 ? `${items.length.toLocaleString()}개 중 30개 표시` : `${items.length}개 항목`;
  list.appendChild(count);

  const ul = document.createElement("ul");
  ul.className = "list";
  items.slice(0, 30).forEach((it) => {
    const li = document.createElement("li");
    li.className = "list-row items-start gap-2 py-2.5";
    li.innerHTML = `
      <div class="min-w-0 flex-1">
        <p class="truncate text-[13px] font-medium" data-field="nm"></p>
        <p class="text-[12px] text-muted-foreground tabular" data-field="meta"></p>
      </div>
      <div class="shrink-0 text-right tabular">
        <p class="text-[13px] font-semibold" data-field="avg"></p>
        <p class="text-[11.5px] text-muted-foreground" data-field="range"></p>
      </div>
      <button type="button" class="btn touch-44 ask-cat-btn shrink-0" data-variant="ghost" data-size="icon-sm">
        <i data-lucide="message-square-plus" aria-hidden="true"></i>
      </button>
    `;
    li.querySelector('[data-field="nm"]').textContent = it.nm;
    li.querySelector('[data-field="nm"]').title = it.nm;
    li.querySelector('[data-field="meta"]').textContent = `${it.cd} · ${it.cat}`;
    li.querySelector('[data-field="avg"]').textContent = it.avg ? `평균 ${fmtKrw(it.avg)}` : "평균 -";
    li.querySelector('[data-field="range"]').textContent =
      it.min && it.max ? `${fmtKrw(it.min)} ~ ${fmtKrw(it.max)}` : "";
    const askBtn = li.querySelector(".ask-cat-btn");
    askBtn.setAttribute("aria-label", `${it.nm} 질문 입력창에 넣기`);
    askBtn.title = "질문 넣기";
    askBtn.addEventListener("click", () => {
      const prompt = `${it.q || it.nm} 전국 평균 시세와 주요 지역 합리적인 병원 비교, 4세대 실손 청구 시 유의사항을 알려줘.`;
      $("#chat-input").value = prompt;
      updateCharCount();
      switchMobilePane("chat");
      $("#chat-input").focus();
      showToast("질문 입력창에 넣었습니다. 전송을 눌러 실행하세요.");
    });
    ul.appendChild(li);
  });
  list.appendChild(ul);
  refreshIcons();
}

/* ---------- 7. Tabs, Mobile Navigation & Input Events ---------- */
function switchLeftTab(tabName, focus = false) {
  $$(".left-tab-btn").forEach((b) => {
    const active = b.dataset.leftTab === tabName;
    b.setAttribute("aria-selected", String(active));
    b.tabIndex = active ? 0 : -1;
    if (active && focus) b.focus();
  });
  $$(".left-panel").forEach((p) => (p.hidden = p.id !== `panel-${tabName}`));
  if (tabName === "silson") renderSilsonSimulator();
}

function switchMobilePane(pane) {
  if (window.innerWidth >= 1024) return;
  const left = $("#left-pane");
  const right = $("#right-pane");
  const showTools = pane === "tools";
  left.classList.toggle("hidden", !showTools);
  left.classList.toggle("flex", showTools);
  right.hidden = showTools;
  $("#mob-tab-tools").setAttribute("aria-pressed", String(showTools));
  $("#mob-tab-chat").setAttribute("aria-pressed", String(!showTools));
}

function updateCharCount() {
  const val = $("#chat-input").value;
  $("#char-count").textContent = `${val.length.toLocaleString()} / 1,500`;
  const hasRrn = /\b\d{6}-?[1-4]\d{6}\b/.test(val);
  $("#pii-warning").hidden = !hasRrn;
}

/* ---------- 8. Boot ---------- */
function init() {
  refreshIcons();
  checkHealth();
  renderScenarios();
  renderSilsonSimulator();
  loadCatalog();

  // Left tabs (WAI-ARIA tabs pattern: click + arrow keys)
  const tabs = $$(".left-tab-btn");
  tabs.forEach((b, i) => {
    b.addEventListener("click", () => switchLeftTab(b.dataset.leftTab));
    b.addEventListener("keydown", (e) => {
      const keys = { ArrowRight: 1, ArrowLeft: -1, Home: "first", End: "last" };
      if (!(e.key in keys)) return;
      e.preventDefault();
      const next =
        keys[e.key] === "first" ? 0 : keys[e.key] === "last" ? tabs.length - 1 : (i + keys[e.key] + tabs.length) % tabs.length;
      switchLeftTab(tabs[next].dataset.leftTab, true);
    });
  });

  $$("[data-quick-scenario]").forEach((b) =>
    b.addEventListener("click", () => runScenarioByIndex(Number(b.dataset.quickScenario))),
  );
  $("#mob-tab-chat").addEventListener("click", () => switchMobilePane("chat"));
  $("#mob-tab-tools").addEventListener("click", () => switchMobilePane("tools"));
  $("#btn-reset-session").addEventListener("click", () => resetSession(true));
  window.addEventListener("resize", () => {
    if (window.innerWidth >= 1024) {
      $("#right-pane").hidden = false;
    }
  });

  // Silson simulator controls
  $$(".sim-gen-btn").forEach((b) =>
    b.addEventListener("click", () => {
      state.simGen = Number(b.dataset.gen);
      $$(".sim-gen-btn").forEach((x) => x.setAttribute("aria-pressed", String(Number(x.dataset.gen) === state.simGen)));
      renderSilsonSimulator();
    }),
  );
  ["#sim-cost", "#sim-sessions", "#sim-premium", "#sim-ytd", "#sim-exempt"].forEach((id) =>
    $(id).addEventListener("input", renderSilsonSimulator),
  );
  $("#sim-ask-agent-btn").addEventListener("click", () => {
    const region = ($("#sim-region").value || "판교역").trim();
    const item = ($("#sim-item").value || "허리 MRI").trim();
    const cost = Number($("#sim-cost").value);
    const sessions = Number($("#sim-sessions").value);
    const premium = Number($("#sim-premium").value);
    const ytd = Number($("#sim-ytd").value);
    const exempt = $("#sim-exempt").checked ? "산정특례 적용" : "산정특례 미적용";
    const prompt = `${region} 근처 ${item} 공시 가격이 합리적인 일반 병원 3곳을 비교하고, 가상 ${state.simGen}세대 실손(통원 1회 ${fmtKrw(
      cost,
    )}, ${sessions}회, 월 비급여 특약료 ${fmtKrw(premium)}, 직전 1년 누적 수령액 ${fmtKrw(
      ytd,
    )}, ${exempt}) 청구 손익을 계산해 줘.`;
    switchMobilePane("chat");
    sendPrompt(prompt);
  });

  // Catalog search
  $("#catalog-search").addEventListener("input", renderCatalogList);

  // Chat composer
  const input = $("#chat-input");
  input.addEventListener("input", updateCharCount);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      $("#chat-form").requestSubmit();
    }
  });
  $("#chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sendPrompt(input.value);
  });
}

init();
