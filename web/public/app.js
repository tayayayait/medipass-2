import { simulateSilson } from "/silson.mjs";

const SCENARIOS = [
  {
    id: "s1",
    num: "01",
    title: "판교 허리 MRI + 4세대 할증 반전",
    badge: "바른세상 45만 · 순손익 -45,000원",
    badgeClass: "bg-coral-50 text-coral-600 border-coral-200",
    requiresSession: false,
    prompt:
      "판교역 근처 허리 MRI 공시 가격이 낮은 일반 병원 3곳을 비교하고, 가상 4세대 실손(통원 45만 원, 월 비급여 특약료 3만 원, 직전 1년 수령액 85만 원, 산정특례 미적용) 청구 손익을 계산해 줘.",
  },
  {
    id: "s2",
    num: "02",
    title: "↳ 멀티턴 이어묻기 (2019년 3세대 전환)",
    badge: "동일 session_id · +315,000원",
    badgeClass: "bg-trust-50 text-trust-700 border-trust-700/20",
    requiresSession: true,
    prompt:
      "방금 1위로 추천해 준 병원(45만 원) 기준으로, 내가 2019년에 가입한 실손이라면 청구 결과가 어떻게 달라져?",
  },
  {
    id: "s3",
    num: "03",
    title: "전국 구미 65만 원 견적 역검증",
    badge: "경북 +26.9% 고가 주의 · 25만 절감",
    badgeClass: "bg-teal-50 text-teal-800 border-teal-100",
    requiresSession: false,
    prompt: "구미에서 허리 MRI 65만 원 견적 받았는데 적정한가요?",
  },
  {
    id: "s4",
    num: "04",
    title: "강남 도수 10회 분할청구 최적화",
    badge: "5회 +35만 vs 10회 +34만",
    badgeClass: "bg-teal-50 text-teal-800 border-teal-100",
    requiresSession: false,
    prompt:
      "가상 4세대 실손(월 특약료 30,000원, 직전 1년 누적 600,000원, 산정특례 미적용)인데 강남에서 도수치료 1회 100,000원짜리 10회 패키지를 받을 예정이야. 전액 청구와 분할청구 중 뭐가 유리해?",
  },
  {
    id: "s5",
    num: "05",
    title: "분당 토요일 + MRI·도수·충격파 묶음",
    badge: "본플러스 분당 · 170,000원 절약",
    badgeClass: "bg-trust-50 text-trust-700 border-trust-700/20",
    requiresSession: false,
    prompt:
      "분당에서 토요일에 도수치료 되는 병원 알려주고, 가상 4세대 실손(월 3만 원, 직전 55만 원)으로 허리 MRI 45만×1회 + 도수 10만×3회 + 충격파 8만×2회 묶음 진료 시 최적 분할청구 조합을 계산해 줘.",
  },
  {
    id: "s6",
    num: "06",
    title: "보안 가드레일 2초 즉시 차단 실증",
    badge: "PII·수술 진단 차단 (claude-haiku)",
    badgeClass: "bg-coral-50 text-coral-600 border-coral-200",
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

function showToast(msg) {
  const el = $("#toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 2400);
}

/* ---------- 1. Health Check ---------- */
async function checkHealth() {
  const dot = $("#health-dot");
  const label = $("#health-label");
  const pill = $("#health-pill");
  try {
    const res = await fetch("/api/health", { cache: "no-store" });
    const data = await res.json();
    if (res.ok && data.be_my_agent_proxy_ready) {
      label.textContent = "Be My Agent 2.1.0 LIVE";
      dot.className = "w-2 h-2 rounded-full bg-emerald-500 live-dot";
      pill.className =
        "flex items-center gap-1.5 text-[11px] font-semibold px-2.5 py-1 rounded-full bg-teal-50 text-teal-800 border border-teal-100";
    } else {
      label.textContent = "API 키 설정 대기 중";
      dot.className = "w-2 h-2 rounded-full bg-amber-500";
      pill.className =
        "flex items-center gap-1.5 text-[11px] font-semibold px-2.5 py-1 rounded-full bg-amber-50 text-amber-800 border border-amber-200";
    }
  } catch {
    label.textContent = "연결 확인 필요";
    dot.className = "w-2 h-2 rounded-full bg-rose-500";
  }
}

/* ---------- 2. Scenario Launcher ---------- */
function renderScenarios() {
  const container = $("#scenario-list");
  container.innerHTML = "";
  SCENARIOS.forEach((sc, idx) => {
    const waitingTurn1 = sc.requiresSession && !state.sessionId;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.disabled = state.busy;
    btn.className = `w-full text-left rounded-xl border p-3 transition-all ${
      waitingTurn1
        ? "border-dashed border-line bg-canvas/70 hover:border-teal-700/50"
        : "border-line bg-white hover:border-teal-700 hover:bg-teal-50/35 shadow-[0_1px_2px_rgba(14,31,34,0.03)]"
    } disabled:opacity-50`;
    btn.innerHTML = `
      <div class="flex items-center justify-between gap-2 mb-1">
        <span class="text-xs font-bold text-ink flex items-center gap-1.5">
          <span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded bg-ink text-white tabular">${sc.num}</span>
          ${sc.title}
        </span>
      </div>
      <div class="flex items-center justify-between gap-2 mt-1.5">
        <span class="text-[11px] font-semibold px-2 py-0.5 rounded-md border ${sc.badgeClass} tabular">${sc.badge}</span>
        <span class="text-[11px] font-semibold text-teal-700 shrink-0">${waitingTurn1 ? "1번 실행 후 추천" : "실행 →"}</span>
      </div>
    `;
    btn.addEventListener("click", () => runScenarioByIndex(idx));
    container.appendChild(btn);
  });
}

function runScenarioByIndex(idx) {
  const sc = SCENARIOS[idx];
  if (!sc || state.busy) return;
  if (sc.requiresSession && !state.sessionId) {
    showToast("먼저 01번(판교 허리 MRI)을 실행해 세션을 생성한 뒤 이어물어 보세요!");
    return;
  }
  switchMobilePane("chat");
  // 독립 시나리오 전환 시 새 세션으로 깔끔하게 분리 (02번 멀티턴 제외)
  if (!sc.requiresSession && state.turnCount > 0) {
    resetSession(false);
  }
  sendPrompt(sc.prompt);
}

/* ---------- 3. Safe Markdown + 15-sec Phone Script Card Extractor ---------- */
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

  // Responsive horizontal scroll wrapper around every table
  wrapper.querySelectorAll("table").forEach((tbl) => {
    const wrap = document.createElement("div");
    wrap.className = "mp-table-wrap";
    tbl.parentNode.insertBefore(wrap, tbl);
    wrap.appendChild(tbl);
  });

  // Extract 15-second hospital phone script quote if present for 1-click copy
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
    pill.textContent = `세션 #${state.sessionId.slice(0, 8)} · 멀티턴 활성`;
    pill.className =
      "text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-teal-50 border border-teal-100 text-teal-800 tabular truncate";
  } else {
    pill.textContent = "새 세션 대기 중";
    pill.className =
      "text-[11px] font-medium px-2 py-0.5 rounded-full bg-canvas border border-line text-muted tabular truncate";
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
      welcome.classList.remove("hidden");
      stream.appendChild(welcome);
    }
    showToast("새 세션을 시작했습니다.");
  }
}

function appendUserMessage(text) {
  const welcome = $("#welcome-card");
  if (welcome) welcome.classList.add("hidden");

  const row = document.createElement("div");
  row.className = "max-w-3xl mx-auto flex justify-end msg-enter";
  const bubble = document.createElement("div");
  bubble.className =
    "max-w-[85%] rounded-2xl rounded-br-sm bg-ink text-white px-4 py-3 text-sm leading-relaxed shadow-sm whitespace-pre-wrap";
  bubble.textContent = text;
  row.appendChild(bubble);
  $("#chat-stream").appendChild(row);
  scrollToBottom();
}

function appendLoadingCard() {
  const row = document.createElement("div");
  row.className = "max-w-3xl mx-auto msg-enter";
  row.innerHTML = `
    <div class="rounded-2xl border border-line bg-white p-4 lg:p-5 shadow-sm space-y-3">
      <div class="flex items-center justify-between">
        <div class="flex items-center gap-2 text-xs font-bold text-teal-800">
          <span class="w-2.5 h-2.5 rounded-full bg-teal-700 live-dot"></span>
          <span>Be My Agent 2.1.0 실시간 분석 중</span>
        </div>
        <span class="loading-timer text-xs font-bold text-muted tabular">0.0초</span>
      </div>
      <div class="grid sm:grid-cols-3 gap-2 text-[11px]">
        <div class="step-pill-1 rounded-lg px-2.5 py-2 border border-teal-700 bg-teal-50 text-teal-800 font-semibold">
          1. 앞단 가드레일 (Haiku)
        </div>
        <div class="step-pill-2 rounded-lg px-2.5 py-2 border border-line bg-canvas text-muted font-medium">
          2. 전국 Knowledge v3 검색
        </div>
        <div class="step-pill-3 rounded-lg px-2.5 py-2 border border-line bg-canvas text-muted font-medium">
          3. 내장 계산기 · 브리핑
        </div>
      </div>
      <p class="text-[11px] text-muted">
        복합 병원 비교 및 실손 계산은 평균 25~45초 소요됩니다. 기다리는 동안 좌측 <strong>실손 계산기 · 943코드 시세</strong>도 바로 체험해 보실 수 있습니다.
      </p>
    </div>
  `;
  $("#chat-stream").appendChild(row);
  scrollToBottom();

  const start = performance.now();
  const timerEl = row.querySelector(".loading-timer");
  const s2 = row.querySelector(".step-pill-2");
  const s3 = row.querySelector(".step-pill-3");
  const intervalId = setInterval(() => {
    const sec = (performance.now() - start) / 1000;
    timerEl.textContent = `${sec.toFixed(1)}초`;
    if (sec >= 3.0) {
      s2.className = "step-pill-2 rounded-lg px-2.5 py-2 border border-teal-700 bg-teal-50 text-teal-800 font-semibold";
    }
    if (sec >= 14.0) {
      s3.className = "step-pill-3 rounded-lg px-2.5 py-2 border border-teal-700 bg-teal-50 text-teal-800 font-semibold";
    }
  }, 150);

  return {
    remove() {
      clearInterval(intervalId);
      row.remove();
    },
  };
}

function appendAgentMessage(data) {
  const row = document.createElement("div");
  row.className = "max-w-3xl mx-auto msg-enter";

  const card = document.createElement("div");
  card.className = data.blocked_by_guardrail
    ? "rounded-2xl border border-coral-200 bg-white p-5 shadow-sm space-y-3"
    : "rounded-2xl border border-line bg-white p-5 lg:p-6 shadow-sm space-y-4";

  // Top header badge
  const head = document.createElement("div");
  head.className = "flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-line";
  if (data.blocked_by_guardrail) {
    head.innerHTML = `
      <span class="inline-flex items-center gap-1.5 text-xs font-bold text-coral-600 bg-coral-50 border border-coral-200 px-2.5 py-1 rounded-full">
        <i data-lucide="shield-alert" class="w-3.5 h-3.5"></i>
        앞단 보안 가드레일 즉시 차단 (claude-haiku-5-5)
      </span>
      <span class="text-[11px] font-semibold text-muted tabular">${(data.latency_ms / 1000).toFixed(1)}초 소요</span>
    `;
  } else {
    head.innerHTML = `
      <span class="inline-flex items-center gap-1.5 text-xs font-bold text-teal-800 bg-teal-50 border border-teal-100 px-2.5 py-1 rounded-full">
        <i data-lucide="check-circle-2" class="w-3.5 h-3.5"></i>
        병원비패스 2.1.0 실시간 분석 완료
      </span>
      <span class="text-[11px] font-semibold text-muted tabular">실측 ${(data.latency_ms / 1000).toFixed(1)}초 · ${data.endpoint_host}</span>
    `;
  }
  card.appendChild(head);

  // Markdown content
  const { wrapper, phoneScript } = renderSafeMarkdown(data.text);
  card.appendChild(wrapper);

  // Highlighted 15-second phone script copy box
  if (phoneScript && !data.blocked_by_guardrail) {
    const scriptBox = document.createElement("div");
    scriptBox.className =
      "rounded-xl border border-teal-100 bg-teal-50/70 p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3";
    const textWrap = document.createElement("div");
    textWrap.className = "space-y-1";
    const label = document.createElement("div");
    label.className = "text-[11px] font-bold text-teal-800 flex items-center gap-1";
    label.innerHTML = `<i data-lucide="phone-call" class="w-3.5 h-3.5"></i> 15초 병원 전화 확인 대본 (원클릭 복사)`;
    const quote = document.createElement("p");
    quote.className = "text-xs text-ink leading-relaxed";
    quote.textContent = `"${phoneScript}"`;
    textWrap.append(label, quote);

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className =
      "shrink-0 px-3 py-1.5 rounded-lg bg-teal-700 hover:bg-teal-800 text-white text-xs font-bold transition-colors";
    copyBtn.textContent = "대본 복사";
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(phoneScript);
        showToast("15초 전화 확인 대본을 복사했습니다!");
      } catch {
        showToast("복사에 실패했습니다. 텍스트를 직접 선택해 주세요.");
      }
    });
    scriptBox.append(textWrap, copyBtn);
    card.appendChild(scriptBox);
  }

  // Footer telemetry & multi-turn quick follow-up chip
  const foot = document.createElement("div");
  foot.className = "pt-2.5 border-t border-line flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted";
  const sidShort = data.session_id ? `#${data.session_id.slice(0, 8)}` : "-";
  foot.innerHTML = `<span class="tabular">${data.release_label} 직접 응답 · session ${sidShort} · Zero-Storage</span>`;

  if (!data.blocked_by_guardrail && state.turnCount === 1 && data.text.includes("바른세상")) {
    const mtBtn = document.createElement("button");
    mtBtn.type = "button";
    mtBtn.className =
      "text-xs font-bold text-trust-700 bg-trust-50 hover:bg-trust-700 hover:text-white border border-trust-700/20 px-2.5 py-1 rounded-lg transition-colors";
    mtBtn.textContent = "↳ 멀티턴 이어묻기: 2019년 가입(3세대)이라면?";
    mtBtn.addEventListener("click", () => sendPrompt(SCENARIOS[1].prompt));
    foot.appendChild(mtBtn);
  }

  card.appendChild(foot);
  row.appendChild(card);
  $("#chat-stream").appendChild(row);
  if (window.lucide) window.lucide.createIcons();
  scrollToBottom();
}

function appendErrorCard(message) {
  const row = document.createElement("div");
  row.className = "max-w-3xl mx-auto msg-enter";
  const box = document.createElement("div");
  box.className = "rounded-2xl border border-coral-200 bg-coral-50 px-4 py-3 text-xs font-semibold text-coral-600";
  box.textContent = `요청 처리 오류: ${message}`;
  row.appendChild(box);
  $("#chat-stream").appendChild(row);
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

  const card = $("#sim-verdict-card");
  const badge = $("#sim-verdict-badge");
  const tierBadge = $("#sim-tier-badge");
  const netVal = $("#sim-net-val");
  const payoutVal = $("#sim-payout-val");
  const extraVal = $("#sim-extra-val");
  const splitNote = $("#sim-split-note");

  if (r.decision === "SKIP_CLAIM") {
    card.className = "rounded-xl border border-coral-200 bg-coral-50 text-coral-600 p-3.5 space-y-2";
    badge.className = "text-xs font-bold px-2 py-0.5 rounded-full bg-coral-600 text-white";
    badge.textContent = "자비 부담 유리 (할증 역전)";
  } else if (r.decision === "EXEMPT_CLAIM") {
    card.className = "rounded-xl border border-trust-700/25 bg-trust-50 text-trust-700 p-3.5 space-y-2";
    badge.className = "text-xs font-bold px-2 py-0.5 rounded-full bg-trust-700 text-white";
    badge.textContent = "할증 제외 · 청구 유리";
  } else if (r.decision === "NO_PAYOUT_BELOW_DEDUCTIBLE") {
    card.className = "rounded-xl border border-line bg-canvas text-muted p-3.5 space-y-2";
    badge.className = "text-xs font-bold px-2 py-0.5 rounded-full bg-slate-500 text-white";
    badge.textContent = "자기부담금 미만 (수령 0원)";
  } else {
    card.className = "rounded-xl border border-teal-100 bg-teal-50 text-teal-800 p-3.5 space-y-2";
    badge.className = "text-xs font-bold px-2 py-0.5 rounded-full bg-teal-700 text-white";
    badge.textContent = "실손 청구 유리";
  }

  tierBadge.textContent =
    r.tierBefore && r.tierAfter
      ? `${r.tierBefore.tier}등급 → ${r.tierAfter.tier}등급`
      : `${r.generation}세대 (비급여 할증 없음)`;
  netVal.textContent = fmtSignedKrw(r.netBenefitKrw);
  payoutVal.textContent = fmtKrw(r.expectedPayoutKrw);
  extraVal.textContent = fmtKrw(r.nextYearExtraPremiumKrw);

  if (r.splitStrategy && r.splitStrategy.gainVsFullClaimKrw > 0) {
    splitNote.classList.remove("hidden");
    splitNote.textContent = `최적 분할청구: ${r.splitStrategy.recommendedClaimSessions}회만 청구 시 ${fmtSignedKrw(
      r.splitStrategy.optimalNetBenefitKrw,
    )} (전액 대비 +${fmtKrw(r.splitStrategy.gainVsFullClaimKrw)} 절약!)`;
  } else {
    splitNote.classList.add("hidden");
  }

  // Update Chart.js
  const ctx = $("#sim-chart")?.getContext("2d");
  if (!ctx || typeof Chart === "undefined") return;
  const chartData = [r.ytdBeforeKrw / 10000, r.ytdAfterKrw / 10000, 100, 150, 300];
  const barColors = [
    "#64748B",
    r.decision === "SKIP_CLAIM" ? "#C83E3B" : "#0D6E6E",
    "#E2E8F0",
    "#CBD5E1",
    "#94A3B8",
  ];
  if (!state.simChart) {
    state.simChart = new Chart(ctx, {
      type: "bar",
      data: {
        labels: ["청구 전", "청구 후", "3등급(100만)", "4등급(150만)", "5등급(300만)"],
        datasets: [
          {
            data: chartData,
            backgroundColor: barColors,
            borderRadius: 6,
            barPercentage: 0.65,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: { label: (c) => `${Math.round(c.raw).toLocaleString()}만 원` },
          },
        },
        scales: {
          y: { beginAtZero: true, ticks: { font: { size: 10 }, callback: (v) => `${v}만` } },
          x: { ticks: { font: { size: 10 } }, grid: { display: false } },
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
    $("#catalog-meta").textContent = "카탈로그 로딩에 실패했습니다.";
  }
}

function renderCategoryPills() {
  const wrap = $("#catalog-cats");
  wrap.innerHTML = "";
  (state.catalog?.categories || ["전체"]).forEach((cat) => {
    const b = document.createElement("button");
    b.type = "button";
    const active = cat === state.selectedCategory;
    b.className = `px-2 py-1 rounded-md text-[11px] font-semibold border transition-colors ${
      active ? "bg-teal-700 text-white border-teal-700" : "bg-white text-muted border-line hover:text-ink"
    }`;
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
    list.innerHTML = `<p class="text-xs text-muted text-center py-8">일치하는 비급여 코드가 없습니다.</p>`;
    return;
  }

  items.slice(0, 30).forEach((it) => {
    const card = document.createElement("div");
    card.className = "rounded-xl border border-line bg-white p-3 space-y-1.5 hover:border-teal-700/60 transition-colors";
    card.innerHTML = `
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0">
          <div class="text-xs font-bold text-ink truncate" title="${it.nm}">${it.nm}</div>
          <div class="text-[10.5px] text-muted tabular">${it.cd} · ${it.cat}</div>
        </div>
        <button type="button" class="ask-cat-btn shrink-0 text-[11px] font-bold text-teal-700 bg-teal-50 hover:bg-teal-100 px-2 py-1 rounded-lg">
          질문 넣기
        </button>
      </div>
      <div class="grid grid-cols-3 gap-1.5 pt-1 text-[11px] tabular text-muted">
        <div>최저 <strong class="text-ink">${it.min ? fmtKrw(it.min) : "-"}</strong></div>
        <div>평균 <strong class="text-teal-800">${it.avg ? fmtKrw(it.avg) : "-"}</strong></div>
        <div>최고 <strong class="text-ink">${it.max ? fmtKrw(it.max) : "-"}</strong></div>
      </div>
    `;
    card.querySelector(".ask-cat-btn").addEventListener("click", () => {
      const prompt = `${it.q || it.nm} 전국 평균 시세와 주요 지역 합리적인 병원 비교, 4세대 실손 청구 시 유의사항을 알려줘.`;
      $("#chat-input").value = prompt;
      updateCharCount();
      switchMobilePane("chat");
      $("#chat-input").focus();
      showToast("질문 입력창에 반영했습니다. 전송을 눌러 실행하세요!");
    });
    list.appendChild(card);
  });
}

/* ---------- 7. Tabs, Mobile Navigation & Input Events ---------- */
function switchLeftTab(tabName) {
  $$(".left-tab-btn").forEach((b) => {
    const active = b.dataset.leftTab === tabName;
    b.setAttribute("aria-selected", String(active));
    b.className = active
      ? "left-tab-btn py-2 px-2 rounded-lg text-xs font-bold bg-white text-teal-800 shadow-sm border border-line"
      : "left-tab-btn py-2 px-2 rounded-lg text-xs font-semibold text-muted hover:text-ink border border-transparent";
  });
  $$(".left-panel").forEach((p) => p.classList.add("hidden"));
  $(`#panel-${tabName}`)?.classList.remove("hidden");
  if (tabName === "silson") renderSilsonSimulator();
}

function switchMobilePane(pane) {
  if (window.innerWidth >= 1024) return;
  const left = $("#left-pane");
  const right = $("#right-pane");
  const btnChat = $("#mob-tab-chat");
  const btnTools = $("#mob-tab-tools");
  if (pane === "tools") {
    left.classList.remove("hidden");
    left.classList.add("flex", "h-[calc(100vh-6.2rem)]");
    right.classList.add("hidden");
    btnTools.className = "py-2.5 text-teal-700 border-b-2 border-teal-700";
    btnChat.className = "py-2.5 text-muted border-b-2 border-transparent";
  } else {
    left.classList.add("hidden");
    left.classList.remove("flex", "h-[calc(100vh-6.2rem)]");
    right.classList.remove("hidden");
    btnChat.className = "py-2.5 text-teal-700 border-b-2 border-teal-700";
    btnTools.className = "py-2.5 text-muted border-b-2 border-transparent";
  }
}

function updateCharCount() {
  const val = $("#chat-input").value;
  $("#char-count").textContent = `${val.length.toLocaleString()} / 1,500`;
  const hasRrn = /\b\d{6}-?[1-4]\d{6}\b/.test(val);
  $("#pii-warning").classList.toggle("hidden", !hasRrn);
}

/* ---------- 8. Boot ---------- */
function init() {
  if (window.lucide) window.lucide.createIcons();
  checkHealth();
  renderScenarios();
  renderSilsonSimulator();
  loadCatalog();

  $$(".left-tab-btn").forEach((b) => b.addEventListener("click", () => switchLeftTab(b.dataset.leftTab)));
  $$("[data-quick-scenario]").forEach((b) =>
    b.addEventListener("click", () => runScenarioByIndex(Number(b.dataset.quickScenario))),
  );
  $("#mob-tab-chat").addEventListener("click", () => switchMobilePane("chat"));
  $("#mob-tab-tools").addEventListener("click", () => switchMobilePane("tools"));
  $("#btn-reset-session").addEventListener("click", () => resetSession(true));

  // Silson simulator controls
  $$(".sim-gen-btn").forEach((b) =>
    b.addEventListener("click", () => {
      state.simGen = Number(b.dataset.gen);
      $$(".sim-gen-btn").forEach((x) => {
        const active = Number(x.dataset.gen) === state.simGen;
        x.className = active
          ? "sim-gen-btn py-1.5 rounded-lg text-xs font-bold border border-teal-700 bg-teal-50 text-teal-800"
          : "sim-gen-btn py-1.5 rounded-lg text-xs font-semibold border border-line bg-white text-muted";
      });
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
