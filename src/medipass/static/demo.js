/**
 * 병원비패스 (MediPass) 인터랙티브 대시보드 모듈
 * - 한글 초성(es-hangul) + 퍼지(Fuse.js) 943개 공식 비급여 자동완성
 * - 병원 카드 ↔ 네이버 지도 양방향 동기화 + 클릭 병원 기준 <10ms 실손 재계산
 * - Chart.js 4세대 실손 1~5등급 할증 절벽 시각화 & What-If 슬라이더
 * - 다회차 최적 분할청구 전략 · 2~3곳 나란히 비교 · 전화 대본 복사 · PNG 결과 카드 저장
 */

import {
  SAVED_HOSPITALS_KEY,
  loadSavedHospitals,
  removeQuote,
  removeSavedHospital,
  saveHospital,
  savedHospitalKey,
  saveQuote,
} from "./saved-hospitals.mjs";

const STORAGE_CHECKLIST_KEY = "medipass_checked_items_v1";
const RESTRICTED_KEYWORDS = ["국군", "군병원", "경찰병원", "교도소", "구치소", "소년원"];

// Optional ESM load of toss/es-hangul (MIT) with clean fallback if CDN is blocked
let getChoseongFn = null;
import("https://esm.sh/es-hangul@2.3.5")
  .then((mod) => {
    if (typeof mod.getChoseong === "function") {
      getChoseongFn = mod.getChoseong;
      rebuildCatalogSearchIndex();
    }
  })
  .catch(() => {
    getChoseongFn = null;
  });

const state = {
  catalog: null,
  fuse: null,
  activeCategory: "전체",
  acResults: [],
  acIndex: -1,
  lastData: null,
  lastElapsedMs: 0,
  selectedHospitalYkiho: null,
  priceBasis: "auto", // auto | min | max
  currentSilson: null,
  precheckRequest: null,
  silsonRequest: null,
  compareRequest: null,
  sortBy: "score", // score | price | distance | grade1
  filters: {
    saturdayOnly: false,
    nightOnly: false,
    equipOnly: false,
    parkingOnly: false,
    civilianOnly: false,
  },
  compareSet: new Set(),
  savedHospitals: [],
  quoteEditor: null,
  aiInteractionId: null,
  lastScanResult: null,
  map: null,
  markersByYkiho: new Map(),
  infoWindowsByYkiho: new Map(),
  allMarkers: [],
  activeInfoWindow: null,
  tierChart: null,
  priceChart: null,
  bundleChart: null,
  simDebounceTimer: null,
  checkedItems: loadCheckedItems(),
  bundleItems: [
    { name: "허리 MRI (일반)", unit_cost_krw: 450000, session_count: 1, visit_type: "outpatient" },
    { name: "도수치료", unit_cost_krw: 100000, session_count: 3, visit_type: "outpatient" },
    { name: "체외충격파", unit_cost_krw: 80000, session_count: 2, visit_type: "outpatient" },
  ],
  lastBundleResult: null,
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtWon(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
  return `${Number(v).toLocaleString("ko-KR")}원`;
}

function fmtSignedWon(v) {
  const n = Number(v || 0);
  return `${n >= 0 ? "+" : ""}${n.toLocaleString("ko-KR")}원`;
}

function isRestrictedName(name) {
  return RESTRICTED_KEYWORDS.some((kw) => String(name || "").includes(kw));
}

function loadCheckedItems() {
  try {
    const raw = localStorage.getItem(STORAGE_CHECKLIST_KEY);
    return new Set(raw ? JSON.parse(raw) : []);
  } catch {
    return new Set();
  }
}

function saveCheckedItems() {
  try {
    localStorage.setItem(STORAGE_CHECKLIST_KEY, JSON.stringify([...state.checkedItems]));
  } catch {
    // ignore private browsing quota errors
  }
}

function refreshIcons() {
  if (window.lucide && typeof window.lucide.createIcons === "function") {
    window.lucide.createIcons();
  }
}

function showToast(text, tone = "teal") {
  const bg =
    tone === "error"
      ? "#be123c"
      : tone === "info"
        ? "#1e293b"
        : "#0f766e";
  if (typeof window.Toastify === "function") {
    window.Toastify({
      text,
      duration: 2800,
      gravity: "top",
      position: "right",
      stopOnFocus: true,
      style: {
        background: bg,
        borderRadius: "10px",
        fontSize: "12px",
        fontWeight: "600",
        boxShadow: "0 8px 20px rgba(15,23,42,0.18)",
      },
    }).showToast();
  }
}

function setFormError(msg) {
  const banner = document.getElementById("formErrorBanner");
  const textEl = document.getElementById("formErrorText");
  if (!msg) {
    banner.classList.add("hidden");
    textEl.textContent = "";
    return;
  }
  textEl.textContent = msg;
  banner.classList.remove("hidden");
  refreshIcons();
}

// ==================== 1. 943-Item Hangul Chosung + Fuzzy Catalog ====================

function extractChosung(text) {
  if (getChoseongFn) {
    try {
      return getChoseongFn(String(text || "")).replace(/\s+/g, "");
    } catch {
      return "";
    }
  }
  // Built-in Unicode Hangul chosung fallback (100% offline-safe even before ESM resolves)
  const CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ";
  let out = "";
  for (const ch of String(text || "")) {
    const code = ch.charCodeAt(0);
    if (code >= 0xac00 && code <= 0xd7a3) {
      out += CHO[Math.floor((code - 0xac00) / 588)];
    } else if (!/\s/.test(ch)) {
      out += ch.toLowerCase();
    }
  }
  return out;
}

function isChosungOnly(q) {
  return /^[ㄱ-ㅎ\s]+$/.test(q);
}

function rebuildCatalogSearchIndex() {
  if (!state.catalog) return;
  const enriched = state.catalog.items.map((it) => ({
    ...it,
    searchText: [it.display_name, it.npay_cd, ...(it.synonyms || [])].join(" "),
    chosung: extractChosung([it.display_name, ...(it.synonyms || [])].join(" ")),
  }));
  state.catalog._enriched = enriched;
  if (typeof window.Fuse === "function") {
    state.fuse = new window.Fuse(enriched, {
      keys: [
        { name: "display_name", weight: 0.45 },
        { name: "synonyms", weight: 0.35 },
        { name: "npay_cd", weight: 0.1 },
        { name: "chosung", weight: 0.1 },
      ],
      threshold: 0.38,
      ignoreLocation: true,
    });
  }
}

async function initCatalog() {
  try {
    const resp = await fetch("/api/v1/catalog/all");
    if (!resp.ok) return;
    state.catalog = await resp.json();
    document.getElementById("catalogCountBadge").textContent =
      `심평원 ${Number(state.catalog.total_count || 943).toLocaleString()}개 코드 연동`;
    rebuildCatalogSearchIndex();
    renderCategoryChips();
  } catch {
    // Non-fatal: users can still submit free text
  }
}

function renderCategoryChips() {
  if (!state.catalog) return;
  const catWrap = document.getElementById("categoryChips");
  const quickWrap = document.getElementById("quickItemChips");
  const categories = state.catalog.categories || ["전체"];

  catWrap.innerHTML = categories
    .map((cat) => {
      const active = cat === state.activeCategory;
      const cls = active
        ? "bg-slate-900 text-white border-slate-900"
        : "bg-white hover:bg-slate-100 text-slate-700 border-slate-200";
      return `<button type="button" role="tab" aria-selected="${active}" data-cat="${escapeHtml(cat)}"
        class="cat-chip px-2.5 py-1 rounded-lg text-[11px] font-semibold border whitespace-nowrap cursor-pointer transition-colors ${cls}">${escapeHtml(cat)}</button>`;
    })
    .join("");

  const curated = (state.catalog.curated || []).filter(
    (it) => state.activeCategory === "전체" || it.category === state.activeCategory
  );
  const shown = curated.slice(0, 6);
  quickWrap.innerHTML = shown
    .map(
      (it) => `<button type="button" data-quick-item="${escapeHtml(it.query_value)}"
        class="quick-item-btn inline-flex items-center gap-1 px-2 py-1 rounded-md bg-slate-100 hover:bg-teal-50 hover:text-teal-900 hover:border-teal-300 border border-transparent text-[11px] text-slate-700 font-medium cursor-pointer transition-colors">
        <span>${escapeHtml(it.query_value)}</span>
        ${it.national_avg_krw ? `<span class="text-[10px] text-slate-500 tabular">${Math.round(it.national_avg_krw / 10000)}만</span>` : ""}
      </button>`
    )
    .join("");
}

function searchClientCatalog(rawQuery) {
  if (!state.catalog || !state.catalog._enriched) return [];
  const q = rawQuery.trim();
  const pool = state.catalog._enriched;
  if (!q) {
    return pool.filter((it) => it.is_curated).slice(0, 8);
  }
  const cleanQ = q.replace(/\s+/g, "").toLowerCase();

  // 1) Pure Hangul chosung match (e.g. "ㅎㄹ", "ㄷㅅㅊㄹ")
  if (isChosungOnly(q)) {
    const chosungMatches = pool.filter((it) => it.chosung.includes(cleanQ));
    chosungMatches.sort((a, b) => Number(b.is_curated) - Number(a.is_curated) || b.national_avg_krw - a.national_avg_krw);
    return chosungMatches.slice(0, 10);
  }

  // 2) Exact/substring + Fuse.js fuzzy ranking
  const direct = pool.filter((it) => it.searchText.toLowerCase().includes(q.toLowerCase()));
  direct.sort((a, b) => Number(b.is_curated) - Number(a.is_curated) || a.display_name.length - b.display_name.length);

  const seen = new Set(direct.map((d) => d.npay_cd));
  const merged = [...direct];
  if (state.fuse && merged.length < 10) {
    for (const hit of state.fuse.search(q, { limit: 12 })) {
      if (!seen.has(hit.item.npay_cd)) {
        seen.add(hit.item.npay_cd);
        merged.push(hit.item);
      }
    }
  }
  return merged.slice(0, 10);
}

function renderAutocomplete(results) {
  const input = document.getElementById("treatmentQuery");
  const list = document.getElementById("catalogDropdown");
  state.acResults = results;
  state.acIndex = -1;

  if (!results.length) {
    list.classList.add("hidden");
    input.setAttribute("aria-expanded", "false");
    return;
  }

  list.innerHTML = results
    .map(
      (it, idx) => `
      <li role="option" data-ac-idx="${idx}" aria-selected="false"
        class="ac-opt px-3 py-2.5 text-xs hover:bg-teal-50 cursor-pointer flex items-center justify-between gap-2">
        <div class="min-w-0">
          <div class="font-bold text-slate-900 truncate">${escapeHtml(it.display_name)}</div>
          <div class="text-[10px] text-slate-500 flex items-center gap-1.5 mt-0.5">
            <span class="font-mono text-teal-800">${escapeHtml(it.npay_cd)}</span>
            <span>·</span>
            <span>${escapeHtml(it.category)}</span>
          </div>
        </div>
        <span class="text-[11px] font-semibold text-slate-700 tabular shrink-0">
          ${it.national_avg_krw ? `전국 평균 ${fmtWon(it.national_avg_krw)}` : "공시 항목"}
        </span>
      </li>`
    )
    .join("");

  list.classList.remove("hidden");
  input.setAttribute("aria-expanded", "true");
}

function closeAutocomplete() {
  const input = document.getElementById("treatmentQuery");
  const list = document.getElementById("catalogDropdown");
  list.classList.add("hidden");
  input.setAttribute("aria-expanded", "false");
  state.acIndex = -1;
}

function selectAutocompleteItem(idx) {
  const item = state.acResults[idx];
  if (!item) return;
  document.getElementById("treatmentQuery").value = item.query_value || item.display_name;
  closeAutocomplete();
}

// ==================== 2. Naver Map Bidirectional Sync ====================

function initMap(lat = 37.394776, lng = 127.11116) {
  if (typeof window.naver === "undefined" || !window.naver.maps) {
    document.getElementById("naverMap").innerHTML =
      '<div class="h-full flex items-center justify-center text-xs text-slate-600 p-4 text-center">네이버 지도 SDK 로드 대기 중 (등록된 도메인에서 정상 표시됩니다)</div>';
    return;
  }
  const center = new window.naver.maps.LatLng(lat, lng);
  if (!state.map) {
    state.map = new window.naver.maps.Map("naverMap", {
      center,
      zoom: 13,
      zoomControl: true,
      zoomControlOptions: { position: window.naver.maps.Position.TOP_RIGHT },
    });
  } else {
    state.map.setCenter(center);
  }
}

function clearMarkers() {
  state.allMarkers.forEach((m) => m.setMap(null));
  state.allMarkers = [];
  state.markersByYkiho.clear();
  state.infoWindowsByYkiho.clear();
  if (state.activeInfoWindow) {
    state.activeInfoWindow.close();
    state.activeInfoWindow = null;
  }
}

function buildMarkerIconHtml(h, isSelected) {
  const priceLabel =
    h.min_prc_krw >= 10000
      ? `${Math.round(h.min_prc_krw / 10000)}만`
      : `${(h.min_prc_krw / 1000).toFixed(0)}천`;
  const bg = isSelected ? "#0f766e" : h.rank === 1 ? "#0d9488" : "#1e40af";
  const ring = isSelected ? "box-shadow:0 0 0 3px #99f6e4,0 4px 10px rgba(15,23,42,.35);transform:scale(1.06);" : "box-shadow:0 2px 6px rgba(15,23,42,.28);";
  return `<div style="background:${bg};color:#fff;padding:4px 9px;border-radius:999px;font-size:11px;font-weight:800;white-space:nowrap;border:1.5px solid #fff;${ring}">#${h.rank} ${escapeHtml(priceLabel)}</div>`;
}

function renderMap(data) {
  if (!data || !data.location) return;
  const baseLat = data.location.lat || 37.394776;
  const baseLng = data.location.lng || 127.11116;
  initMap(baseLat, baseLng);
  if (!state.map) return;
  clearMarkers();

  const bounds = new window.naver.maps.LatLngBounds();
  if (data.location.lat && data.location.lng) {
    const userPos = new window.naver.maps.LatLng(data.location.lat, data.location.lng);
    bounds.extend(userPos);
    const userMarker = new window.naver.maps.Marker({
      position: userPos,
      map: state.map,
      zIndex: 50,
      icon: {
        content:
          '<div style="background:#0f172a;color:#fff;padding:4px 9px;border-radius:999px;font-size:11px;font-weight:700;border:1.5px solid #fff;box-shadow:0 2px 8px rgba(0,0,0,.35)">기준 위치</div>',
        anchor: new window.naver.maps.Point(36, 14),
      },
    });
    state.allMarkers.push(userMarker);
  }

  let plotted = 0;
  (data.hospitals || []).forEach((h) => {
    if (!h.lat || !h.lng) return;
    plotted += 1;
    const pos = new window.naver.maps.LatLng(h.lat, h.lng);
    bounds.extend(pos);
    const isSel = h.ykiho === state.selectedHospitalYkiho;
    const marker = new window.naver.maps.Marker({
      position: pos,
      map: state.map,
      zIndex: isSel ? 200 : 100 - h.rank,
      icon: {
        content: buildMarkerIconHtml(h, isSel),
        anchor: new window.naver.maps.Point(32, 15),
      },
    });
    const iw = new window.naver.maps.InfoWindow({
      borderColor: "#cbd5e1",
      borderWidth: 1,
      content: `<div style="padding:10px 12px;font-size:12px;line-height:1.5;max-width:260px;font-family:Pretendard,sans-serif">
        <div style="font-weight:800;color:#0f172a">${h.rank}위 · ${escapeHtml(h.yadm_nm)}</div>
        <div style="color:#0f766e;font-weight:800;font-variant-numeric:tabular-nums">${escapeHtml(fmtWon(h.min_prc_krw))} ~ ${escapeHtml(fmtWon(h.max_prc_krw))}</div>
        ${h.saturday_hours ? `<div style="color:#1e40af;font-size:11px;font-weight:600">토요일 ${escapeHtml(h.saturday_hours)}${h.night_hours_note ? ` · ${escapeHtml(h.night_hours_note)}` : ""}</div>` : ""}
        ${h.transit_summary ? `<div style="color:#0f766e;font-size:11px">${escapeHtml(h.transit_summary)}</div>` : ""}
        <div style="color:#475569;font-size:11px;margin-top:2px">${escapeHtml(h.addr || h.sggu_nm)}</div>
      </div>`,
    });

    window.naver.maps.Event.addListener(marker, "click", () => {
      selectHospital(h.ykiho, { scrollCard: true, panMap: false });
    });

    state.allMarkers.push(marker);
    state.markersByYkiho.set(h.ykiho, marker);
    state.infoWindowsByYkiho.set(h.ykiho, iw);
  });

  if (plotted > 0) {
    setTimeout(() => {
      window.naver.maps.Event.trigger(state.map, "resize");
      state.map.fitBounds(bounds, { top: 30, right: 30, bottom: 30, left: 30 });
    }, 80);
  }
  document.getElementById("mapMeta").textContent = `${data.location.resolved_label} · 핀 ${plotted}개 표시`;
}

function updateMapMarkerSelection(ykiho, { panMap = true } = {}) {
  if (!state.map || !state.lastData) return;
  for (const h of state.lastData.hospitals || []) {
    const marker = state.markersByYkiho.get(h.ykiho);
    if (!marker) continue;
    const isSel = h.ykiho === ykiho;
    marker.setZIndex(isSel ? 200 : 100 - h.rank);
    marker.setIcon({
      content: buildMarkerIconHtml(h, isSel),
      anchor: new window.naver.maps.Point(32, 15),
    });
  }

  const targetMarker = state.markersByYkiho.get(ykiho);
  const targetIw = state.infoWindowsByYkiho.get(ykiho);
  if (targetMarker && targetIw) {
    if (state.activeInfoWindow) state.activeInfoWindow.close();
    if (panMap) {
      state.map.panTo(targetMarker.getPosition());
    }
    targetIw.open(state.map, targetMarker);
    state.activeInfoWindow = targetIw;
  }
}

// ==================== 3. Hospital Price Basis & Instant Silson Recalculation ====================

function getSelectedHospital() {
  if (!state.lastData || !state.lastData.hospitals?.length) return null;
  return (
    state.lastData.hospitals.find((h) => h.ykiho === state.selectedHospitalYkiho) ||
    state.lastData.hospitals[0]
  );
}

function resolveHospitalSimPrice(hosp, benchmark, basis) {
  if (!hosp) return 0;
  if (basis === "min") return hosp.min_prc_krw;
  if (basis === "max") return hosp.max_prc_krw;
  // auto: matches backend pipeline typical price logic for mini-session minimums
  if (hosp.min_prc_krw < 30000 && hosp.max_prc_krw >= hosp.min_prc_krw * 3) {
    const typical = benchmark?.sido_median_krw || benchmark?.national_median_krw || hosp.max_prc_krw;
    return Math.min(hosp.max_prc_krw, Math.max(hosp.min_prc_krw, typical));
  }
  return hosp.min_prc_krw;
}

function readInsuranceOptions() {
  if (!document.getElementById("includeInsurance").checked) return null;
  const generation = Number(document.getElementById("silsonGen").value);
  if (![1, 2, 3, 4].includes(generation)) return null;

  const fields = [document.getElementById("sessionCount")];
  if (generation === 4) {
    fields.push(document.getElementById("monthlyPrem"), document.getElementById("ytdPayout"));
  }
  if (fields.some((field) => !Number.isSafeInteger(field.valueAsNumber) || !field.validity.valid)) {
    return null;
  }

  const [sessions, premium = 0, payout = 0] = fields.map((field) => field.valueAsNumber);
  return {
    generation,
    monthly_nonpayment_premium_krw: premium,
    ytd_nonpayment_payout_krw: payout,
    is_exempt_special_case: generation === 4 && document.getElementById("isExempt").checked,
    session_count: sessions,
  };
}

function setInsuranceHint(message) {
  document.getElementById("insuranceHint").textContent = message;
}

function updateInsuranceFields() {
  const enabled = document.getElementById("includeInsurance").checked;
  const fields = document.getElementById("insuranceFields");
  fields.hidden = fields.disabled = !enabled;
  document.getElementById("gen4InsuranceFields").hidden = document.getElementById("silsonGen").value !== "4";
  document.getElementById("calculateInsuranceBtn").hidden = !getSelectedHospital() || !!state.precheckRequest;
}

function clearSilsonResult() {
  clearTimeout(state.simDebounceTimer);
  state.silsonRequest?.abort();
  state.silsonRequest = null;
  state.currentSilson = null;
  renderSilsonCard(null, null);
  if (state.lastData) renderChecklist(state.lastData, null);
}

async function fetchHospitalSimulation(hospital, benchmark, basis, options, signal) {
  const response = await fetch("/api/v1/silson/simulate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...options,
      treatment_cost_krw: resolveHospitalSimPrice(hospital, benchmark, basis),
      visit_type: "outpatient",
    }),
    signal,
  });
  if (!response.ok) throw new Error("실손 계산 요청이 실패했습니다.");
  return response.json();
}

async function recalculateSilsonForCurrentSelection({ notify = false } = {}) {
  const hosp = getSelectedHospital();
  const options = readInsuranceOptions();
  if (!hosp || !options || state.precheckRequest) return;
  state.silsonRequest?.abort();
  const request = new AbortController();
  state.silsonRequest = request;
  try {
    const sim = await fetchHospitalSimulation(
      hosp, state.lastData.benchmark, state.priceBasis, options, request.signal,
    );
    if (request.signal.aborted) return;
    state.currentSilson = sim;
    setInsuranceHint("");
    renderSilsonCard(sim, hosp);
    renderChecklist(state.lastData, sim);
    if (notify) {
      showToast(`${hosp.yadm_nm} 기준으로 실손을 계산했습니다.`);
    }
  } catch {
    if (!request.signal.aborted) {
      clearSilsonResult();
      setInsuranceHint("실손 계산을 다시 시도해 주세요.");
    }
  } finally {
    if (state.silsonRequest === request) state.silsonRequest = null;
  }
}

function selectHospital(ykiho, { scrollCard = false, panMap = true } = {}) {
  if (!ykiho) return;
  if (state.selectedHospitalYkiho !== ykiho) clearSilsonResult();
  state.selectedHospitalYkiho = ykiho;
  updateMapMarkerSelection(ykiho, { panMap });

  document.querySelectorAll(".hosp-card").forEach((el) => {
    const isSel = el.dataset.ykiho === ykiho;
    el.classList.toggle("hosp-card-active", isSel);
    el.setAttribute("aria-current", isSel ? "true" : "false");
    if (isSel && scrollCard) {
      el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  });
  recalculateSilsonForCurrentSelection({ notify: true });
}

// ==================== 4. Chart.js Renderers (Tier Cliff & Price Range) ====================

const thresholdLinesPlugin = {
  id: "silsonThresholdLines",
  afterDatasetsDraw(chart) {
    const { ctx, chartArea, scales } = chart;
    if (!chartArea || !scales?.x) return;
    const markers = [
      { value: 1_000_000, label: "3등급 +100% (100만)", color: "#e11d48" },
      { value: 1_500_000, label: "4등급 +200%", color: "#be123c" },
      { value: 3_000_000, label: "5등급 +300%", color: "#881337" },
    ];
    ctx.save();
    for (const m of markers) {
      if (m.value > scales.x.max) continue;
      const x = scales.x.getPixelForValue(m.value);
      ctx.beginPath();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = m.color;
      ctx.lineWidth = 1.5;
      ctx.moveTo(x, chartArea.top - 4);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();

      ctx.setLineDash([]);
      ctx.fillStyle = m.color;
      ctx.font = "700 10px Pretendard, sans-serif";
      ctx.textAlign = x > chartArea.right - 70 ? "right" : "center";
      ctx.fillText(m.label, x, chartArea.top - 8);
    }
    ctx.restore();
  },
};

function renderTierCliffChart(sim) {
  const canvas = document.getElementById("silsonTierChart");
  if (!canvas || typeof window.Chart === "undefined") return;
  if (state.tierChart) {
    state.tierChart.destroy();
    state.tierChart = null;
  }

  const maxNeeded = Math.max(1_600_000, Math.ceil((sim.ytd_after_krw + 250_000) / 500_000) * 500_000);
  const newClaimColor =
    sim.decision === "SKIP_CLAIM"
      ? "#e11d48"
      : sim.decision === "EXEMPT_CLAIM"
        ? "#2563eb"
        : "#0d9488";

  state.tierChart = new window.Chart(canvas.getContext("2d"), {
    type: "bar",
    data: {
      labels: ["올해 비급여 누적"],
      datasets: [
        {
          label: "기존 수령액",
          data: [sim.ytd_before_krw],
          backgroundColor: "#64748b",
          borderRadius: { topLeft: 6, bottomLeft: 6 },
          barThickness: 26,
        },
        {
          label: "이번 예상 실수령액",
          data: [sim.expected_payout_krw],
          backgroundColor: newClaimColor,
          borderRadius: { topRight: 6, bottomRight: 6 },
          barThickness: 26,
        },
      ],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 220 },
      layout: { padding: { top: 22, right: 12, bottom: 2, left: 4 } },
      plugins: {
        legend: {
          display: true,
          position: "bottom",
          labels: { boxWidth: 10, font: { size: 11, family: "Pretendard" }, color: "#334155" },
        },
        tooltip: {
          callbacks: {
            label: (ctx) => `${ctx.dataset.label}: ${fmtWon(ctx.raw)}`,
          },
        },
      },
      scales: {
        x: {
          stacked: true,
          min: 0,
          max: maxNeeded,
          grid: { color: "rgba(148,163,184,0.2)" },
          ticks: {
            font: { size: 10 },
            color: "#475569",
            callback: (val) => `${Math.round(Number(val) / 10000)}만`,
          },
        },
        y: {
          stacked: true,
          grid: { display: false },
          ticks: { display: false },
        },
      },
    },
    plugins: [thresholdLinesPlugin],
  });
}

function renderPriceComparisonChart(data) {
  const canvas = document.getElementById("priceCompareChart");
  if (!canvas || typeof window.Chart === "undefined") return;
  if (state.priceChart) {
    state.priceChart.destroy();
    state.priceChart = null;
  }

  const hospitals = (data.hospitals || []).slice(0, 5);
  if (!hospitals.length) return;
  const refPrice = data.benchmark?.sido_avg_krw || data.benchmark?.national_avg_krw || 0;

  const labels = hospitals.map((h) =>
    h.yadm_nm.length > 9 ? `${h.yadm_nm.slice(0, 9)}…` : h.yadm_nm
  );
  const minPrices = hospitals.map((h) => h.min_prc_krw);
  const avgLine = hospitals.map(() => refPrice);

  state.priceChart = new window.Chart(canvas.getContext("2d"), {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          label: "병원 공시 최저가",
          data: minPrices,
          backgroundColor: hospitals.map((h) => (h.rank === 1 ? "#0f766e" : "#3b82f6")),
          borderRadius: 6,
          barPercentage: 0.58,
        },
        ...(refPrice > 0
          ? [
              {
                type: "line",
                label: "시·도 평균가",
                data: avgLine,
                borderColor: "#d97706",
                borderWidth: 2,
                borderDash: [5, 4],
                pointRadius: 0,
                fill: false,
              },
            ]
          : []),
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 240 },
      plugins: {
        legend: {
          position: "bottom",
          labels: { boxWidth: 10, font: { size: 11, family: "Pretendard" }, color: "#334155" },
        },
        tooltip: {
          callbacks: {
            label: (ctx) => `${ctx.dataset.label}: ${fmtWon(ctx.raw)}`,
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: { font: { size: 10, family: "Pretendard" }, color: "#334155" },
        },
        y: {
          beginAtZero: true,
          grid: { color: "rgba(148,163,184,0.18)" },
          ticks: {
            font: { size: 10 },
            color: "#475569",
            callback: (val) => `${Math.round(Number(val) / 10000)}만`,
          },
        },
      },
    },
  });
}

// ==================== 5. Main Result Renderers ====================

function renderSummaryCard(data, elapsedMs) {
  const bm = data.benchmark;
  const el = document.getElementById("summaryCard");
  el.innerHTML = `
    <div class="flex flex-wrap items-start justify-between gap-2">
      <div>
        <div class="flex items-center gap-2">
          <span class="text-xs font-mono font-bold text-teal-800 bg-teal-50 border border-teal-200 px-2 py-0.5 rounded-md">${escapeHtml(bm ? bm.npay_cd : "-")}</span>
          <span class="text-xs font-medium text-slate-500">${escapeHtml(data.location?.resolved_label || "")}</span>
        </div>
        <h2 class="text-lg font-extrabold text-slate-900 mt-1 tracking-tight">${escapeHtml(bm ? bm.canonical_name : data.status)}</h2>
      </div>
      <div class="inline-flex items-center gap-1.5 text-xs text-slate-600 bg-slate-100 px-2.5 py-1 rounded-lg tabular">
        <i data-lucide="zap" class="w-3.5 h-3.5 text-teal-700" aria-hidden="true"></i>
        <span>응답 <strong class="text-slate-900">${(elapsedMs / 1000).toFixed(2)}초</strong></span>
      </div>
    </div>

    <p class="text-xs text-slate-600 leading-relaxed">${escapeHtml(data.message)}</p>

    ${
      bm
        ? `<div class="grid grid-cols-3 gap-2.5">
            <div class="bg-slate-50 rounded-xl p-3 border border-slate-200">
              <div class="text-[11px] font-medium text-slate-600">시·도 평균가</div>
              <div class="text-sm sm:text-base font-extrabold text-slate-900 mt-0.5 tabular">${escapeHtml(fmtWon(bm.sido_avg_krw || bm.national_avg_krw))}</div>
            </div>
            <div class="bg-slate-50 rounded-xl p-3 border border-slate-200">
              <div class="text-[11px] font-medium text-slate-600">전국 중간가</div>
              <div class="text-sm sm:text-base font-extrabold text-slate-900 mt-0.5 tabular">${escapeHtml(fmtWon(bm.national_median_krw))}</div>
            </div>
            <div class="bg-amber-50 rounded-xl p-3 border border-amber-200">
              <div class="text-[11px] font-semibold text-amber-900">동일 지역 격차</div>
              <div class="text-sm sm:text-base font-extrabold text-amber-950 mt-0.5 tabular">${escapeHtml(fmtWon(data.price_spread_krw))}</div>
            </div>
          </div>`
        : ""
    }

    ${
      data.hospitals?.length
        ? `<div class="pt-1">
            <div class="flex items-center justify-between mb-1.5">
              <span class="text-xs font-bold text-slate-700">추천 병원 공시 최저가 vs 시·도 평균가 비교</span>
            </div>
            <div class="h-36 w-full"><canvas id="priceCompareChart" aria-label="추천 병원 가격 비교 차트"></canvas></div>
          </div>`
        : ""
    }
  `;
  renderPriceComparisonChart(data);
}

function renderSilsonCard(sim, activeHosp) {
  const card = document.getElementById("silsonCard");
  if (!sim) {
    card.className = "hidden";
    return;
  }

  const verdictCls =
    sim.decision === "SKIP_CLAIM"
      ? "verdict-skip"
      : sim.decision === "EXEMPT_CLAIM"
        ? "verdict-exempt"
        : sim.decision === "NO_PAYOUT_BELOW_DEDUCTIBLE"
          ? "verdict-neutral"
          : "verdict-pass";

  const decisionBadgeLabel =
    sim.decision === "SKIP_CLAIM"
      ? "자비 부담 유리 (SKIP_CLAIM)"
      : sim.decision === "EXEMPT_CLAIM"
        ? "할증 제외 특례 (EXEMPT_CLAIM)"
        : sim.decision === "NO_PAYOUT_BELOW_DEDUCTIBLE"
          ? "공제 미만 (NO_PAYOUT)"
          : "청구 추천 (CLAIM_RECOMMENDED)";

  const decisionIcon =
    sim.decision === "SKIP_CLAIM"
      ? "shield-alert"
      : sim.decision === "EXEMPT_CLAIM"
        ? "shield-check"
        : "check-circle-2";

  const split = sim.split_claim_strategy;
  const showSplitCallout = split && split.gain_vs_full_claim_krw > 0;
  const curSessions = Number(document.getElementById("sessionCount").value || 1);
  const curYtd = Number(document.getElementById("ytdPayout").value || 0);
  const curPrem = Number(document.getElementById("monthlyPrem").value || 0);

  card.className = `rounded-2xl border p-5 space-y-3.5 ${verdictCls}`;
  card.innerHTML = `
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="inline-flex items-center gap-1.5 text-xs font-extrabold px-2.5 py-1 rounded-full bg-white/90 border border-current/15">
        <i data-lucide="${decisionIcon}" class="w-3.5 h-3.5" aria-hidden="true"></i>
        <span>${escapeHtml(decisionBadgeLabel)}</span>
      </div>
      <div class="flex items-center gap-1 bg-white/75 p-0.5 rounded-lg border border-black/10 text-[11px]" role="group" aria-label="계산 기준 가격 선택">
        <button type="button" data-basis="auto" class="basis-btn px-2 py-1 rounded-md font-semibold cursor-pointer ${state.priceBasis === "auto" ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-white"}">대표가</button>
        <button type="button" data-basis="min" class="basis-btn px-2 py-1 rounded-md font-semibold cursor-pointer ${state.priceBasis === "min" ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-white"}">최저가</button>
        <button type="button" data-basis="max" class="basis-btn px-2 py-1 rounded-md font-semibold cursor-pointer ${state.priceBasis === "max" ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-white"}">최고가</button>
      </div>
    </div>

    <div>
      <p class="text-sm sm:text-base font-extrabold leading-snug">${escapeHtml(sim.headline)}</p>
      <p class="text-xs opacity-90 mt-1 tabular">
        기준 병원: <strong>${escapeHtml(activeHosp?.yadm_nm || "선택 병원")}</strong> ·
        ${escapeHtml(fmtWon(sim.per_session_cost_krw || sim.treatment_cost_krw))} × <strong>${sim.session_count || 1}회</strong>
        (총 ${escapeHtml(fmtWon(sim.treatment_cost_krw))}) · ${escapeHtml(sim.generation_label)}
      </p>
    </div>

    <div class="grid grid-cols-3 gap-2 text-center bg-white/85 rounded-xl p-3 border border-black/5">
      <div>
        <div class="text-[11px] font-medium opacity-80">예상 실수령액</div>
        <div class="text-sm sm:text-base font-extrabold tabular mt-0.5">${escapeHtml(fmtWon(sim.expected_payout_krw))}</div>
      </div>
      <div>
        <div class="text-[11px] font-medium opacity-80">내년 추가 보험료</div>
        <div class="text-sm sm:text-base font-extrabold tabular mt-0.5">${escapeHtml(fmtWon(sim.next_year_extra_premium_krw))}</div>
      </div>
      <div>
        <div class="text-[11px] font-medium opacity-80">최종 순손익</div>
        <div class="text-sm sm:text-base font-black tabular mt-0.5">${escapeHtml(fmtSignedWon(sim.net_benefit_krw))}</div>
      </div>
    </div>

    ${
      showSplitCallout
        ? `<div class="rounded-xl bg-amber-50 border border-amber-300 text-amber-950 p-3 flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-start gap-2 text-xs leading-relaxed flex-1 min-w-[200px]">
              <i data-lucide="sparkles" class="w-4 h-4 text-amber-700 shrink-0 mt-0.5" aria-hidden="true"></i>
              <div>
                <div class="font-extrabold">최적 분할청구 전략 발견 (${split.recommended_claim_sessions}회 청구 · ${split.self_pay_sessions}회 자비)</div>
                <p class="mt-0.5">${escapeHtml(split.advice)}</p>
              </div>
            </div>
            <button type="button" id="applySplitBtn" data-k="${split.recommended_claim_sessions}"
              class="px-3 py-1.5 rounded-lg bg-amber-900 hover:bg-amber-950 text-white text-xs font-bold cursor-pointer shrink-0">
              ${split.recommended_claim_sessions}회로 시뮬레이션
            </button>
          </div>`
        : ""
    }

    ${
      sim.tier_before && sim.tier_after
        ? `<div class="bg-white/85 rounded-xl p-3 border border-black/5 space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-1 text-xs text-slate-800">
              <span>등급 변동: <strong>${escapeHtml(sim.tier_before.tier_name)}</strong> → <strong>${escapeHtml(sim.tier_after.tier_name)}</strong></span>
              <span class="tabular text-[11px] text-slate-600">3등급 할증 전 여유한도 <strong>${escapeHtml(fmtWon(sim.remaining_headroom_before_surcharge_krw))}</strong></span>
            </div>
            <div class="h-24 w-full"><canvas id="silsonTierChart" aria-label="4세대 실손 할증 등급 누적 차트"></canvas></div>
          </div>`
        : ""
    }

    <!-- Live What-If Sliders -->
    <div class="bg-white/80 rounded-xl p-3 border border-black/5 space-y-2.5 text-slate-800">
      <div class="flex items-center justify-between text-xs font-bold">
        <span class="inline-flex items-center gap-1.5">
          <i data-lucide="sliders-horizontal" class="w-3.5 h-3.5 text-teal-700" aria-hidden="true"></i>
          <span>실시간 What-If 시뮬레이터 (드래그 즉시 재계산)</span>
        </span>
        <span class="text-[10px] font-mono text-slate-500">audit: ${escapeHtml(sim.audit_hash)}</span>
      </div>
      <div class="grid grid-cols-1 ${sim.generation === 4 ? "sm:grid-cols-3" : ""} gap-3 text-[11px]">
        <label class="block">
          <div class="flex justify-between font-semibold mb-1">
            <span>치료 횟수</span><span id="lblSliderSessions" class="tabular text-teal-800">${curSessions}회</span>
          </div>
          <input id="sliderSessions" type="range" min="1" max="${Math.max(15, curSessions)}" step="1" value="${curSessions}" class="w-full" />
        </label>
        ${sim.generation === 4 ? `
        <label class="block">
          <div class="flex justify-between font-semibold mb-1">
            <span>직전 1년 수령액</span><span id="lblSliderYtd" class="tabular text-teal-800">${fmtWon(curYtd)}</span>
          </div>
          <input id="sliderYtd" type="range" min="0" max="${Math.max(2000000, curYtd)}" step="50000" value="${curYtd}" class="w-full" />
        </label>
        <label class="block">
          <div class="flex justify-between font-semibold mb-1">
            <span>월 비급여 특약료</span><span id="lblSliderPrem" class="tabular text-teal-800">${fmtWon(curPrem)}</span>
          </div>
          <input id="sliderPrem" type="range" min="0" max="${Math.max(80000, curPrem)}" step="5000" value="${curPrem}" class="w-full" />
        </label>` : ""}
      </div>
    </div>
  `;

  if (sim.tier_before && sim.tier_after) {
    renderTierCliffChart(sim);
  }
  bindSilsonCardInteractions();
  refreshIcons();
}

function bindSilsonCardInteractions() {
  document.querySelectorAll(".basis-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.priceBasis = btn.dataset.basis;
      recalculateSilsonForCurrentSelection({ notify: false });
    });
  });

  const applySplitBtn = document.getElementById("applySplitBtn");
  if (applySplitBtn) {
    applySplitBtn.addEventListener("click", () => {
      const targetK = Math.max(1, Number(applySplitBtn.dataset.k || 1));
      document.getElementById("sessionCount").value = String(targetK);
      recalculateSilsonForCurrentSelection({ notify: true });
    });
  }

  const bindSlider = (sliderId, inputId, labelId, fmtFn) => {
    const slider = document.getElementById(sliderId);
    if (!slider) return;
    slider.addEventListener("input", () => {
      const val = Number(slider.value);
      document.getElementById(inputId).value = String(val);
      const lbl = document.getElementById(labelId);
      if (lbl) lbl.textContent = fmtFn(val);
      clearTimeout(state.simDebounceTimer);
      state.simDebounceTimer = setTimeout(() => {
        recalculateSilsonForCurrentSelection({ notify: false });
      }, 110);
    });
  };

  bindSlider("sliderSessions", "sessionCount", "lblSliderSessions", (v) => `${v}회`);
  bindSlider("sliderYtd", "ytdPayout", "lblSliderYtd", fmtWon);
  bindSlider("sliderPrem", "monthlyPrem", "lblSliderPrem", fmtWon);
}

function getFilteredSortedHospitals() {
  const list = [...(state.lastData?.hospitals || [])];
  const filtered = list.filter((h) => {
    if (state.filters.saturdayOnly && !h.is_saturday_open) return false;
    if (state.filters.nightOnly && !h.is_night_open) return false;
    if (state.filters.equipOnly && h.has_required_equipment !== true) return false;
    if (state.filters.parkingOnly && !(h.parking_qty && h.parking_qty > 0)) return false;
    if (state.filters.civilianOnly && isRestrictedName(h.yadm_nm)) return false;
    return true;
  });

  filtered.sort((a, b) => {
    if (state.sortBy === "price") return a.min_prc_krw - b.min_prc_krw || b.value_score - a.value_score;
    if (state.sortBy === "distance") {
      return (a.distance_m ?? 999999) - (b.distance_m ?? 999999) || a.min_prc_krw - b.min_prc_krw;
    }
    if (state.sortBy === "grade1") return b.grade1_count - a.grade1_count || b.value_score - a.value_score;
    return a.rank - b.rank;
  });
  return filtered;
}

function updateSortButtonStyles() {
  document.querySelectorAll(".sort-btn").forEach((btn) => {
    const active = btn.dataset.sort === state.sortBy;
    btn.className = `sort-btn px-2.5 py-1.5 rounded-lg text-xs font-semibold border cursor-pointer transition-colors ${
      active
        ? "bg-slate-900 text-white border-slate-900"
        : "bg-white hover:bg-slate-100 text-slate-700 border-slate-200"
    }`;
  });
}

function buildPhoneScript(h) {
  const itemNm = state.lastData?.benchmark?.canonical_name || "비급여 진료";
  return `안녕하세요, 건강보험심사평가원 비급여 공시 정보를 보고 문의드립니다. [${h.yadm_nm}]의 '${itemNm}' 공시 가격이 ${fmtWon(h.min_prc_krw)}~${fmtWon(h.max_prc_krw)}으로 확인되는데, 조영제·판독료·치료시간 등 추가 옵션 포함 실제 총 비용과 예약 가능 일정을 알 수 있을까요?`;
}

function setSavedHospitalsStatus(message) {
  document.getElementById("savedHospitalsStatus").textContent = message;
}

function renderQuoteEditor(quote) {
  const now = new Date();
  const localDate = new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
  return `
    <form data-quote-form class="mt-3 space-y-2 rounded-lg border border-teal-200 bg-teal-50/50 p-3" aria-label="견적 입력">
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <label class="block text-xs font-semibold text-slate-700">
          견적 금액(원)
          <input name="amountKrw" type="number" min="1" step="1" inputmode="numeric" required value="${escapeHtml(quote?.amountKrw)}"
            class="mt-1 w-full min-w-0 rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm" />
        </label>
        <label class="block text-xs font-semibold text-slate-700">
          확인일
          <input name="confirmedOn" type="date" required value="${escapeHtml(quote?.confirmedOn ?? localDate)}"
            class="mt-1 w-full min-w-0 rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm" />
        </label>
        <label class="block text-xs font-semibold text-slate-700 sm:col-span-2">
          견적 단위
          <select name="unit" class="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm">
            <option value="single">1회</option>
            <option value="bundle" ${quote?.unit === "bundle" ? "selected" : ""}>묶음 총액</option>
          </select>
        </label>
      </div>
      <div class="flex flex-wrap gap-2">
        <button type="submit" class="min-h-[36px] rounded-lg bg-teal-700 px-3 text-xs font-semibold text-white disabled:opacity-60">견적 저장</button>
        <button type="button" data-saved-action="cancel-quote" class="min-h-[36px] rounded-lg border border-slate-300 bg-white px-3 text-xs text-slate-700">취소</button>
      </div>
    </form>`;
}

function renderSavedHospitals() {
  const list = document.getElementById("savedHospitalsList");
  if (!state.savedHospitals.length) {
    list.innerHTML = '<p class="text-sm text-slate-600">검색 결과에서 관심 병원을 저장해 주세요.</p>';
    return;
  }
  list.innerHTML = state.savedHospitals.map((record) => {
    const range = record.minPriceKrw === record.maxPriceKrw
      ? fmtWon(record.minPriceKrw)
      : `${fmtWon(record.minPriceKrw)} ~ ${fmtWon(record.maxPriceKrw)}`;
    const description = [record.treatmentName, record.regionName].filter(Boolean).join(" · ");
    const quotes = [...record.quotes].sort((a, b) => b.confirmedOn.localeCompare(a.confirmedOn) || b.id - a.id);
    const editor = state.quoteEditor?.key === record.key ? state.quoteEditor : null;
    const quoteRows = quotes.map((quote) => `
      <li class="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 py-2">
        <div>
          <p class="text-sm font-semibold text-slate-900">${fmtWon(quote.amountKrw)}</p>
          <p class="text-xs text-slate-600">${escapeHtml(quote.confirmedOn)} · ${quote.unit === "single" ? "1회" : "묶음 총액"}</p>
        </div>
        <div class="flex flex-wrap gap-2">
          <button type="button" data-saved-action="edit-quote" data-quote-id="${quote.id}" class="min-h-[36px] px-2 text-xs font-semibold text-teal-800">견적 수정</button>
          <button type="button" data-saved-action="remove-quote" data-quote-id="${quote.id}" class="min-h-[36px] px-2 text-xs text-slate-600">견적 삭제</button>
        </div>
      </li>`).join("");
    return `
      <article data-saved-record-key="${escapeHtml(record.key)}" class="rounded-xl border border-slate-200 p-3">
        <h3 class="text-sm font-bold text-slate-900">${escapeHtml(record.hospitalName)}</h3>
        <p class="mt-0.5 text-xs text-slate-600">${escapeHtml(description)}</p>
        <p class="mt-1 text-xs text-slate-700">저장 당시 공시가 <strong>${escapeHtml(range)}</strong></p>
        <div class="my-2 flex flex-wrap gap-2">
          <button type="button" data-saved-action="new-quote" class="min-h-[36px] rounded-lg bg-teal-50 px-3 text-xs font-semibold text-teal-800">견적 기록</button>
          <button type="button" data-saved-action="remove-hospital" class="min-h-[36px] px-2 text-xs text-slate-600">관심 해제</button>
        </div>
        ${quoteRows ? `<ul aria-label="문의 견적" class="space-y-1">${quoteRows}</ul>` : ""}
        ${editor ? renderQuoteEditor(quotes.find(({ id }) => id === editor.quoteId)) : ""}
      </article>`;
  }).join("");
}

function refreshSavedHospitals() {
  try {
    state.savedHospitals = loadSavedHospitals(window.localStorage);
  } catch {
    setSavedHospitalsStatus("이 브라우저에서 저장한 관심 병원 기록을 읽을 수 없습니다.");
  }
  if (!state.quoteEditor) renderSavedHospitals();
}

async function changeSavedHospitals(change) {
  const apply = () => {
    state.savedHospitals = change(window.localStorage);
  };
  try {
    if (navigator.locks?.request) {
      await navigator.locks.request(SAVED_HOSPITALS_KEY, apply);
    } else {
      apply();
    }
    return true;
  } catch (error) {
    const message = error.name === "Error"
      ? error.message
      : "이 브라우저에서 관심 병원 변경을 저장할 수 없습니다.";
    setSavedHospitalsStatus(message);
    showToast(message, "error");
    return false;
  }
}

async function saveHospitalFromResults(hospitalId) {
  if (!state.lastData) return;
  const { benchmark, hospitals, location } = state.lastData;
  const hospital = hospitals.find((entry) => entry.ykiho === hospitalId);
  if (!hospital || !benchmark?.npay_cd) return;
  const key = savedHospitalKey(hospitalId, benchmark.npay_cd);
  if (state.savedHospitals.some((record) => record.key === key)) {
    document.getElementById("savedHospitalsTitle").focus();
    return;
  }

  const saved = await changeSavedHospitals((storage) => saveHospital(storage, {
    hospitalId,
    hospitalName: hospital.yadm_nm,
    treatmentCode: benchmark.npay_cd,
    treatmentName: benchmark.canonical_name,
    regionName: hospital.sggu_nm || location?.resolved_label || "",
    minPriceKrw: hospital.min_prc_krw,
    maxPriceKrw: hospital.max_prc_krw,
  }));
  if (!saved) return;
  if (!state.quoteEditor) renderSavedHospitals();
  renderHospitalList();
  [...document.querySelectorAll("[data-save-hospital]")]
    .find((button) => button.dataset.saveHospital === hospitalId)?.focus({ preventScroll: true });
  setSavedHospitalsStatus("관심 병원에 저장했습니다.");
}

async function handleSavedHospitalClick(event) {
  const button = event.target.closest("[data-saved-action]");
  if (!button) return;
  const { savedAction, quoteId } = button.dataset;
  if (savedAction === "cancel-quote") {
    state.quoteEditor = null;
    renderSavedHospitals();
    return;
  }

  const { savedRecordKey: key } = button.closest("[data-saved-record-key]").dataset;
  const record = state.savedHospitals.find((entry) => entry.key === key);
  if (!record) return;

  if (savedAction === "new-quote" || savedAction === "edit-quote") {
    state.quoteEditor = { key, quoteId: savedAction === "new-quote" ? null : Number(quoteId) };
    setSavedHospitalsStatus("");
    renderSavedHospitals();
    document.querySelector("[data-quote-form] [name=amountKrw]").focus();
  } else if (savedAction === "remove-hospital") {
    if (record.quotes.length && !window.confirm("관심 병원과 이 항목의 견적 기록을 삭제할까요?")) return;
    if (await changeSavedHospitals((storage) => removeSavedHospital(storage, key))) {
      state.quoteEditor = null;
      renderSavedHospitals();
      renderHospitalList();
      setSavedHospitalsStatus("관심 병원에서 삭제했습니다.");
    }
  } else if (savedAction === "remove-quote") {
    if (await changeSavedHospitals((storage) => removeQuote(storage, key, Number(quoteId)))) {
      state.quoteEditor = null;
      renderSavedHospitals();
      setSavedHospitalsStatus("견적을 삭제했습니다.");
    }
  }
}

async function handleSavedQuoteSubmit(event) {
  const form = event.target;
  if (!form.matches("[data-quote-form]")) return;
  event.preventDefault();
  const editor = state.quoteEditor;
  const submit = form.querySelector('[type="submit"]');
  if (!editor || submit.disabled) return;
  const values = new FormData(form);
  const quote = {
    amountKrw: form.elements.amountKrw.valueAsNumber,
    confirmedOn: values.get("confirmedOn"),
    unit: values.get("unit"),
  };
  submit.disabled = true;
  const saved = await changeSavedHospitals((storage) => saveQuote(storage, editor.key, quote, editor.quoteId));
  if (saved) {
    if (state.quoteEditor === editor) state.quoteEditor = null;
    renderSavedHospitals();
    setSavedHospitalsStatus("견적을 저장했습니다.");
  } else {
    submit.disabled = false;
  }
}

function renderHospitalList() {
  updateSortButtonStyles();
  const listEl = document.getElementById("hospitalList");
  const countEl = document.getElementById("visibleHospitalCount");
  const hospitals = getFilteredSortedHospitals();
  const total = state.lastData?.hospitals?.length || 0;
  countEl.textContent = `${hospitals.length} / ${total}곳`;

  if (!hospitals.length) {
    listEl.innerHTML = `
      <div class="rounded-xl border border-dashed border-slate-300 p-6 text-center text-xs text-slate-600">
        선택한 필터 조건에 맞는 병원이 없습니다. 필터 체크를 해제해 전체 추천 병원을 확인해 보세요.
      </div>`;
    return;
  }

  listEl.innerHTML = hospitals
    .map((h) => {
      const isSelected = h.ykiho === state.selectedHospitalYkiho;
      const isCompared = state.compareSet.has(h.ykiho);
      const treatmentCode = state.lastData.benchmark?.npay_cd;
      const savedKey = savedHospitalKey(h.ykiho, treatmentCode);
      const isSaved = state.savedHospitals.some((record) => record.key === savedKey);
      const savingTag =
        h.saving_vs_reference_krw > 0
          ? `<span class="text-xs font-bold text-emerald-800 bg-emerald-50 px-2 py-0.5 rounded-md border border-emerald-200 tabular">평균 대비 -${h.saving_vs_reference_pct}% (${escapeHtml(fmtWon(h.saving_vs_reference_krw))} 절감)</span>`
          : `<span class="text-xs font-medium text-slate-600 bg-slate-100 px-2 py-0.5 rounded-md tabular">기준가 대비 ${h.saving_vs_reference_pct > 0 ? "-" : "+"}${Math.abs(h.saving_vs_reference_pct)}%</span>`;

      const badges = (h.quality_badges || [])
        .map(
          (b) =>
            `<span class="text-[11px] font-medium px-2 py-0.5 rounded-md bg-slate-100 text-slate-700">${escapeHtml(b)}</span>`
        )
        .join("");

      const distText = h.distance_m ? ` · 약 ${(h.distance_m / 1000).toFixed(1)}km` : "";
      const mapSearchUrl = `https://map.naver.com/v5/search/${encodeURIComponent(`${h.yadm_nm} ${h.sggu_nm || ""}`)}`;

      const hoursParts = [];
      if (h.weekday_hours) hoursParts.push(`평일 ${h.weekday_hours}`);
      if (h.saturday_hours) hoursParts.push(`토 ${h.saturday_hours}`);
      if (h.lunch_hours) hoursParts.push(`점심 ${h.lunch_hours}`);
      const hoursLine = hoursParts.join(" · ");

      return `
        <article data-ykiho="${escapeHtml(h.ykiho)}" aria-current="${isSelected}"
          class="hosp-card rounded-xl border border-slate-200 bg-white hover:border-teal-500 p-4 transition-colors cursor-pointer ${isSelected ? "hosp-card-active" : ""}">
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="w-6 h-6 rounded-full ${h.rank === 1 ? "bg-teal-700" : "bg-slate-800"} text-white text-xs font-extrabold flex items-center justify-center shrink-0 tabular">${h.rank}</span>
                <h4 class="font-extrabold text-slate-900 text-sm">${escapeHtml(h.yadm_nm)}</h4>
                <span class="text-[11px] text-slate-600">${escapeHtml(h.cl_cd_nm)}${escapeHtml(distText)}</span>
                ${isSelected ? '<span class="text-[10px] font-bold px-1.5 py-0.5 rounded bg-teal-700 text-white">선택됨</span>' : ""}
              </div>
              <p class="text-xs text-slate-600 mt-1">${escapeHtml(h.addr || h.sggu_nm)} ${h.telno ? `· ${escapeHtml(h.telno)}` : ""}</p>
            </div>
            <div class="text-right shrink-0">
              <div class="text-base font-extrabold text-teal-800 tabular">${escapeHtml(fmtWon(h.min_prc_krw))}</div>
              <div class="text-[11px] text-slate-500 tabular">최고 ${escapeHtml(fmtWon(h.max_prc_krw))} · 점수 ${h.value_score}</div>
            </div>
          </div>

          ${
            hoursLine || h.transit_summary
              ? `<div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-700 bg-slate-50/90 border border-slate-100 rounded-lg px-2.5 py-1.5">
                  ${hoursLine ? `<span class="inline-flex items-center gap-1 tabular"><i data-lucide="clock" class="w-3.5 h-3.5 text-teal-700 shrink-0" aria-hidden="true"></i><span>${escapeHtml(hoursLine)}</span></span>` : ""}
                  ${h.transit_summary ? `<span class="inline-flex items-center gap-1"><i data-lucide="train-front" class="w-3.5 h-3.5 text-blue-700 shrink-0" aria-hidden="true"></i><span>${escapeHtml(h.transit_summary)}</span></span>` : ""}
                  ${h.parking_fee_note ? `<span class="inline-flex items-center gap-1 text-slate-600"><i data-lucide="car" class="w-3.5 h-3.5 text-slate-500 shrink-0" aria-hidden="true"></i><span>${escapeHtml(h.parking_fee_note)}</span></span>` : ""}
                </div>`
              : ""
          }

          <div class="mt-2.5 flex flex-wrap items-center gap-1.5">${savingTag}${badges}</div>

          <!-- Action Bar -->
          <div class="mt-3 pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              ${treatmentCode ? `<button type="button" data-save-hospital="${escapeHtml(h.ykiho)}" aria-controls="savedHospitalsList"
                class="action-stop min-h-[32px] rounded-lg border border-teal-200 bg-teal-50 px-2.5 text-xs font-semibold text-teal-800 hover:bg-teal-100">
                ${isSaved ? "저장됨 · 견적 보기" : "관심 저장"}
              </button>` : ""}
              ${
                h.telno
                  ? `<a href="tel:${escapeHtml(h.telno.replace(/[^0-9-]/g, ""))}" class="action-stop inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-800 text-[11px] font-semibold transition-colors">
                      <i data-lucide="phone" class="w-3.5 h-3.5 text-teal-700" aria-hidden="true"></i><span>전화</span>
                    </a>`
                  : ""
              }
              <button type="button" data-copy-script="${escapeHtml(h.ykiho)}"
                class="action-stop copy-script-btn inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-100 hover:bg-teal-50 hover:text-teal-900 text-slate-800 text-[11px] font-semibold cursor-pointer transition-colors">
                <i data-lucide="message-square-quote" class="w-3.5 h-3.5 text-teal-700" aria-hidden="true"></i><span>문의 대본 복사</span>
              </button>
              <a href="${mapSearchUrl}" target="_blank" rel="noopener"
                class="action-stop inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-800 text-[11px] font-semibold transition-colors">
                <i data-lucide="navigation" class="w-3.5 h-3.5 text-blue-700" aria-hidden="true"></i><span>네이버 길찾기</span>
              </a>
              <button type="button" data-add-bundle="${escapeHtml(h.ykiho)}"
                class="action-stop add-bundle-btn inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-950 border border-amber-200 text-[11px] font-bold cursor-pointer transition-colors">
                <i data-lucide="package-plus" class="w-3.5 h-3.5 text-amber-700" aria-hidden="true"></i><span>패키지 담기</span>
              </button>
            </div>
            <label class="action-stop inline-flex items-center gap-1.5 text-[11px] font-semibold text-slate-700 cursor-pointer select-none px-2 py-1 rounded-lg hover:bg-slate-100">
              <input type="checkbox" class="compare-cb w-4 h-4 rounded border-slate-300 text-teal-700 cursor-pointer" data-ykiho="${escapeHtml(h.ykiho)}" ${isCompared ? "checked" : ""} />
              <span>비교 담기</span>
            </label>
          </div>
        </article>`;
    })
    .join("");

  bindHospitalListEvents();
  refreshIcons();
}

function bindHospitalListEvents() {
  document.querySelectorAll(".action-stop").forEach((el) => {
    el.addEventListener("click", (e) => e.stopPropagation());
  });

  document.querySelectorAll(".hosp-card").forEach((card) => {
    card.addEventListener("click", () => {
      selectHospital(card.dataset.ykiho, { scrollCard: false, panMap: true });
    });
  });

  document.querySelectorAll("[data-save-hospital]").forEach((button) => {
    button.addEventListener("click", () => saveHospitalFromResults(button.dataset.saveHospital));
  });

  document.querySelectorAll(".copy-script-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const hosp = (state.lastData?.hospitals || []).find((h) => h.ykiho === btn.dataset.copyScript);
      if (!hosp) return;
      const script = buildPhoneScript(hosp);
      try {
        await navigator.clipboard.writeText(script);
        showToast(`${hosp.yadm_nm} 전화 문의 대본이 복사되었습니다.`);
      } catch {
        showToast("클립보드 복사를 지원하지 않는 환경입니다.", "error");
      }
    });
  });

  document.querySelectorAll(".add-bundle-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const hosp = (state.lastData?.hospitals || []).find((h) => h.ykiho === btn.dataset.addBundle);
      if (!hosp) return;
      if (state.bundleItems.length >= 12) {
        showToast("묶음 패키지는 최대 12개 항목까지 담을 수 있습니다.", "info");
        return;
      }
      const cost = resolveHospitalSimPrice(hosp, state.lastData?.benchmark, state.priceBasis);
      const itemLabel = state.lastData?.benchmark?.canonical_name || "비급여 항목";
      const sessions = Math.max(1, Number(document.getElementById("sessionCount").value || 1));
      state.bundleItems.push({
        name: `${itemLabel.split("(")[0].trim()} · ${hosp.yadm_nm}`,
        unit_cost_krw: Math.max(1000, cost),
        session_count: sessions,
        visit_type: "outpatient",
      });
      renderBundleItemRows();
      runBundleOptimization();
      showToast(`'${hosp.yadm_nm}' (${fmtWon(cost)} × ${sessions}회)을 패키지에 담았습니다.`);
      document.getElementById("bundleWorkbenchCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  });

  document.querySelectorAll(".compare-cb").forEach((cb) => {
    cb.addEventListener("change", () => {
      const ykiho = cb.dataset.ykiho;
      if (cb.checked) {
        if (state.compareSet.size >= 3) {
          cb.checked = false;
          showToast("병원 비교는 최대 3곳까지 선택할 수 있습니다.", "info");
          return;
        }
        state.compareSet.add(ykiho);
      } else {
        state.compareSet.delete(ykiho);
      }
      updateCompareBar();
    });
  });
}

function updateCompareBar() {
  const bar = document.getElementById("compareBar");
  const txt = document.getElementById("compareBarText");
  if (state.compareSet.size >= 2) {
    txt.textContent = `${state.compareSet.size}개 병원 선택됨 (최대 3곳)`;
    bar.classList.remove("hidden");
  } else {
    bar.classList.add("hidden");
  }
}

function closeCompareModal() {
  state.compareRequest?.abort();
  state.compareRequest = null;
  document.getElementById("compareModal").classList.add("hidden");
}

async function openCompareModal() {
  const selected = (state.lastData?.hospitals || []).filter((h) => state.compareSet.has(h.ykiho));
  if (selected.length < 2) return;

  const modal = document.getElementById("compareModal");
  const body = document.getElementById("compareModalBody");
  const options = readInsuranceOptions();
  state.compareRequest?.abort();
  const request = new AbortController();
  state.compareRequest = request;
  modal.classList.remove("hidden");

  let sims = [];
  if (options) {
    body.innerHTML = '<p class="py-8 text-center text-sm text-slate-600" role="status">병원별 실손 예상액을 계산 중입니다.</p>';
    sims = await Promise.all(selected.map((h) => fetchHospitalSimulation(
      h, state.lastData.benchmark, state.priceBasis, options, request.signal,
    ).catch(() => null)));
  }
  if (request.signal.aborted) return;
  state.compareRequest = null;

  const rows = [
    { label: "종별 · 위치", fn: (h) => `${escapeHtml(h.cl_cd_nm)} · ${escapeHtml(h.sggu_nm)}` },
    { label: "공시 최저~최고가", fn: (h) => `<strong class="text-teal-800 tabular">${escapeHtml(fmtWon(h.min_prc_krw))}</strong> ~ ${escapeHtml(fmtWon(h.max_prc_krw))}` },
    { label: "평균 대비 절감", fn: (h) => h.saving_vs_reference_krw > 0 ? `<span class="text-emerald-800 font-bold tabular">-${h.saving_vs_reference_pct}% (${escapeHtml(fmtWon(h.saving_vs_reference_krw))})</span>` : `<span class="text-slate-600 tabular">${h.saving_vs_reference_pct > 0 ? "-" : "+"}${Math.abs(h.saving_vs_reference_pct)}%</span>` },
    { label: "종합 가치 점수", fn: (h) => `<strong class="tabular">${h.value_score} / 100</strong>` },
    { label: "연관과 전문의", fn: (h) => `<span class="tabular">${h.target_dept_specialists}명 (전체 ${h.total_specialists}명)</span>` },
    { label: "필수 장비 보유", fn: (h) => h.has_required_equipment === true ? '<span class="text-emerald-800 font-bold">보유 확인</span>' : h.has_required_equipment === false ? "미등록" : "해당 없음" },
    { label: "심평원 적정성 1등급", fn: (h) => `<span class="tabular font-semibold">${h.grade1_count}개 항목</span>` },
    { label: "진료시간 (평일·토)", fn: (h) => `${h.weekday_hours ? `평일 ${escapeHtml(h.weekday_hours)}` : "-"}${h.saturday_hours ? `<br><span class="text-blue-800 font-semibold">토 ${escapeHtml(h.saturday_hours)}</span>` : ""}${h.night_hours_note ? `<br><span class="text-teal-800 font-semibold">${escapeHtml(h.night_hours_note)}</span>` : ""}` },
    { label: "대중교통 · 주차", fn: (h) => `${h.transit_summary ? `${escapeHtml(h.transit_summary)}<br>` : ""}${h.parking_qty ? `주차 ${h.parking_qty}대` : "주차 정보 없음"}${h.distance_m ? ` · 약 ${(h.distance_m / 1000).toFixed(1)}km` : ""}` },
  ];
  if (options) {
    rows.push({
      label: "실손 판정 · 순손익",
      fn: (_h, i) => {
        const s = sims[i];
        if (!s) return "계산 결과를 불러오지 못했습니다.";
        const cls = s.decision === "SKIP_CLAIM" ? "text-rose-700" : s.decision === "EXEMPT_CLAIM" ? "text-blue-700" : "text-emerald-700";
        return `<div class="font-extrabold ${cls} tabular">${escapeHtml(s.decision)}</div><div class="text-xs font-bold tabular mt-0.5">순손익 ${escapeHtml(fmtSignedWon(s.net_benefit_krw))}</div>`;
      },
    });
  }

  body.innerHTML = `
    <div class="overflow-x-auto">
      <table class="w-full text-xs border-collapse">
        <thead>
          <tr class="border-b-2 border-slate-200 bg-slate-50">
            <th class="text-left p-3 font-bold text-slate-700 w-36">비교 항목</th>
            ${selected.map((h) => `<th class="text-left p-3 font-extrabold text-slate-900">${h.rank}위 · ${escapeHtml(h.yadm_nm)}</th>`).join("")}
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-200">
          ${rows
            .map(
              (row) => `
              <tr>
                <th class="text-left p-3 font-bold text-slate-700 bg-slate-50/70">${escapeHtml(row.label)}</th>
                ${selected.map((h, i) => `<td class="p-3 text-slate-800 align-top">${row.fn(h, i)}</td>`).join("")}
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>`;
  refreshIcons();
}

function renderChecklist(data, sim) {
  const el = document.getElementById("checklistCard");
  const docs = sim?.required_documents || [];
  const preVisit = data?.pre_visit_checklist || [];
  const allRows = [
    ...docs.map((text, idx) => ({ id: `doc_${idx}_${text.slice(0, 10)}`, tag: "필수 서류", text })),
    ...preVisit.map((text, idx) => ({ id: `pre_${idx}_${text.slice(0, 10)}`, tag: "사전 확인", text })),
  ];

  el.innerHTML = `
    <div class="flex items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <i data-lucide="clipboard-check" class="w-4 h-4 text-teal-700" aria-hidden="true"></i>
        <h3 class="text-sm font-extrabold text-slate-900">진료 전 확인 · 실손 청구 서류 체크리스트</h3>
      </div>
      <span class="text-[11px] text-slate-500">체크 상태 자동 저장</span>
    </div>
    <ul class="space-y-1.5">
      ${allRows
        .map((r) => {
          const checked = state.checkedItems.has(r.id);
          return `
            <li>
              <label class="flex items-start gap-2.5 p-2 rounded-xl hover:bg-slate-50 cursor-pointer text-xs text-slate-800">
                <input type="checkbox" data-chk-id="${escapeHtml(r.id)}" class="chk-item mt-0.5 w-4 h-4 rounded border-slate-300 text-teal-700 cursor-pointer" ${checked ? "checked" : ""} />
                <span class="${checked ? "line-through text-slate-400" : ""}">
                  <strong class="${r.tag === "필수 서류" ? "text-teal-800" : "text-slate-700"}">[${escapeHtml(r.tag)}]</strong> ${escapeHtml(r.text)}
                </span>
              </label>
            </li>`;
        })
        .join("")}
    </ul>
    <p class="pt-3 border-t border-slate-200 text-[11px] text-slate-500 leading-relaxed">${escapeHtml(data?.disclaimer || "")}</p>
  `;

  el.querySelectorAll(".chk-item").forEach((cb) => {
    cb.addEventListener("change", () => {
      const id = cb.dataset.chkId;
      if (cb.checked) state.checkedItems.add(id);
      else state.checkedItems.delete(id);
      saveCheckedItems();
      renderChecklist(data, sim);
    });
  });
  refreshIcons();
}

function renderTraceDrawer(data) {
  document.getElementById("traceMeta").textContent =
    `출처 ${(data.data_sources || []).length}종 · audit_hash: ${data.audit_hash || "-"}`;
  document.getElementById("traceJson").textContent = JSON.stringify(data, null, 2);
}

function renderAllResults(data, elapsedMs) {
  state.lastData = data;
  state.lastElapsedMs = elapsedMs;
  state.compareSet.clear();
  updateCompareBar();
  state.priceBasis = "auto";
  state.selectedHospitalYkiho = data.hospitals?.[0]?.ykiho || null;
  state.currentSilson = data.silson_simulation || null;

  document.getElementById("resultContainer").classList.remove("hidden");
  document.getElementById("exportPngBtn").disabled = false;
  document.getElementById("auditBadge").textContent = data.audit_hash ? `audit_hash: ${data.audit_hash}` : "";

  renderSummaryCard(data, elapsedMs);
  renderSilsonCard(state.currentSilson, getSelectedHospital());
  renderHospitalList();
  renderChecklist(data, state.currentSilson);
  renderTraceDrawer(data);
  renderMap(data);
  refreshIcons();
}

// ==================== 6. Presets, Form Submit & PNG Export ====================

function applyPreset(key) {
  setFormError("");
  if (key === "pangyo_mri") {
    document.getElementById("locationQuery").value = "판교역";
    document.getElementById("treatmentQuery").value = "허리 MRI";
    document.getElementById("silsonGen").value = "4";
    document.getElementById("sessionCount").value = "1";
    document.getElementById("monthlyPrem").value = "30000";
    document.getElementById("ytdPayout").value = "850000";
    document.getElementById("isExempt").checked = false;
  } else if (key === "gangnam_dosu_split") {
    document.getElementById("locationQuery").value = "강남역";
    document.getElementById("treatmentQuery").value = "도수치료";
    document.getElementById("silsonGen").value = "4";
    document.getElementById("sessionCount").value = "5";
    document.getElementById("monthlyPrem").value = "30000";
    document.getElementById("ytdPayout").value = "700000";
    document.getElementById("isExempt").checked = false;
  } else if (key === "gangnam_dosu") {
    document.getElementById("locationQuery").value = "강남역";
    document.getElementById("treatmentQuery").value = "도수치료";
    document.getElementById("silsonGen").value = "4";
    document.getElementById("sessionCount").value = "1";
    document.getElementById("monthlyPrem").value = "20000";
    document.getElementById("ytdPayout").value = "100000";
    document.getElementById("isExempt").checked = false;
  } else if (key === "mapo_shingles") {
    document.getElementById("locationQuery").value = "서울 마포구";
    document.getElementById("treatmentQuery").value = "대상포진";
    document.getElementById("silsonGen").value = "4";
    document.getElementById("sessionCount").value = "1";
    document.getElementById("monthlyPrem").value = "25000";
    document.getElementById("ytdPayout").value = "950000";
    document.getElementById("isExempt").checked = true;
  }
  document.getElementById("includeInsurance").checked = true;
  updateInsuranceFields();
  closeAutocomplete();
  document.getElementById("precheckForm").requestSubmit();
}

async function handlePrecheckSubmit(e) {
  e.preventDefault();
  setFormError("");
  closeAutocomplete();

  const loc = document.getElementById("locationQuery").value.trim();
  const treat = document.getElementById("treatmentQuery").value.trim();
  if (!loc || !treat) {
    setFormError("방문 지역(예: 판교역)과 비급여 진료 항목(예: 허리 MRI)을 모두 입력해 주세요.");
    return;
  }

  const options = readInsuranceOptions();
  const { generation = null, ...insuranceFields } = options ?? {};
  setInsuranceHint(document.getElementById("includeInsurance").checked && !options
    ? "병원비를 먼저 조회합니다. 실손 계산에 사용할 조건을 입력해 주세요."
    : "");
  state.precheckRequest?.abort();
  const request = new AbortController();
  state.precheckRequest = request;
  clearSilsonResult();
  closeCompareModal();
  updateInsuranceFields();

  const submitBtn = document.getElementById("submitBtn");
  const submitLabel = document.getElementById("submitBtnLabel");
  submitBtn.disabled = true;
  submitLabel.textContent = "병원비 조회 중…";
  document.getElementById("loadingBox").classList.remove("hidden");
  document.getElementById("resultContainer").classList.add("hidden");

  const t0 = performance.now();
  try {
    const body = {
      location_query: loc,
      treatment_query: treat,
      silson_generation: generation,
      ...insuranceFields,
      top_k: 5,
    };
    const resp = await fetch("/api/v1/precheck", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: request.signal,
    });
    if (!resp.ok) {
      throw new Error(`서버 응답 오류 (HTTP ${resp.status})`);
    }
    const data = await resp.json();
    if (!request.signal.aborted) {
      if (JSON.stringify(options) !== JSON.stringify(readInsuranceOptions())) {
        data.silson_simulation = null;
      }
      renderAllResults(data, performance.now() - t0);
    }
  } catch (err) {
    if (!request.signal.aborted) {
      setFormError(`병원비를 조회하지 못했습니다. 잠시 후 다시 시도해 주세요. (${err.message})`);
    }
  } finally {
    if (state.precheckRequest === request) {
      state.precheckRequest = null;
      submitBtn.disabled = false;
      submitLabel.textContent = "병원비 검색";
      document.getElementById("loadingBox").classList.add("hidden");
      updateInsuranceFields();
    }
  }
}

async function handleExportPng() {
  const node = document.getElementById("shareCaptureArea");
  if (!node || !window.htmlToImage) {
    showToast("이미지 저장 라이브러리를 불러오지 못했습니다.", "error");
    return;
  }
  try {
    const dataUrl = await window.htmlToImage.toPng(node, {
      backgroundColor: "#f6f8fa",
      pixelRatio: 2,
    });
    const a = document.createElement("a");
    const itemName = (state.lastData?.benchmark?.canonical_name || "결과").replace(/[^a-zA-Z0-9가-힣_-]/g, "_");
    a.download = `병원비패스_${itemName}.png`;
    a.href = dataUrl;
    a.click();
    showToast("결과 요약 카드가 PNG 이미지로 저장되었습니다.");
  } catch {
    showToast("이미지 생성 중 오류가 발생했습니다.", "error");
  }
}

// ==================== 6B. Multi-Item Bundle Optimizer ====================

function renderBundleItemRows() {
  const wrap = document.getElementById("bundleItemsList");
  const summaryEl = document.getElementById("bundleTotalSummary");
  if (!wrap) return;

  const totalCost = state.bundleItems.reduce(
    (acc, it) => acc + Number(it.unit_cost_krw || 0) * Number(it.session_count || 1),
    0
  );
  const totalSessions = state.bundleItems.reduce((acc, it) => acc + Number(it.session_count || 1), 0);
  if (summaryEl) {
    summaryEl.textContent = `패키지 ${state.bundleItems.length}개 항목 · 총 ${totalSessions}회 · 합계 ${fmtWon(totalCost)}`;
  }

  wrap.innerHTML = state.bundleItems
    .map(
      (it, idx) => `
      <div class="grid grid-cols-12 gap-2 items-center bg-slate-50/70 border border-slate-200 rounded-xl p-2">
        <div class="col-span-5 sm:col-span-5">
          <input type="text" aria-label="패키지 항목명 ${idx + 1}" data-b-idx="${idx}" data-b-field="name"
            value="${escapeHtml(it.name)}" placeholder="항목명 (예: 허리 MRI)"
            class="bundle-field w-full min-h-[36px] rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-900" />
        </div>
        <div class="col-span-4 sm:col-span-4">
          <input type="number" aria-label="1회 진료비 ${idx + 1}" data-b-idx="${idx}" data-b-field="unit_cost_krw"
            value="${Number(it.unit_cost_krw)}" min="1000" step="10000"
            class="bundle-field w-full min-h-[36px] rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs tabular text-slate-900" />
        </div>
        <div class="col-span-2 sm:col-span-2">
          <input type="number" aria-label="횟수 ${idx + 1}" data-b-idx="${idx}" data-b-field="session_count"
            value="${Number(it.session_count)}" min="1" max="30" step="1"
            class="bundle-field w-full min-h-[36px] rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs tabular text-slate-900" />
        </div>
        <div class="col-span-1 flex justify-end">
          <button type="button" data-b-del="${idx}" aria-label="항목 삭제" ${state.bundleItems.length <= 1 ? "disabled" : ""}
            class="bundle-del-btn p-1.5 rounded-lg text-slate-500 hover:text-rose-700 hover:bg-rose-50 cursor-pointer disabled:opacity-30 disabled:cursor-not-allowed">
            <i data-lucide="trash-2" class="w-4 h-4" aria-hidden="true"></i>
          </button>
        </div>
      </div>`
    )
    .join("");

  wrap.querySelectorAll(".bundle-field").forEach((inp) => {
    inp.addEventListener("change", () => {
      const idx = Number(inp.dataset.bIdx);
      const field = inp.dataset.bField;
      if (!state.bundleItems[idx]) return;
      if (field === "name") {
        state.bundleItems[idx].name = inp.value.trim() || `항목 ${idx + 1}`;
      } else if (field === "unit_cost_krw") {
        state.bundleItems[idx].unit_cost_krw = Math.max(1000, Number(inp.value || 10000));
      } else if (field === "session_count") {
        state.bundleItems[idx].session_count = Math.max(1, Math.min(30, Number(inp.value || 1)));
      }
      renderBundleItemRows();
    });
  });

  wrap.querySelectorAll(".bundle-del-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (state.bundleItems.length <= 1) return;
      state.bundleItems.splice(Number(btn.dataset.bDel), 1);
      renderBundleItemRows();
      runBundleOptimization();
    });
  });

  refreshIcons();
}

function applyBundlePreset(key) {
  if (key === "spine_pkg") {
    state.bundleItems = [
      { name: "허리 MRI (일반)", unit_cost_krw: 450000, session_count: 1, visit_type: "outpatient" },
      { name: "도수치료", unit_cost_krw: 100000, session_count: 3, visit_type: "outpatient" },
      { name: "체외충격파", unit_cost_krw: 80000, session_count: 2, visit_type: "outpatient" },
    ];
    document.getElementById("bundleGen").value = "4";
    document.getElementById("bundlePrem").value = "30000";
    document.getElementById("bundleYtd").value = "550000";
    document.getElementById("bundleExempt").checked = false;
  } else if (key === "knee_pkg") {
    state.bundleItems = [
      { name: "무릎 MRI (일반)", unit_cost_krw: 450000, session_count: 1, visit_type: "outpatient" },
      { name: "도수치료", unit_cost_krw: 100000, session_count: 5, visit_type: "outpatient" },
      { name: "관절강내 주사", unit_cost_krw: 150000, session_count: 2, visit_type: "outpatient" },
    ];
    document.getElementById("bundleGen").value = "4";
    document.getElementById("bundlePrem").value = "35000";
    document.getElementById("bundleYtd").value = "450000";
    document.getElementById("bundleExempt").checked = false;
  }
  renderBundleItemRows();
  runBundleOptimization();
}

function renderBundleCompareChart(res) {
  const canvas = document.getElementById("bundleCompareChart");
  if (!canvas || typeof window.Chart === "undefined") return;
  if (state.bundleChart) {
    state.bundleChart.destroy();
    state.bundleChart = null;
  }
  state.bundleChart = new window.Chart(canvas.getContext("2d"), {
    type: "bar",
    data: {
      labels: ["전액 청구 시", "MediPass 최적 선별청구"],
      datasets: [
        {
          label: "예상 실수령액",
          data: [res.full_claim_payout_krw, res.optimal_payout_krw],
          backgroundColor: "#94a3b8",
          borderRadius: 6,
        },
        {
          label: "내년 추가 보험료(할증)",
          data: [res.full_claim_extra_premium_krw, res.optimal_extra_premium_krw],
          backgroundColor: "#e11d48",
          borderRadius: 6,
        },
        {
          label: "최종 순이익",
          data: [res.full_claim_net_benefit_krw, res.optimal_net_benefit_krw],
          backgroundColor: "#0f766e",
          borderRadius: 6,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 220 },
      plugins: {
        legend: {
          position: "bottom",
          labels: { boxWidth: 10, font: { size: 11, family: "Pretendard" }, color: "#334155" },
        },
        tooltip: {
          callbacks: { label: (ctx) => `${ctx.dataset.label}: ${fmtWon(ctx.raw)}` },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: { size: 11, weight: "bold", family: "Pretendard" }, color: "#0f172a" } },
        y: {
          grid: { color: "rgba(148,163,184,0.18)" },
          ticks: {
            font: { size: 10 },
            color: "#475569",
            callback: (v) => `${Math.round(Number(v) / 10000)}만`,
          },
        },
      },
    },
  });
}

function renderBundleResult(res) {
  state.lastBundleResult = res;
  const box = document.getElementById("bundleResultBox");
  if (!box) return;
  box.classList.remove("hidden");

  const hasGain = res.gain_vs_full_claim_krw > 0;
  const bannerCls = hasGain
    ? "bg-emerald-50 border-emerald-300 text-emerald-950"
    : res.strategy_code === "SKIP_ALL_CLAIM"
      ? "bg-rose-50 border-rose-300 text-rose-950"
      : "bg-slate-50 border-slate-300 text-slate-900";

  box.innerHTML = `
    <div class="rounded-xl border p-3.5 space-y-2 ${bannerCls}">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs font-extrabold px-2 py-0.5 rounded-full bg-white/90 border border-black/10">${escapeHtml(res.strategy_code)}</span>
        ${
          hasGain
            ? `<span class="text-xs font-black px-2.5 py-0.5 rounded-full bg-teal-700 text-white tabular">전액 청구 대비 +${escapeHtml(fmtWon(res.gain_vs_full_claim_krw))} 절약</span>`
            : `<span class="text-[11px] font-mono opacity-80">audit: ${escapeHtml(res.audit_hash)}</span>`
        }
      </div>
      <p class="text-sm font-extrabold leading-snug">${escapeHtml(res.headline)}</p>
      <p class="text-xs opacity-90 leading-relaxed">${escapeHtml(res.advice)}</p>
    </div>

    <!-- Before vs After Summary -->
    <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
      <div class="rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-1 text-xs">
        <div class="font-bold text-slate-600">전액 청구 시 (${escapeHtml(res.full_claim_tier_after?.tier_name || "기존")})</div>
        <div class="flex justify-between tabular"><span>실수령액</span><strong>${escapeHtml(fmtWon(res.full_claim_payout_krw))}</strong></div>
        <div class="flex justify-between tabular text-rose-700"><span>내년 추가 할증</span><strong>+${escapeHtml(fmtWon(res.full_claim_extra_premium_krw))}</strong></div>
        <div class="flex justify-between tabular pt-1 border-t border-slate-200 font-extrabold text-slate-900">
          <span>최종 순이익</span><span>${escapeHtml(fmtSignedWon(res.full_claim_net_benefit_krw))}</span>
        </div>
      </div>
      <div class="rounded-xl border border-teal-300 bg-teal-50/70 p-3 space-y-1 text-xs">
        <div class="font-extrabold text-teal-900">MediPass 최적 전략 (${escapeHtml(res.optimal_tier_after?.tier_name || "유지")})</div>
        <div class="flex justify-between tabular"><span>선별 실수령액</span><strong>${escapeHtml(fmtWon(res.optimal_payout_krw))}</strong></div>
        <div class="flex justify-between tabular text-teal-800"><span>내년 추가 할증</span><strong>+${escapeHtml(fmtWon(res.optimal_extra_premium_krw))}</strong></div>
        <div class="flex justify-between tabular pt-1 border-t border-teal-200 font-black text-teal-950">
          <span>최종 순이익</span><span>${escapeHtml(fmtSignedWon(res.optimal_net_benefit_krw))}</span>
        </div>
      </div>
    </div>

    <div class="h-40 w-full"><canvas id="bundleCompareChart" aria-label="전액 청구 대 최적 선별청구 비교 차트"></canvas></div>

    <!-- Item-by-Item Allocation Table -->
    <div class="overflow-x-auto">
      <table class="w-full text-xs border-collapse">
        <thead>
          <tr class="bg-slate-100 text-slate-700 border-b border-slate-200">
            <th class="text-left p-2 font-bold">진료 항목</th>
            <th class="text-right p-2 font-bold">1회 비용</th>
            <th class="text-center p-2 font-bold">실손 청구</th>
            <th class="text-center p-2 font-bold">자비 부담</th>
            <th class="text-right p-2 font-bold">예상 실수령</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">
          ${res.allocations
            .map(
              (a) => `
              <tr>
                <td class="p-2 font-bold text-slate-900">${escapeHtml(a.name)}</td>
                <td class="p-2 text-right tabular text-slate-700">${escapeHtml(fmtWon(a.unit_cost_krw))}</td>
                <td class="p-2 text-center">
                  ${
                    a.claim_sessions > 0
                      ? `<span class="px-2 py-0.5 rounded-md bg-emerald-100 text-emerald-900 font-bold tabular">${a.claim_sessions}회 청구</span>`
                      : '<span class="text-slate-400">0회</span>'
                  }
                </td>
                <td class="p-2 text-center">
                  ${
                    a.self_pay_sessions > 0
                      ? `<span class="px-2 py-0.5 rounded-md bg-slate-200 text-slate-800 font-semibold tabular">${a.self_pay_sessions}회 자비</span>`
                      : '<span class="text-slate-400">0회</span>'
                  }
                </td>
                <td class="p-2 text-right font-extrabold text-teal-800 tabular">${escapeHtml(fmtWon(a.claimed_payout_krw))}</td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>

    <div class="flex items-center justify-between pt-1">
      <span class="text-[11px] font-mono text-slate-500">audit_hash: ${escapeHtml(res.audit_hash)}</span>
      <button type="button" id="copyBundlePlanBtn"
        class="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-800 text-xs font-bold cursor-pointer">
        <i data-lucide="copy" class="w-3.5 h-3.5 text-teal-700" aria-hidden="true"></i>
        <span>최적 청구 계획 복사</span>
      </button>
    </div>
  `;

  renderBundleCompareChart(res);
  document.getElementById("copyBundlePlanBtn")?.addEventListener("click", async () => {
    const lines = [
      `[병원비패스 복합 묶음 실손 최적화 결과]`,
      res.headline,
      `- 전액 청구 시 순이익: ${fmtSignedWon(res.full_claim_net_benefit_krw)} (할증 +${fmtWon(res.full_claim_extra_premium_krw)})`,
      `- 최적 선별청구 순이익: ${fmtSignedWon(res.optimal_net_benefit_krw)} (할증 +${fmtWon(res.optimal_extra_premium_krw)})`,
      ...res.allocations.map(
        (a) => `· ${a.name} (${fmtWon(a.unit_cost_krw)}): ${a.claim_sessions}회 실손 청구 / ${a.self_pay_sessions}회 자비 부담`
      ),
      `(audit_hash: ${res.audit_hash})`,
    ];
    try {
      await navigator.clipboard.writeText(lines.join("\n"));
      showToast("복합 묶음 최적 청구 계획이 복사되었습니다.");
    } catch {
      showToast("복사에 실패했습니다.", "error");
    }
  });
  refreshIcons();
}

async function runBundleOptimization() {
  if (!state.bundleItems.length) return;
  const payload = {
    items: state.bundleItems.map((it) => ({
      name: String(it.name || "비급여 항목").slice(0, 80),
      unit_cost_krw: Math.max(1, Number(it.unit_cost_krw || 10000)),
      session_count: Math.max(1, Math.min(30, Number(it.session_count || 1))),
      visit_type: it.visit_type || "outpatient",
    })),
    generation: Number(document.getElementById("bundleGen")?.value || 4),
    monthly_nonpayment_premium_krw: Number(document.getElementById("bundlePrem")?.value || 0),
    ytd_nonpayment_payout_krw: Number(document.getElementById("bundleYtd")?.value || 0),
    is_exempt_special_case: Boolean(document.getElementById("bundleExempt")?.checked),
  };
  try {
    const resp = await fetch("/api/v1/silson/optimize-bundle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderBundleResult(data);
  } catch (err) {
    showToast(`묶음 최적화 계산 오류: ${err.message || err}`, "error");
  }
}

// ==================== 6C. Hospital Quote Fairness Auditor ====================

function renderQuoteAuditResult(res) {
  const box = document.getElementById("quoteAuditResultBox");
  if (!box) return;
  box.classList.remove("hidden");

  if (res.status !== "OK") {
    box.innerHTML = `<div class="rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950 font-semibold">${escapeHtml(res.headline)}</div>`;
    return;
  }

  const grade = res.fairness_grade;
  const toneCls =
    grade === "EXTREME_OVERPRICE_ALERT" || grade === "OVERPRICED_WARNING"
      ? "bg-rose-50 border-rose-300 text-rose-950"
      : grade === "SLIGHTLY_HIGH"
        ? "bg-amber-50 border-amber-300 text-amber-950"
        : "bg-emerald-50 border-emerald-300 text-emerald-950";

  const minP = Math.min(res.local_min_krw || res.reference_price_krw, res.quoted_price_krw);
  const maxP = Math.max(res.local_max_krw || res.reference_price_krw, res.quoted_price_krw, minP + 1);
  const clampPct = (v) => Math.max(2, Math.min(98, Math.round(((v - minP) / (maxP - minP)) * 100)));
  const avgPos = clampPct(res.reference_price_krw || minP);
  const quotePos = clampPct(res.quoted_price_krw);
  const topRankPct = Math.max(0.1, Number((100 - (res.regional_percentile_pct || 0)).toFixed(1)));

  box.innerHTML = `
    <div class="rounded-xl border p-4 space-y-2 ${toneCls}">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs font-extrabold px-2.5 py-0.5 rounded-full bg-white/90 border border-black/10">${escapeHtml(res.fairness_label)}</span>
        ${
          res.potential_max_saving_krw > 0
            ? `<span class="text-xs font-black px-2.5 py-0.5 rounded-full bg-rose-700 text-white tabular">대안 이용 시 최대 ${escapeHtml(fmtWon(res.potential_max_saving_krw))} 절약</span>`
            : `<span class="text-xs font-bold px-2.5 py-0.5 rounded-full bg-emerald-700 text-white">합리적 견적</span>`
        }
      </div>
      <p class="text-sm font-extrabold leading-snug">${escapeHtml(res.headline)}</p>
      <div class="grid grid-cols-3 gap-2 pt-1 text-center bg-white/80 rounded-xl p-2.5 border border-black/5">
        <div>
          <div class="text-[11px] opacity-75">내 견적 금액</div>
          <div class="text-sm font-black tabular">${escapeHtml(fmtWon(res.quoted_price_krw))}</div>
        </div>
        <div>
          <div class="text-[11px] opacity-75">시·도 평균 대비</div>
          <div class="text-sm font-extrabold tabular">${res.diff_vs_reference_krw >= 0 ? "+" : ""}${res.diff_vs_reference_pct}% (${escapeHtml(fmtSignedWon(res.diff_vs_reference_krw))})</div>
        </div>
        <div>
          <div class="text-[11px] opacity-75">지역 내 가격 위치</div>
          <div class="text-sm font-extrabold tabular">상위 ${topRankPct}% (${res.cheaper_hospital_count}/${res.total_local_hospitals}곳이 더 저렴)</div>
        </div>
      </div>
    </div>

    <!-- Visual Regional Price Spectrum Bar -->
    <div class="bg-slate-50 border border-slate-200 rounded-xl p-3.5 space-y-2">
      <div class="flex items-center justify-between text-[11px] font-bold text-slate-700">
        <span>지역 공시 가격 스펙트럼</span>
        <span class="tabular text-slate-500">${escapeHtml(fmtWon(res.local_min_krw))} ~ ${escapeHtml(fmtWon(res.local_max_krw))}</span>
      </div>
      <div class="relative pt-6 pb-5">
        <div class="h-3 w-full rounded-full bg-gradient-to-r from-emerald-400 via-amber-300 to-rose-500"></div>
        <!-- Avg marker -->
        <div class="absolute top-0 -translate-x-1/2 flex flex-col items-center" style="left:${avgPos}%">
          <span class="text-[10px] font-bold text-slate-700 bg-white border border-slate-300 px-1.5 py-0.5 rounded whitespace-nowrap tabular">평균 ${Math.round(res.reference_price_krw / 10000)}만</span>
          <div class="w-0.5 h-3.5 bg-slate-700"></div>
        </div>
        <!-- Quoted price marker -->
        <div class="absolute bottom-0 -translate-x-1/2 flex flex-col items-center" style="left:${quotePos}%">
          <div class="w-0.5 h-3.5 bg-rose-700"></div>
          <span class="text-[10px] font-extrabold text-white bg-rose-700 px-1.5 py-0.5 rounded whitespace-nowrap tabular">내 견적 ${Math.round(res.quoted_price_krw / 10000)}만</span>
        </div>
      </div>
    </div>

    ${
      res.alternatives?.length
        ? `<div class="space-y-2">
            <div class="text-xs font-extrabold text-slate-900">더 합리적인 동일 지역 검증 대안 병원 (${res.alternatives.length}곳)</div>
            ${res.alternatives
              .map((alt) => {
                const saveAmt = Math.max(0, res.quoted_price_krw - alt.min_prc_krw);
                return `
                  <div class="rounded-xl border border-slate-200 bg-white p-3 flex flex-wrap items-center justify-between gap-2">
                    <div class="min-w-0 flex-1">
                      <div class="flex items-center gap-1.5 flex-wrap">
                        <span class="w-5 h-5 rounded-full bg-teal-700 text-white text-[10px] font-bold flex items-center justify-center">${alt.rank}</span>
                        <span class="text-xs font-extrabold text-slate-900">${escapeHtml(alt.yadm_nm)}</span>
                        <span class="text-[11px] text-slate-500">${escapeHtml(alt.cl_cd_nm)}</span>
                        <span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-900 tabular">-${escapeHtml(fmtWon(saveAmt))} 절약</span>
                      </div>
                      <div class="text-[11px] text-slate-600 mt-1">
                        ${alt.saturday_hours ? `토 ${escapeHtml(alt.saturday_hours)} · ` : ""}${escapeHtml(alt.transit_summary || alt.addr || alt.sggu_nm)}
                      </div>
                    </div>
                    <div class="text-right shrink-0">
                      <div class="text-sm font-extrabold text-teal-800 tabular">${escapeHtml(fmtWon(alt.min_prc_krw))}${alt.max_prc_krw > alt.min_prc_krw ? ` <span class="text-[10px] font-semibold text-slate-500">~ ${escapeHtml(fmtWon(alt.max_prc_krw))}</span>` : ""}</div>
                      <div class="text-[10px] text-slate-500 tabular">전문의 ${alt.target_dept_specialists || alt.total_specialists}명 · 1등급 ${alt.grade1_count}개</div>
                    </div>
                  </div>`;
              })
              .join("")}
          </div>`
        : ""
    }

    <div class="bg-slate-50 rounded-xl border border-slate-200 p-3 space-y-1 text-[11px] text-slate-700">
      <div class="font-bold text-slate-900">견적서 확인 질문 (옵션 여부 체크)</div>
      <ul class="list-disc pl-4 space-y-0.5">
        ${(res.verification_questions || []).map((q) => `<li>${escapeHtml(q)}</li>`).join("")}
      </ul>
      <div class="pt-1 text-[10px] font-mono text-slate-500">audit_hash: ${escapeHtml(res.audit_hash)}</div>
    </div>
  `;
  refreshIcons();
}

async function runQuoteAudit(e) {
  if (e) e.preventDefault();
  const loc = document.getElementById("quoteLoc")?.value.trim();
  const item = document.getElementById("quoteItem")?.value.trim();
  const price = Number(document.getElementById("quotePrice")?.value || 0);
  if (!loc || !item || price <= 0) {
    showToast("지역, 비급여 항목, 견적 금액을 모두 입력해 주세요.", "error");
    return;
  }
  const btn = document.getElementById("runQuoteAuditBtn");
  if (btn) btn.disabled = true;
  try {
    const resp = await fetch("/api/v1/quote/audit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        location_query: loc,
        treatment_query: item,
        quoted_price_krw: price,
        top_alternatives: 3,
      }),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderQuoteAuditResult(data);
  } catch (err) {
    showToast(`견적 역검증 오류: ${err.message || err}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

function applyQuotePreset(key) {
  if (key === "bundang_mri_65") {
    document.getElementById("quoteLoc").value = "성남시 분당구";
    document.getElementById("quoteItem").value = "허리 MRI";
    document.getElementById("quotePrice").value = "650000";
  } else if (key === "gangnam_dosu_25") {
    document.getElementById("quoteLoc").value = "강남역";
    document.getElementById("quoteItem").value = "도수치료";
    document.getElementById("quotePrice").value = "250000";
  } else if (key === "mapo_shingles_24") {
    document.getElementById("quoteLoc").value = "서울 마포구";
    document.getElementById("quoteItem").value = "대상포진";
    document.getElementById("quotePrice").value = "240000";
  }
  runQuoteAudit();
}

// ==================== 6C. Gemini 3.8 Flash AI Studio (Chat + Receipt Scanner) ====================

function setAiTab(tab) {
  const isChat = tab === "chat";
  const chatBtn = document.getElementById("aiTabChatBtn");
  const scanBtn = document.getElementById("aiTabScanBtn");
  const chatPanel = document.getElementById("aiChatPanel");
  const scanPanel = document.getElementById("aiScanPanel");
  if (!chatBtn || !scanBtn || !chatPanel || !scanPanel) return;

  chatBtn.setAttribute("aria-selected", String(isChat));
  scanBtn.setAttribute("aria-selected", String(!isChat));
  chatPanel.classList.toggle("hidden", !isChat);
  scanPanel.classList.toggle("hidden", isChat);

  if (isChat) {
    chatBtn.className =
      "ai-tab-btn px-3 py-1.5 rounded-lg text-xs font-bold bg-white text-teal-900 shadow-sm transition-colors cursor-pointer inline-flex items-center gap-1.5";
    scanBtn.className =
      "ai-tab-btn px-3 py-1.5 rounded-lg text-xs font-bold text-teal-100 hover:text-white transition-colors cursor-pointer inline-flex items-center gap-1.5";
  } else {
    scanBtn.className =
      "ai-tab-btn px-3 py-1.5 rounded-lg text-xs font-bold bg-white text-teal-900 shadow-sm transition-colors cursor-pointer inline-flex items-center gap-1.5";
    chatBtn.className =
      "ai-tab-btn px-3 py-1.5 rounded-lg text-xs font-bold text-teal-100 hover:text-white transition-colors cursor-pointer inline-flex items-center gap-1.5";
  }
  refreshIcons();
}

function formatAiMarkdownSafe(rawText) {
  const safe = escapeHtml(rawText || "");
  const lines = safe.split("\n");
  const out = [];
  let inList = false;

  for (const line of lines) {
    const trimmed = line.trim();
    const formatted = trimmed
      .replace(/\*\*(.+?)\*\*/g, '<strong class="font-bold text-slate-950">$1</strong>')
      .replace(/`([^`]+)`/g, '<code class="px-1 py-0.5 rounded bg-slate-100 text-teal-900 font-mono text-[11px]">$1</code>');

    if (/^[-*•]\s+/.test(trimmed)) {
      if (!inList) {
        out.push('<ul class="list-disc pl-4 space-y-0.5 my-1">');
        inList = true;
      }
      out.push(`<li>${formatted.replace(/^[-*•]\s+/, "")}</li>`);
    } else {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
      if (/^#{1,3}\s+/.test(trimmed)) {
        out.push(`<div class="font-extrabold text-slate-900 mt-2 mb-0.5">${formatted.replace(/^#{1,3}\s+/, "")}</div>`);
      } else if (!trimmed) {
        out.push('<div class="h-1.5"></div>');
      } else {
        out.push(`<div>${formatted}</div>`);
      }
    }
  }
  if (inList) out.push("</ul>");
  return out.join("");
}

function appendAiChatBubble({ role, text, traces = [], syncedLabels = [], meta = "", isLoading = false }) {
  const log = document.getElementById("aiChatLog");
  if (!log) return null;
  const wrap = document.createElement("div");

  if (role === "user") {
    wrap.className = "flex justify-end";
    wrap.innerHTML = `
      <div class="bg-teal-700 text-white rounded-2xl rounded-tr-sm px-3.5 py-2 text-xs leading-relaxed max-w-2xl shadow-sm">
        ${escapeHtml(text)}
      </div>`;
  } else {
    wrap.className = "flex items-start gap-2.5";
    const traceHtml = traces.length
      ? `<div class="flex flex-wrap gap-1.5 mb-2">
          ${traces
            .map(
              (t) => `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-teal-50 border border-teal-200 text-teal-900 text-[10px] font-semibold">
                <i data-lucide="check-circle-2" class="w-3 h-3 text-teal-700" aria-hidden="true"></i>
                <span class="font-mono">${escapeHtml(t.tool_name)}</span>
                <span class="text-teal-700">· ${escapeHtml(t.summary || "")}</span>
                ${t.audit_hash ? `<span class="font-mono text-slate-500">(${escapeHtml(t.audit_hash)})</span>` : ""}
              </span>`
            )
            .join("")}
        </div>`
      : "";

    const syncHtml = syncedLabels.length
      ? `<div class="mt-2 pt-2 border-t border-slate-100 flex flex-wrap items-center gap-1.5 text-[10px] font-bold text-emerald-800">
          <i data-lucide="refresh-cw" class="w-3 h-3 text-emerald-600" aria-hidden="true"></i>
          <span>아래 대시보드 자동 동기화됨: ${escapeHtml(syncedLabels.join(" · "))}</span>
        </div>`
      : "";

    const bodyHtml = isLoading
      ? `<div class="flex items-center gap-2 text-xs text-teal-800 font-semibold">
          <span class="inline-block w-2 h-2 rounded-full bg-teal-600 animate-ping"></span>
          <span>Gemini 3.8 Flash가 MediPass 결정론 도구를 선택·검증하고 있습니다...</span>
        </div>`
      : `${traceHtml}
         <div class="text-xs text-slate-800 leading-relaxed space-y-0.5">${formatAiMarkdownSafe(text)}</div>
         ${syncHtml}
         ${meta ? `<div class="mt-1.5 text-[10px] text-slate-400 font-mono">${escapeHtml(meta)}</div>` : ""}`;

    wrap.innerHTML = `
      <div class="w-7 h-7 rounded-lg bg-teal-700 text-white text-[11px] font-extrabold flex items-center justify-center shrink-0">AI</div>
      <div class="bg-white border border-slate-200 rounded-xl rounded-tl-sm px-3.5 py-2.5 max-w-4xl flex-1 shadow-xs">
        ${bodyHtml}
      </div>`;
  }

  log.appendChild(wrap);
  log.scrollTop = log.scrollHeight;
  refreshIcons();
  return wrap;
}

async function sendAiChatMessage(rawText) {
  const text = (rawText || "").trim();
  if (!text) return;

  const inputEl = document.getElementById("aiChatInput");
  const sendBtn = document.getElementById("aiChatSendBtn");
  if (inputEl) inputEl.value = "";
  if (sendBtn) sendBtn.disabled = true;

  setAiTab("chat");
  appendAiChatBubble({ role: "user", text });
  const loadingNode = appendAiChatBubble({ role: "assistant", text: "", isLoading: true });

  try {
    const resp = await fetch("/api/v1/ai/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: text,
        previous_interaction_id: state.aiInteractionId,
        silson_generation: Number(document.getElementById("silsonGen")?.value || 4),
        monthly_nonpayment_premium_krw: Number(document.getElementById("monthlyPrem")?.value || 25000),
        ytd_nonpayment_payout_krw: Number(document.getElementById("ytdPayout")?.value || 850000),
        is_exempt_special_case: Boolean(document.getElementById("isExempt")?.checked),
      }),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (loadingNode) loadingNode.remove();

    if (data.interaction_id) {
      state.aiInteractionId = data.interaction_id;
    }

    const syncedLabels = [];
    if (data.sync_precheck && data.sync_precheck.status === "OK") {
      renderAllResults(data.sync_precheck, data.latency_ms || 0);
      syncedLabels.push("병원비·지도·실손 차트");
    }
    if (data.sync_quote_audit && data.sync_quote_audit.status === "OK") {
      renderQuoteAuditResult(data.sync_quote_audit);
      syncedLabels.push("견적 적정가 진단기");
    }
    if (data.sync_bundle) {
      renderBundleResult(data.sync_bundle);
      syncedLabels.push("묶음 패키지 최적화기");
    }

    appendAiChatBubble({
      role: "assistant",
      text: data.reply || "응답이 비어 있습니다.",
      traces: data.tool_traces || [],
      syncedLabels,
      meta: `${data.model_used || "gemini-3.8-flash"} · ${((data.latency_ms || 0) / 1000).toFixed(1)}초 · 도구 ${(data.tool_traces || []).length}회 호출`,
    });
  } catch (err) {
    if (loadingNode) loadingNode.remove();
    appendAiChatBubble({
      role: "assistant",
      text: `AI 응답 요청 중 오류가 발생했습니다 (${err.message || err}). 잠시 후 다시 시도해 주세요.`,
    });
    showToast("Gemini AI 호출 중 오류가 발생했습니다.", "error");
  } finally {
    if (sendBtn) sendBtn.disabled = false;
  }
}

function resetAiChat() {
  state.aiInteractionId = null;
  const log = document.getElementById("aiChatLog");
  if (!log) return;
  log.innerHTML = `
    <div class="flex items-start gap-2.5">
      <div class="w-7 h-7 rounded-lg bg-teal-700 text-white text-[11px] font-extrabold flex items-center justify-center shrink-0">AI</div>
      <div class="bg-white border border-slate-200 rounded-xl rounded-tl-sm px-3.5 py-2.5 text-xs text-slate-700 leading-relaxed max-w-3xl">
        새 대화를 시작했습니다. 지역·비급여 항목·견적 금액 또는 실손 조건을 자연어로 질문해 주세요.
      </div>
    </div>`;
  showToast("AI 상담 대화가 초기화되었습니다.", "info");
}

function buildSyntheticSampleQuoteBlob() {
  return new Promise((resolve) => {
    const canvas = document.createElement("canvas");
    canvas.width = 920;
    canvas.height = 620;
    const ctx = canvas.getContext("2d");

    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    // Outer frame
    ctx.strokeStyle = "#cbd5e1";
    ctx.lineWidth = 3;
    ctx.strokeRect(20, 20, 880, 580);

    // Top Header
    ctx.fillStyle = "#0f172a";
    ctx.font = "bold 30px Pretendard, 'Malgun Gothic', sans-serif";
    ctx.fillText("비급여 진료비 사전 안내 견적서 (샘플)", 50, 76);

    ctx.fillStyle = "#475569";
    ctx.font = "18px Pretendard, 'Malgun Gothic', sans-serif";
    ctx.fillText("발행기관: 분당OO정형외과의원  |  주소: 경기도 성남시 분당구 정자로 123", 50, 114);
    ctx.fillText("발행일자: 2026-12-02  |  구분: 외래 비급여 패키지 안내", 50, 144);

    // Divider
    ctx.strokeStyle = "#0f766e";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(50, 168);
    ctx.lineTo(870, 168);
    ctx.stroke();

    // Table Header
    ctx.fillStyle = "#f1f5f9";
    ctx.fillRect(50, 185, 820, 44);
    ctx.fillStyle = "#0f172a";
    ctx.font = "bold 18px Pretendard, 'Malgun Gothic', sans-serif";
    ctx.fillText("비급여 항목명", 68, 214);
    ctx.fillText("1회 단가", 470, 214);
    ctx.fillText("횟수", 620, 214);
    ctx.fillText("합계 금액", 720, 214);

    const rows = [
      ["척추 MRI (요천추 일반, 3.0T)", "650,000원", "1회", "650,000원"],
      ["근골격계 도수치료 (40분)", "120,000원", "5회", "600,000원"],
      ["체외충격파 치료 (ESWT)", "90,000원", "2회", "180,000원"],
    ];
    ctx.font = "19px Pretendard, 'Malgun Gothic', sans-serif";
    rows.forEach((r, idx) => {
      const y = 266 + idx * 58;
      ctx.fillStyle = "#0f172a";
      ctx.fillText(r[0], 68, y);
      ctx.fillText(r[1], 470, y);
      ctx.fillText(r[2], 625, y);
      ctx.fillText(r[3], 720, y);
      ctx.strokeStyle = "#e2e8f0";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(50, y + 18);
      ctx.lineTo(870, y + 18);
      ctx.stroke();
    });

    // Total Box
    ctx.fillStyle = "#fef2f2";
    ctx.fillRect(50, 442, 820, 56);
    ctx.fillStyle = "#9f1239";
    ctx.font = "bold 24px Pretendard, 'Malgun Gothic', sans-serif";
    ctx.fillText("비급여 총 예상 금액", 68, 478);
    ctx.fillText("1,430,000원", 700, 478);

    // Option note
    ctx.fillStyle = "#475569";
    ctx.font = "16px Pretendard, 'Malgun Gothic', sans-serif";
    ctx.fillText("※ 비고: MRI 조영제 사용 시 80,000원 별도 청구 / 초음파 유도료 별도", 50, 538);
    ctx.fillText("※ 본 이미지는 병원비패스 Gemini 3.8 Flash 멀티모달 체험용 가상 견적서입니다.", 50, 568);

    canvas.toBlob((blob) => resolve(blob), "image/png");
  });
}

function renderReceiptScanResult(data) {
  state.lastScanResult = data;
  const box = document.getElementById("receiptScanResultBox");
  const statusEl = document.getElementById("receiptScanStatus");
  if (!box) return;

  if (data.status !== "OK" || !data.extraction) {
    if (statusEl) statusEl.textContent = data.status || "오류";
    box.innerHTML = `
      <div class="bg-amber-50 border border-amber-300 rounded-xl p-4 text-xs text-amber-950 space-y-1.5">
        <div class="font-extrabold">${escapeHtml(data.headline || "문서를 분석하지 못했습니다.")}</div>
        ${(data.warnings || []).map((w) => `<div class="text-[11px]">• ${escapeHtml(w)}</div>`).join("")}
      </div>`;
    return;
  }

  if (statusEl) {
    statusEl.textContent = `완료 (${((data.latency_ms || 0) / 1000).toFixed(1)}초 · store=False)`;
  }

  const ext = data.extraction;
  const audit = data.primary_quote_audit;
  const bundle = data.bundle_optimization;

  // Sync downstream widgets silently so user can inspect charts too
  if (audit && audit.status === "OK") {
    renderQuoteAuditResult(audit);
  }
  if (bundle) {
    renderBundleResult(bundle);
  }

  const auditSummaryHtml =
    audit && audit.status === "OK"
      ? `<div class="rounded-xl border border-rose-200 bg-rose-50/70 p-3 space-y-1.5">
          <div class="flex flex-wrap items-center justify-between gap-1.5">
            <span class="text-[11px] font-extrabold text-rose-900">심평원 시세 역검증: ${escapeHtml(audit.fairness_label)}</span>
            ${
              audit.potential_max_saving_krw > 0
                ? `<span class="text-[10px] font-extrabold px-2 py-0.5 rounded-full bg-rose-700 text-white tabular">최대 ${escapeHtml(fmtWon(audit.potential_max_saving_krw))} 절약</span>`
                : ""
            }
          </div>
          <p class="text-[11px] text-rose-950 leading-relaxed">${escapeHtml(audit.headline)}</p>
          <button id="scanJumpAuditBtn" type="button"
            class="text-[11px] font-bold text-rose-800 hover:underline cursor-pointer">
            ↓ 하단 견적 진단기에서 대안 병원 3곳 상세 보기
          </button>
        </div>`
      : "";

  const bundleSummaryHtml = bundle
    ? `<div class="rounded-xl border border-amber-200 bg-amber-50/70 p-3 space-y-1.5">
        <div class="flex flex-wrap items-center justify-between gap-1.5">
          <span class="text-[11px] font-extrabold text-amber-950">4세대 실손 묶음 DP 최적화: ${escapeHtml(bundle.strategy_code)}</span>
          ${
            bundle.gain_vs_full_claim_krw > 0
              ? `<span class="text-[10px] font-extrabold px-2 py-0.5 rounded-full bg-emerald-700 text-white tabular">+${escapeHtml(fmtWon(bundle.gain_vs_full_claim_krw))} 추가 절감</span>`
              : ""
          }
        </div>
        <p class="text-[11px] text-amber-950 leading-relaxed">${escapeHtml(bundle.headline)}</p>
        <button id="scanLoadBundleBtn" type="button"
          class="px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-[11px] font-bold cursor-pointer transition-colors">
          추출 항목을 묶음 패키지 최적화기로 불러오기
        </button>
      </div>`
    : "";

  box.innerHTML = `
    <div class="space-y-3">
      <div class="bg-white rounded-xl border border-teal-200 p-3 space-y-1">
        <div class="flex flex-wrap items-center justify-between gap-1.5">
          <span class="text-[11px] font-extrabold text-teal-900">
            ${escapeHtml(ext.document_type)}${ext.hospital_name ? ` · ${escapeHtml(ext.hospital_name)}` : ""}${ext.location_hint ? ` (${escapeHtml(ext.location_hint)})` : ""}
          </span>
          <span class="text-[10px] font-mono text-slate-500">${escapeHtml(data.model_used)} · ${((data.latency_ms || 0) / 1000).toFixed(1)}s</span>
        </div>
        <div class="text-xs font-bold text-slate-900 leading-snug">${escapeHtml(data.headline)}</div>
      </div>

      <div class="bg-white rounded-xl border border-slate-200 overflow-hidden">
        <table class="w-full text-[11px] border-collapse">
          <thead class="bg-slate-100 text-slate-700">
            <tr>
              <th class="text-left px-2.5 py-1.5 font-bold">추출 항목명</th>
              <th class="text-left px-2.5 py-1.5 font-bold">심평원 매칭</th>
              <th class="text-right px-2.5 py-1.5 font-bold">단가 × 횟수</th>
              <th class="text-right px-2.5 py-1.5 font-bold">합계</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            ${(ext.items || [])
              .map(
                (it) => `<tr>
                  <td class="px-2.5 py-1.5 font-semibold text-slate-900">${escapeHtml(it.raw_name)}</td>
                  <td class="px-2.5 py-1.5 text-teal-800 font-semibold">${escapeHtml(it.treatment_query)}</td>
                  <td class="px-2.5 py-1.5 text-right tabular text-slate-700">${escapeHtml(fmtWon(it.unit_price_krw))} × ${it.session_count}회</td>
                  <td class="px-2.5 py-1.5 text-right tabular font-bold text-slate-900">${escapeHtml(fmtWon(it.total_price_krw))}</td>
                </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>

      ${
        (ext.detected_option_warnings || []).length
          ? `<div class="rounded-lg bg-slate-100 border border-slate-200 px-3 py-2 text-[11px] text-slate-700">
              <strong class="text-slate-900">감지된 별도 옵션 주의:</strong> ${escapeHtml(ext.detected_option_warnings.join(" · "))}
            </div>`
          : ""
      }

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        ${auditSummaryHtml}
        ${bundleSummaryHtml}
      </div>
    </div>`;

  document.getElementById("scanJumpAuditBtn")?.addEventListener("click", () => {
    document.getElementById("quoteAuditCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
  });
  document.getElementById("scanLoadBundleBtn")?.addEventListener("click", () => {
    state.bundleItems = (ext.items || []).slice(0, 12).map((it) => ({
      name: it.raw_name,
      unit_cost_krw: Math.max(1000, it.unit_price_krw),
      session_count: Math.max(1, Math.min(30, it.session_count || 1)),
      visit_type: "outpatient",
    }));
    renderBundleItemRows();
    runBundleOptimization();
    showToast("추출된 비급여 항목을 묶음 패키지 최적화기에 반영했습니다.");
    document.getElementById("bundleWorkbenchCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
  });
  refreshIcons();
}

async function scanReceiptFile(file, displayName) {
  if (!file) return;
  const previewWrap = document.getElementById("receiptPreviewWrap");
  const previewImg = document.getElementById("receiptPreviewImg");
  const previewName = document.getElementById("receiptPreviewName");
  const statusEl = document.getElementById("receiptScanStatus");
  const box = document.getElementById("receiptScanResultBox");
  const sampleBtn = document.getElementById("scanSampleReceiptBtn");

  setAiTab("scan");
  if (previewWrap) previewWrap.classList.remove("hidden");
  if (previewName) previewName.textContent = displayName || file.name || "견적서 이미지";
  if (statusEl) statusEl.textContent = "Gemini 3.8 Flash 분석 중...";

  if (previewImg) {
    if ((file.type || "").startsWith("image/")) {
      const url = URL.createObjectURL(file);
      previewImg.src = url;
      previewImg.classList.remove("hidden");
    } else {
      previewImg.classList.add("hidden");
    }
  }

  if (box) {
    box.innerHTML = `
      <div class="py-10 text-center space-y-2">
        <div class="inline-flex items-center gap-2 text-xs font-extrabold text-teal-800">
          <span class="inline-block w-2.5 h-2.5 rounded-full bg-teal-600 animate-ping"></span>
          <span>Gemini 3.8 Flash가 문서를 읽고 심평원 시세·4세대 실손을 교차검증하고 있습니다...</span>
        </div>
        <p class="text-[11px] text-slate-500">개인정보 무저장(store=False) 모드로 안전하게 처리됩니다.</p>
      </div>`;
  }
  if (sampleBtn) sampleBtn.disabled = true;

  try {
    const fd = new FormData();
    fd.append("file", file, displayName || file.name || "quote.png");
    const locOverride = document.getElementById("scanLocationInput")?.value.trim();
    if (locOverride) fd.append("location_override", locOverride);
    fd.append("silson_generation", String(document.getElementById("bundleGen")?.value || 4));
    fd.append("monthly_nonpayment_premium_krw", String(document.getElementById("bundlePrem")?.value || 30000));
    fd.append("ytd_nonpayment_payout_krw", String(document.getElementById("bundleYtd")?.value || 550000));
    fd.append("is_exempt_special_case", String(Boolean(document.getElementById("isExempt")?.checked)));

    const resp = await fetch("/api/v1/ai/scan-receipt", {
      method: "POST",
      body: fd,
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderReceiptScanResult(data);
    if (data.status === "OK") {
      showToast("견적서 AI 추출 및 심평원 역검증이 완료되었습니다!");
    }
  } catch (err) {
    if (statusEl) statusEl.textContent = "오류";
    if (box) {
      box.innerHTML = `<div class="p-4 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-900">스캔 오류: ${escapeHtml(err.message || String(err))}</div>`;
    }
    showToast("영수증 스캔 중 오류가 발생했습니다.", "error");
  } finally {
    if (sampleBtn) sampleBtn.disabled = false;
  }
}

// ==================== 7. Bootstrap & Event Wiring ====================

function bindStaticEvents() {
  document.getElementById("precheckForm").addEventListener("submit", handlePrecheckSubmit);
  document.getElementById("exportPngBtn").addEventListener("click", handleExportPng);
  const savedList = document.getElementById("savedHospitalsList");
  savedList.addEventListener("click", handleSavedHospitalClick);
  savedList.addEventListener("submit", handleSavedQuoteSubmit);
  window.addEventListener("storage", (event) => {
    if (event.key === SAVED_HOSPITALS_KEY || event.key === null) {
      refreshSavedHospitals();
      if (state.lastData?.hospitals.length) renderHospitalList();
    }
  });
  const handleInsuranceChange = () => {
    clearSilsonResult();
    closeCompareModal();
    setInsuranceHint("");
    updateInsuranceFields();
  };
  document.getElementById("includeInsurance").addEventListener("change", handleInsuranceChange);
  document.getElementById("insuranceFields").addEventListener("change", handleInsuranceChange);
  document.getElementById("calculateInsuranceBtn").addEventListener("click", () => {
    if (readInsuranceOptions()) {
      recalculateSilsonForCurrentSelection({ notify: true });
    } else {
      setInsuranceHint("실손 세대와 계산에 필요한 금액을 입력해 주세요.");
    }
  });

  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
  });

  // Autocomplete input wiring (mouse + full keyboard ArrowUp/ArrowDown/Enter/Escape)
  const treatInput = document.getElementById("treatmentQuery");
  const dropdown = document.getElementById("catalogDropdown");
  treatInput.addEventListener("input", () => renderAutocomplete(searchClientCatalog(treatInput.value)));
  treatInput.addEventListener("focus", () => {
    if (state.catalog) renderAutocomplete(searchClientCatalog(treatInput.value));
  });
  treatInput.addEventListener("keydown", (e) => {
    if (dropdown.classList.contains("hidden")) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.acIndex = (state.acIndex + 1) % state.acResults.length;
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.acIndex = (state.acIndex - 1 + state.acResults.length) % state.acResults.length;
    } else if (e.key === "Enter" && state.acIndex >= 0) {
      e.preventDefault();
      selectAutocompleteItem(state.acIndex);
      return;
    } else if (e.key === "Escape") {
      closeAutocomplete();
      return;
    } else {
      return;
    }
    dropdown.querySelectorAll(".ac-opt").forEach((el, idx) => {
      const sel = idx === state.acIndex;
      el.classList.toggle("bg-teal-50", sel);
      el.setAttribute("aria-selected", String(sel));
      if (sel) el.scrollIntoView({ block: "nearest" });
    });
  });

  dropdown.addEventListener("click", (e) => {
    const opt = e.target.closest(".ac-opt");
    if (opt) selectAutocompleteItem(Number(opt.dataset.acIdx));
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#catalogDropdown") && e.target !== treatInput) {
      closeAutocomplete();
    }
  });

  // Category & quick chips delegation
  document.getElementById("categoryChips").addEventListener("click", (e) => {
    const btn = e.target.closest(".cat-chip");
    if (!btn) return;
    state.activeCategory = btn.dataset.cat;
    renderCategoryChips();
  });
  document.getElementById("quickItemChips").addEventListener("click", (e) => {
    const btn = e.target.closest(".quick-item-btn");
    if (!btn) return;
    document.getElementById("treatmentQuery").value = btn.dataset.quickItem;
    document.getElementById("precheckForm").requestSubmit();
  });

  // Sort & Filter buttons
  document.querySelectorAll(".sort-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.sortBy = btn.dataset.sort;
      renderHospitalList();
    });
  });
  document.getElementById("filterSaturday").addEventListener("change", (e) => {
    state.filters.saturdayOnly = e.target.checked;
    renderHospitalList();
  });
  document.getElementById("filterNight").addEventListener("change", (e) => {
    state.filters.nightOnly = e.target.checked;
    renderHospitalList();
  });
  document.getElementById("filterEquip").addEventListener("change", (e) => {
    state.filters.equipOnly = e.target.checked;
    renderHospitalList();
  });
  document.getElementById("filterParking").addEventListener("change", (e) => {
    state.filters.parkingOnly = e.target.checked;
    renderHospitalList();
  });
  document.getElementById("filterCivilian").addEventListener("change", (e) => {
    state.filters.civilianOnly = e.target.checked;
    renderHospitalList();
  });

  // Comparison modal & bar
  document.getElementById("openCompareModalBtn").addEventListener("click", openCompareModal);
  document.getElementById("clearCompareBtn").addEventListener("click", () => {
    state.compareSet.clear();
    updateCompareBar();
    renderHospitalList();
  });
  document.getElementById("closeCompareModalBtn").addEventListener("click", closeCompareModal);
  document.getElementById("compareModal").addEventListener("click", (e) => {
    if (e.target.id === "compareModal") closeCompareModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeCompareModal();
  });

  // Copy JSON button
  document.getElementById("copyJsonBtn").addEventListener("click", async () => {
    if (!state.lastData) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(state.lastData, null, 2));
      showToast("검증 JSON이 클립보드에 복사되었습니다.");
    } catch {
      showToast("복사에 실패했습니다.", "error");
    }
  });

  // Bundle Optimizer events
  document.querySelectorAll(".bundle-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyBundlePreset(btn.dataset.bundlePreset));
  });
  document.getElementById("addBundleItemBtn")?.addEventListener("click", () => {
    if (state.bundleItems.length >= 12) {
      showToast("최대 12개 항목까지 추가할 수 있습니다.", "info");
      return;
    }
    state.bundleItems.push({ name: "새 비급여 항목", unit_cost_krw: 100000, session_count: 1, visit_type: "outpatient" });
    renderBundleItemRows();
  });
  document.getElementById("runBundleBtn")?.addEventListener("click", runBundleOptimization);

  // Quote Fairness Auditor events
  document.getElementById("quoteAuditForm")?.addEventListener("submit", runQuoteAudit);
  document.querySelectorAll(".quote-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyQuotePreset(btn.dataset.quotePreset));
  });
  document.getElementById("jumpToReceiptScanBtn")?.addEventListener("click", () => {
    setAiTab("scan");
    document.getElementById("aiStudioCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  // Gemini 3.8 Flash AI Studio events
  document.getElementById("aiTabChatBtn")?.addEventListener("click", () => setAiTab("chat"));
  document.getElementById("aiTabScanBtn")?.addEventListener("click", () => setAiTab("scan"));
  document.getElementById("aiChatResetBtn")?.addEventListener("click", resetAiChat);
  document.getElementById("aiChatForm")?.addEventListener("submit", (e) => {
    e.preventDefault();
    sendAiChatMessage(document.getElementById("aiChatInput")?.value || "");
  });
  document.querySelectorAll(".ai-prompt-chip").forEach((btn) => {
    btn.addEventListener("click", () => sendAiChatMessage(btn.dataset.aiPrompt || ""));
  });

  const dropzone = document.getElementById("receiptDropzone");
  const fileInput = document.getElementById("receiptFileInput");
  if (dropzone && fileInput) {
    dropzone.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => {
      const f = fileInput.files?.[0];
      if (f) scanReceiptFile(f, f.name);
      fileInput.value = "";
    });
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("bg-teal-100/70", "border-teal-500");
    });
    dropzone.addEventListener("dragleave", () => {
      dropzone.classList.remove("bg-teal-100/70", "border-teal-500");
    });
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("bg-teal-100/70", "border-teal-500");
      const f = e.dataTransfer?.files?.[0];
      if (f) scanReceiptFile(f, f.name);
    });
  }
  document.getElementById("scanSampleReceiptBtn")?.addEventListener("click", async () => {
    const blob = await buildSyntheticSampleQuoteBlob();
    if (blob) {
      await scanReceiptFile(blob, "분당OO정형외과_비급여견적서_샘플.png");
    }
  });
}

window.addEventListener("DOMContentLoaded", () => {
  refreshIcons();
  bindStaticEvents();
  updateInsuranceFields();
  refreshSavedHospitals();
  initCatalog();
  initMap();
  renderBundleItemRows();
});
