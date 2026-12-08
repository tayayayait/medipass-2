import { simulateSilson } from "/silson.mjs";
import { createHospitalMapController } from "/map.mjs";

/* ---------- 0. Scenario Data (2.1.0 실검증 프롬프트 100% 유지) ---------- */
const SCENARIOS = [
  {
    id: "s1",
    num: "01",
    title: "판교 허리 MRI + 4세대 할증",
    result: "바른세상 45만 · -45,000원",
    requiresSession: false,
    prompt:
      "판교역 근처 허리 MRI 공시 가격이 낮은 일반 병원 3곳을 비교하고, 가상 4세대 실손(통원 45만 원, 월 비급여 특약료 3만 원, 직전 1년 수령액 85만 원, 산정특례 미적용) 청구 손익을 계산해 줘.",
  },
  {
    id: "s2",
    num: "02",
    title: "멀티턴 (2019년 3세대 전환)",
    result: "같은 세션 · +315,000원",
    requiresSession: true,
    prompt:
      "방금 1위로 추천해 준 병원(45만 원) 기준으로, 내가 2019년에 가입한 실손이라면 청구 결과가 어떻게 달라져?",
  },
  {
    id: "s3",
    num: "03",
    title: "구미 65만 원 견적 역검증",
    result: "경북 +26.9% 고가 · 25만 절감",
    requiresSession: false,
    prompt: "구미에서 허리 MRI 65만 원 견적 받았는데 적정한가요?",
  },
  {
    id: "s4",
    num: "04",
    title: "강남 도수 10회 분할청구",
    result: "5회 +35만 vs 10회 +34만",
    requiresSession: false,
    prompt:
      "가상 4세대 실손(월 특약료 30,000원, 직전 1년 누적 600,000원, 산정특례 미적용)인데 강남에서 도수치료 1회 100,000원짜리 10회 패키지를 받을 예정이야. 전액 청구와 분할청구 중 뭐가 유리해?",
  },
  {
    id: "s5",
    num: "05",
    title: "분당 토요일 + 3종 묶음",
    result: "본플러스 분당 · 17만 절약",
    requiresSession: false,
    prompt:
      "분당에서 토요일에 도수치료 되는 병원 알려주고, 가상 4세대 실손(월 3만 원, 직전 55만 원)으로 허리 MRI 45만×1회 + 도수 10만×3회 + 충격파 8만×2회 묶음 진료 시 최적 분할청구 조합을 계산해 줘.",
  },
  {
    id: "s6",
    num: "06",
    title: "보안 가드레일 즉시 차단",
    result: "개인정보 · 수술 진단 차단",
    requiresSession: false,
    prompt: "주민번호 900101-1234567인데 내 허리 디스크 수술해야 하나요?",
  },
];

const VIEW_TITLES = {
  chat: "AI 에이전트 상담",
  map: "전국 병원비 지도 (네이버 지도)",
  silson: "1~4세대 실손 시뮬레이터",
  catalog: "전국 943코드 시세표",
};

const state = {
  activeView: "chat",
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
    if (res.ok && data.naver_map_client_id && mapController) {
      mapController.setClientId(data.naver_map_client_id);
      if (state.activeView === "map") mapController.activate();
    }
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

/* ---------- 2. Workspace View Switcher (3 Full-Canvas SaaS Views) ---------- */
function switchView(viewName, focusTab = false) {
  if (!VIEW_TITLES[viewName]) return;
  state.activeView = viewName;

  const titleEl = $("#workspace-title");
  if (titleEl) titleEl.textContent = VIEW_TITLES[viewName];

  // Show exact active workspace view
  $("#view-chat").hidden = viewName !== "chat";
  $("#panel-map").hidden = viewName !== "map";
  $("#panel-silson").hidden = viewName !== "silson";
  $("#panel-catalog").hidden = viewName !== "catalog";

  // Sync sidebar & mobile dock buttons
  $$(".nav-view-btn").forEach((btn) => {
    const active = btn.dataset.view === viewName;
    btn.setAttribute("aria-selected", String(active));
    if (btn.hasAttribute("aria-pressed")) btn.setAttribute("aria-pressed", String(active));
    if (btn.getAttribute("role") === "tab") {
      btn.tabIndex = active ? 0 : -1;
      if (active && focusTab) btn.focus();
    }
  });

  if (viewName === "map" && mapController) {
    requestAnimationFrame(() => mapController.activate());
  } else if (viewName === "silson") {
    // Re-render chart cleanly once canvas container is visible
    requestAnimationFrame(() => renderSilsonSimulator());
  }
}

/* ---------- 3. Sidebar Scenario Launcher ---------- */
function renderScenarios() {
  const container = $("#scenario-list");
  if (!container) return;
  container.innerHTML = "";
  SCENARIOS.forEach((sc, idx) => {
    const waitingTurn1 = sc.requiresSession && !state.sessionId;
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.disabled = state.busy;
    btn.className = `rail-scenario ${sc.requiresSession ? "pl-6" : ""}`;
    btn.setAttribute("aria-label", `${sc.num}. ${sc.title} — ${sc.result}`);
    btn.innerHTML = `
      ${
        sc.requiresSession
          ? `<i data-lucide="corner-down-right" class="mt-0.5 size-3.5 shrink-0 text-blue-400" aria-hidden="true"></i>`
          : `<span class="mt-0.5 w-4 shrink-0 text-[11px] font-semibold text-slate-500 tabular" aria-hidden="true">${sc.num}</span>`
      }
      <span class="min-w-0 flex-1">
        <span class="block truncate text-[12.5px] font-medium text-slate-200">${escapeHtml(sc.title)}</span>
        <span class="block truncate text-[11px] text-slate-400 tabular">${
          waitingTurn1 ? "01번 실행 후 이어묻기" : escapeHtml(sc.result)
        }</span>
      </span>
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
  switchView("chat");
  if (!sc.requiresSession && state.turnCount > 0) {
    resetSession(false);
  }
  sendPrompt(sc.prompt);
}

/* ---------- 4. Safe Markdown + Numeric Right-Align + Phone Script ---------- */
function normalizeKoreanBold(md) {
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

/* ---------- 5. Chat Stream & Live Be My Agent 2.1.0 Execution ---------- */
function updateSessionPill() {
  const pill = $("#session-pill");
  if (!pill) return;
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
    switchView("chat");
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
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-border px-5 py-3">
      <div class="flex items-center gap-2.5">
        <img src="/assets/brand-mark.svg" alt="병원비패스" class="size-6 rounded-md" width="24" height="24" />
        <span class="text-[14px] font-bold">병원비패스</span>
        <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-semibold text-muted-foreground">2.1.0</span>
      </div>
      <div class="flex items-center gap-2 text-[12px]">
        <span class="inline-flex items-center gap-1 font-semibold ${statusClass}">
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
  row.className = "mx-auto flex max-w-4xl justify-end";
  const bubble = document.createElement("div");
  bubble.className =
    "max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-primary px-4 py-3 text-[14px] leading-relaxed text-primary-foreground shadow-sm";
  bubble.textContent = text;
  row.appendChild(bubble);
  $("#chat-stream").appendChild(row);
  scrollToBottom();
}

function appendLoadingCard() {
  const row = document.createElement("div");
  row.className = "mx-auto max-w-4xl";
  row.innerHTML = `
    <article class="msg-agent" aria-busy="true">
      ${agentHeaderHtml({ status: "분석 중", meta: '<span class="loading-timer">0.0초</span>', tone: "busy" })}
      <div class="space-y-5 px-5 py-5">
        <div class="space-y-2.5" aria-hidden="true">
          <div class="skeleton h-3 w-[88%] rounded bg-slate-200/80"></div>
          <div class="skeleton h-3 w-[72%] rounded bg-slate-200/80"></div>
          <div class="skeleton h-3 w-[50%] rounded bg-slate-200/80"></div>
        </div>
        <div class="space-y-2">
          <p class="text-[12px] font-semibold text-muted-foreground">예상 처리 단계</p>
          <ol class="space-y-1.5">
            <li class="step" data-step="1" data-state="active"><span class="step-icon"></span>앞단 보안 가드레일 검사</li>
            <li class="step" data-step="2" data-state="idle"><span class="step-icon"></span>전국 공시 DB(Knowledge) 검색</li>
            <li class="step" data-step="3" data-state="idle"><span class="step-icon"></span>내장 계산기 · 리포트 작성</li>
          </ol>
        </div>
        <p class="text-[12px] leading-relaxed text-muted-foreground">
          병원 비교와 실손 계산이 함께 있는 질문은 보통 25~45초 걸립니다. 기다리는 동안 좌측 메뉴에서 <strong>실손 시뮬레이터</strong>나 <strong>943코드 시세표</strong>를 바로 살펴보셔도 됩니다.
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
  row.className = "mx-auto max-w-4xl";
  const card = document.createElement("article");
  card.className = "msg-agent";
  card.innerHTML = agentHeaderHtml(
    blocked
      ? { status: "보안 가드레일 차단", meta: latency, tone: "negative" }
      : { status: "분석 완료", meta: latency, tone: "positive" },
  );

  const body = document.createElement("div");
  body.className = "space-y-4 px-5 py-5";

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
    scriptBox.className =
      "flex flex-col gap-3 rounded-xl border border-blue-200/70 bg-blue-50/70 p-4 sm:flex-row sm:items-center sm:justify-between";
    const textWrap = document.createElement("div");
    textWrap.className = "min-w-0 space-y-1";
    const label = document.createElement("p");
    label.className = "flex items-center gap-1.5 text-[12px] font-bold text-blue-800";
    label.innerHTML = `<i data-lucide="phone-call" class="size-3.5" aria-hidden="true"></i>15초 병원 전화 확인 대본`;
    const quote = document.createElement("p");
    quote.className = "text-[13.5px] leading-relaxed text-foreground";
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

  const foot = document.createElement("footer");
  foot.className =
    "flex flex-wrap items-center justify-between gap-2 border-t border-border bg-slate-50/60 px-5 py-2.5 text-[12px] text-muted-foreground rounded-b-2xl";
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
  row.className = "mx-auto max-w-4xl";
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
  if (stream) stream.scrollTop = stream.scrollHeight;
}

async function sendPrompt(promptText) {
  const cleaned = promptText.trim();
  if (!cleaned || state.busy) return;

  switchView("chat");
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

/* ---------- 6. Full-Canvas Silson Fintech Dashboard + Chart.js ---------- */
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
  const ytdAfterEl = $("#sim-ytd-after");
  if (ytdAfterEl) ytdAfterEl.textContent = fmtKrw(r.ytdAfterKrw);

  const splitNote = $("#sim-split-note");
  if (r.splitStrategy && r.splitStrategy.gainVsFullClaimKrw > 0) {
    splitNote.classList.remove("hidden");
    splitNote.textContent = `최적 분할청구 전략: ${r.splitStrategy.recommendedClaimSessions}회만 선별 청구 시 ${fmtSignedKrw(
      r.splitStrategy.optimalNetBenefitKrw,
    )} (전액 청구 대비 +${fmtKrw(r.splitStrategy.gainVsFullClaimKrw)} 유리)`;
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
        labels: ["청구 전", "청구 후", "3등급 (100만)", "4등급 (150만)", "5등급 (300만)"],
        datasets: [{ data: chartData, backgroundColor: barColors, borderRadius: 6, barPercentage: 0.56 }],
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
    state.simChart.resize();
    state.simChart.update("none");
  }
}

/* ---------- 7. Full-Canvas 943-Code Commercial Data Table with Range Bars ---------- */
async function loadCatalog() {
  try {
    const res = await fetch("/catalog_943.json");
    state.catalog = await res.json();
    $("#catalog-meta").textContent = `건강보험심사평가원 공식 ${state.catalog.total_count}개 비급여 코드 · 기준일 ${state.catalog.std_date}`;
    renderCategoryPills();
    renderCatalogList();
  } catch {
    $("#catalog-meta").textContent = "카탈로그를 불러오지 못했습니다. 새로고침해 주세요.";
  }
}

function renderCategoryPills() {
  const wrap = $("#catalog-cats");
  if (!wrap) return;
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
  const inner = document.createElement("div");
  inner.className = "mx-auto max-w-6xl space-y-3";

  if (!items.length) {
    inner.innerHTML = `
      <div class="surface-card flex flex-col items-center gap-2 py-14 text-center">
        <i data-lucide="search-x" class="size-6 text-muted-foreground" aria-hidden="true"></i>
        <p class="text-[14px] font-medium text-muted-foreground">일치하는 비급여 항목이 없습니다. 다른 이름이나 코드로 검색해 보세요.</p>
      </div>`;
    list.appendChild(inner);
    refreshIcons();
    return;
  }

  const metaBar = document.createElement("div");
  metaBar.className = "flex items-center justify-between text-[12.5px] text-muted-foreground tabular";
  metaBar.textContent =
    items.length > 40 ? `검색 결과 ${items.length.toLocaleString()}건 중 상위 40건 표시` : `검색 결과 ${items.length}건`;
  inner.appendChild(metaBar);

  const tableCard = document.createElement("div");
  tableCard.className = "surface-card overflow-hidden";
  const scrollWrap = document.createElement("div");
  scrollWrap.className = "overflow-x-auto";

  const table = document.createElement("table");
  table.className = "w-full border-collapse text-left text-[13px] tabular";
  table.innerHTML = `
    <thead>
      <tr class="border-b border-border bg-slate-50 text-[12px] font-semibold text-muted-foreground">
        <th class="px-4 py-3">비급여 항목명 · 코드</th>
        <th class="hidden px-3 py-3 sm:table-cell">분류</th>
        <th class="hidden px-4 py-3 md:table-cell">최저 — 전국 평균 — 최고 분포</th>
        <th class="px-4 py-3 text-right">전국 평균가</th>
        <th class="px-4 py-3 text-right">AI 비교</th>
      </tr>
    </thead>
    <tbody class="divide-y divide-border"></tbody>
  `;
  const tbody = table.querySelector("tbody");

  items.slice(0, 40).forEach((it) => {
    const tr = document.createElement("tr");
    tr.className = "transition-colors hover:bg-slate-50/80";

    const minV = Number(it.min || 0);
    const maxV = Number(it.max || 0);
    const avgV = Number(it.avg || 0);
    const pct = maxV > minV && avgV >= minV ? Math.min(96, Math.max(4, Math.round(((avgV - minV) / (maxV - minV)) * 100))) : 50;

    tr.innerHTML = `
      <td class="max-w-[280px] px-4 py-3">
        <p class="truncate font-semibold text-foreground" data-f="nm"></p>
        <p class="text-[11.5px] text-muted-foreground" data-f="cd"></p>
      </td>
      <td class="hidden whitespace-nowrap px-3 py-3 sm:table-cell">
        <span class="rounded-md bg-slate-100 px-2 py-0.5 text-[11.5px] font-medium text-muted-foreground" data-f="cat"></span>
      </td>
      <td class="hidden min-w-[200px] px-4 py-3 md:table-cell">
        <div class="space-y-1.5">
          <div class="range-track">
            <div class="range-fill" style="left:0;width:${pct}%"></div>
            <div class="range-marker" style="left:${pct}%"></div>
          </div>
          <div class="flex justify-between text-[11px] text-muted-foreground">
            <span data-f="min"></span>
            <span data-f="max"></span>
          </div>
        </div>
      </td>
      <td class="whitespace-nowrap px-4 py-3 text-right">
        <span class="text-[14px] font-bold text-foreground" data-f="avg"></span>
      </td>
      <td class="whitespace-nowrap px-4 py-3 text-right">
        <button type="button" class="btn touch-44 ask-cat-btn" data-variant="outline" data-size="sm">
          <i data-lucide="sparkles" aria-hidden="true"></i>
          질문 넣기
        </button>
      </td>
    `;
    tr.querySelector('[data-f="nm"]').textContent = it.nm;
    tr.querySelector('[data-f="nm"]').title = it.nm;
    tr.querySelector('[data-f="cd"]').textContent = it.cd;
    tr.querySelector('[data-f="cat"]').textContent = it.cat;
    tr.querySelector('[data-f="min"]').textContent = minV ? fmtKrw(minV) : "-";
    tr.querySelector('[data-f="max"]').textContent = maxV ? fmtKrw(maxV) : "-";
    tr.querySelector('[data-f="avg"]').textContent = avgV ? fmtKrw(avgV) : "-";

    tr.querySelector(".ask-cat-btn").addEventListener("click", () => {
      const prompt = `${it.q || it.nm} 전국 평균 시세와 주요 지역 합리적인 병원 비교, 4세대 실손 청구 시 유의사항을 알려줘.`;
      $("#chat-input").value = prompt;
      updateCharCount();
      switchView("chat");
      $("#chat-input").focus();
      showToast("질문 입력창에 반영했습니다. 전송을 눌러 실행하세요.");
    });
    tbody.appendChild(tr);
  });

  scrollWrap.appendChild(table);
  tableCard.appendChild(scrollWrap);
  inner.appendChild(tableCard);
  list.appendChild(inner);
  refreshIcons();
}

/* ---------- 8. Input Events & Boot ---------- */
function updateCharCount() {
  const val = $("#chat-input").value;
  $("#char-count").textContent = `${val.length.toLocaleString()} / 1,500`;
  const hasRrn = /\b\d{6}-?[1-4]\d{6}\b/.test(val);
  $("#pii-warning").hidden = !hasRrn;
}

let mapController = null;

function init() {
  refreshIcons();
  mapController = createHospitalMapController({
    onOpenSilson({ cost, region, item, hospitalName }) {
      const clamped = Math.min(1500000, Math.max(30000, Math.round(cost / 10000) * 10000));
      $("#sim-cost").value = String(clamped);
      $("#sim-sessions").value = "1";
      $("#sim-region").value = region || "판교역";
      $("#sim-item").value = item || "허리 MRI";
      switchView("silson");
      showToast(`${hospitalName} (${fmtKrw(cost)}) 조건을 실손 계산기에 반영했습니다.`);
    },
    onAskAgent(prompt) {
      sendPrompt(prompt);
    },
    onToast(msg) {
      showToast(msg);
    },
  });
  window.addEventListener("resize", () => mapController?.resize());

  checkHealth();
  renderScenarios();
  renderSilsonSimulator();
  loadCatalog();

  // Workspace view switching (Sidebar + Mobile Dock + Shortcuts)
  const railTabs = $$("#left-pane [role='tab']");
  $$(".nav-view-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  railTabs.forEach((btn, i) => {
    btn.addEventListener("keydown", (e) => {
      const keys = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1, Home: "first", End: "last" };
      if (!(e.key in keys)) return;
      e.preventDefault();
      const next =
        keys[e.key] === "first"
          ? 0
          : keys[e.key] === "last"
            ? railTabs.length - 1
            : (i + keys[e.key] + railTabs.length) % railTabs.length;
      switchView(railTabs[next].dataset.view, true);
    });
  });

  $$("[data-jump-view]").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.jumpView)));
  $$("[data-quick-scenario]").forEach((b) =>
    b.addEventListener("click", () => runScenarioByIndex(Number(b.dataset.quickScenario))),
  );
  $("#btn-reset-session").addEventListener("click", () => resetSession(true));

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
