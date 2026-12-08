/**
 * 전국 병원비 네이버 지도 워크스페이스 모듈 (`web/public/map.mjs`).
 *
 * 기능:
 * - NCP Maps Web Dynamic Map v3 (`oapi.map.naver.com/openapi/v3/maps.js?ncpKeyId=...`) 동적 로드
 * - 광역 줌(<= 9): 전국 17개 시도 평균가 버블 핀으로 지역별 가격 격차 한눈에 비교
 * - 상세 줌(>= 10): 호갱노노·에어비앤비 스타일 상대 가격 색상 가격표 핀(저렴 초록 / 평균 파랑 / 고가 빨강)
 * - 현재 지도 영역 실시간 연동 병원 리스트 + 17개 시도 지역 평균 수평 비교 바
 * - 핀/리스트 클릭 시 상세 비교 시트 + '실손 손익 계산' · 'AI 에이전트 상세 분석' 원클릭 연동
 */

const QUICK_HUBS = [
  { id: "all", label: "전국 비교", lat: 36.35, lng: 127.85, zoom: 7 },
  { id: "bundang", label: "판교·분당", lat: 37.386, lng: 127.118, zoom: 13 },
  { id: "gangnam", label: "강남·서초", lat: 37.498, lng: 127.036, zoom: 13 },
  { id: "gumi", label: "구미 (경북)", lat: 36.122, lng: 128.342, zoom: 12 },
];

// 대한민국 공식 17개 시도 전체 (누락 0개)
const ALL_17_SIDOS = [
  { id: "sido-서울", sido: "서울", label: "서울", lat: 37.5665, lng: 126.978, zoom: 11 },
  { id: "sido-경기", sido: "경기", label: "경기", lat: 37.39, lng: 127.18, zoom: 10 },
  { id: "sido-인천", sido: "인천", label: "인천", lat: 37.4563, lng: 126.7052, zoom: 11 },
  { id: "sido-부산", sido: "부산", label: "부산", lat: 35.1796, lng: 129.0756, zoom: 12 },
  { id: "sido-대구", sido: "대구", label: "대구", lat: 35.8714, lng: 128.6014, zoom: 12 },
  { id: "sido-대전", sido: "대전", label: "대전", lat: 36.3504, lng: 127.3845, zoom: 12 },
  { id: "sido-광주", sido: "광주", label: "광주", lat: 35.1595, lng: 126.8526, zoom: 11 },
  { id: "sido-울산", sido: "울산", label: "울산", lat: 35.5384, lng: 129.3114, zoom: 12 },
  { id: "sido-세종", sido: "세종", label: "세종", lat: 36.4801, lng: 127.289, zoom: 12 },
  { id: "sido-강원", sido: "강원", label: "강원", lat: 37.75, lng: 128.35, zoom: 10 },
  { id: "sido-충북", sido: "충북", label: "충북", lat: 36.64, lng: 127.49, zoom: 10 },
  { id: "sido-충남", sido: "충남", label: "충남", lat: 36.65, lng: 126.95, zoom: 10 },
  { id: "sido-전북", sido: "전북", label: "전북", lat: 35.82, lng: 127.15, zoom: 10 },
  { id: "sido-전남", sido: "전남", label: "전남", lat: 34.95, lng: 126.95, zoom: 10 },
  { id: "sido-경북", sido: "경북", label: "경북", lat: 36.25, lng: 128.75, zoom: 10 },
  { id: "sido-경남", sido: "경남", label: "경남", lat: 35.24, lng: 128.58, zoom: 10 },
  { id: "sido-제주", sido: "제주", label: "제주", lat: 33.4996, lng: 126.5312, zoom: 11 },
];

const REGION_PRESETS = [...QUICK_HUBS, ...ALL_17_SIDOS];
// 데스크톱(xl+) 상단 빠른 칩 (절대 잘리지 않도록 핵심 4종만 고정 노출, 나머지는 '전체 17개 시도' 팝오버)
const INLINE_QUICK_IDS = ["all", "bundang", "gangnam", "gumi"];

const $ = (sel) => document.querySelector(sel);
const fmtKrw = (n) => `${Math.round(n).toLocaleString("ko-KR")}원`;
const fmtMan = (n) => {
  const v = Number(n || 0);
  if (v >= 10000) {
    const m = v / 10000;
    return Number.isInteger(m) ? `${m}만` : `${m.toFixed(1)}만`;
  }
  return `${Math.round(v / 1000)}천`;
};
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

export function createHospitalMapController({ onOpenSilson, onAskAgent, onToast }) {
  const m = {
    clientId: "",
    data: null,
    itemsByCd: new Map(),
    sidosByNm: new Map(),
    activeItemCd: "HE1110000",
    activePreset: "bundang",
    searchQuery: "",
    sortBy: "cheap", // cheap | expensive | name
    onlyCheap: false,
    onlyS24: false,
    onlyKoiha: false,
    excludeSpecial: true,
    showRegionCompare: false,
    selectedHospId: null,
    hoveredHospId: null,
    map: null,
    sdkLoaded: false,
    sdkLoading: null,
    authFailed: false,
    markers: [],
    markerById: new Map(),
    initialized: false,
    visibleHospitals: [],
  };

  function getItemMeta(cd = m.activeItemCd) {
    return m.itemsByCd.get(cd) || m.data?.items?.[0] || null;
  }

  function getPrice(h, cd = m.activeItemCd) {
    const pair = h.pr?.[cd];
    return pair ? pair[0] : 0;
  }

  function getTier(price, meta) {
    if (!meta || !price) return "mid";
    if (price <= meta.p25) return "cheap";
    if (price > meta.p75) return "high";
    return "mid";
  }

  function setStatusOverlay(html, isError = false) {
    const box = $("#map-overlay-msg");
    if (!box) return;
    if (!html) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    box.dataset.error = isError ? "true" : "false";
    box.innerHTML = html;
  }

  /* ---------- 1. Dynamic Naver Maps v3 Script Loader ---------- */
  function loadNaverMapsSdk(clientId) {
    if (window.naver?.maps?.Map) {
      m.sdkLoaded = true;
      return Promise.resolve(true);
    }
    if (!clientId) {
      return Promise.resolve(false);
    }
    if (m.sdkLoading) return m.sdkLoading;

    window.navermap_authFailure = () => {
      m.authFailed = true;
      clearMarkers();
      const origin = window.location.origin;
      setStatusOverlay(
        `<div class="space-y-2.5 text-left">
          <p class="text-[14px] font-bold text-rose-700">네이버 지도 인증(NCP 콘솔 설정) 확인이 필요합니다</p>
          <p class="text-[12.5px] leading-relaxed text-slate-600">
            네이버 클라우드 플랫폼 콘솔 <strong>Application → Maps → 수정</strong>에서 아래 2가지를 확인해 주세요:
          </p>
          <ol class="list-decimal space-y-1 pl-4 text-[12px] text-slate-700">
            <li><strong>Web Dynamic Map</strong> API 체크 여부</li>
            <li><strong>Web 서비스 URL</strong>에 <code class="rounded bg-slate-100 px-1.5 py-0.5 text-slate-900">${esc(origin)}</code> 등록</li>
          </ol>
          <p class="text-[11.5px] text-slate-500">좌측 병원 가격 리스트와 17개 시도 지역별 가격 비교는 지금도 정상 이용 가능합니다.</p>
        </div>`,
        true,
      );
      updateViewportAndRender();
    };

    m.sdkLoading = new Promise((resolve) => {
      const script = document.createElement("script");
      script.src = `https://oapi.map.naver.com/openapi/v3/maps.js?ncpKeyId=${encodeURIComponent(clientId)}`;
      script.async = true;
      script.onload = () => {
        m.sdkLoaded = Boolean(window.naver?.maps?.Map);
        resolve(m.sdkLoaded);
      };
      script.onerror = () => {
        setStatusOverlay(
          `<p class="text-[13px] font-medium text-rose-700">네이버 지도 스크립트를 불러오지 못했습니다. 네트워크 또는 NCP 설정을 확인해 주세요.</p>`,
          true,
        );
        resolve(false);
      };
      document.head.appendChild(script);
    });
    return m.sdkLoading;
  }

  /* ---------- 2. Data Loading ---------- */
  async function loadMapData() {
    if (m.data) return m.data;
    const res = await fetch("/hospitals_map.json");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    m.data = await res.json();
    m.itemsByCd.clear();
    m.sidosByNm.clear();
    (m.data.items || []).forEach((it) => m.itemsByCd.set(it.cd, it));
    (m.data.sidos || []).forEach((sd) => m.sidosByNm.set(sd.nm, sd));
    renderItemSelector();
    renderPresets();
    renderRegionCompareBars();
    return m.data;
  }

  /* ---------- 3. Map Initialization ---------- */
  function initNaverMapInstance() {
    const el = $("#naver-map");
    if (!el || m.map || !window.naver?.maps?.Map) return;
    const preset = REGION_PRESETS.find((p) => p.id === m.activePreset) || REGION_PRESETS[1];
    m.map = new window.naver.maps.Map(el, {
      center: new window.naver.maps.LatLng(preset.lat, preset.lng),
      zoom: preset.zoom,
      minZoom: 6,
      maxZoom: 18,
      zoomControl: true,
      zoomControlOptions: {
        position: window.naver.maps.Position.TOP_RIGHT,
        style: window.naver.maps.ZoomControlStyle.SMALL,
      },
      mapDataControl: false,
      scaleControl: true,
    });

    window.naver.maps.Event.addListener(m.map, "idle", () => {
      updateViewportAndRender();
    });
    window.naver.maps.Event.addListener(m.map, "click", () => {
      if (m.selectedHospId !== null) {
        m.selectedHospId = null;
        renderDetailCard(null);
        refreshMarkerActiveStates();
      }
    });
  }

  /* ---------- 4. Filtering & Viewport Sync ---------- */
  function getFilteredHospitals(restrictToBounds = true) {
    if (!m.data) return [];
    const meta = getItemMeta();
    const q = m.searchQuery.trim().toLowerCase().replace(/\s+/g, "");
    const bounds = restrictToBounds && m.map && !m.authFailed && !q ? m.map.getBounds() : null;

    const out = [];
    for (const h of m.data.hospitals) {
      const price = getPrice(h);
      if (!price) continue;
      if (m.excludeSpecial && h.sp) continue;
      if (m.onlyS24 && !h.s24) continue;
      if (m.onlyKoiha && !h.kh) continue;
      const tier = getTier(price, meta);
      if (m.onlyCheap && tier !== "cheap") continue;

      if (q) {
        const hay = `${h.n} ${h.sd} ${h.sg} ${h.a}`.toLowerCase().replace(/\s+/g, "");
        if (!hay.includes(q)) continue;
      } else if (bounds) {
        const sw = bounds.getSW();
        const ne = bounds.getNE();
        if (h.la < sw.lat() || h.la > ne.lat() || h.ln < sw.lng() || h.ln > ne.lng()) continue;
      }

      out.push({ h, price, maxPrice: h.pr[m.activeItemCd][1], tier });
    }

    if (m.sortBy === "expensive") {
      out.sort((a, b) => b.price - a.price || a.h.n.localeCompare(b.h.n, "ko"));
    } else if (m.sortBy === "name") {
      out.sort((a, b) => a.h.n.localeCompare(b.h.n, "ko"));
    } else {
      out.sort((a, b) => a.price - b.price || b.h.s24 - a.h.s24 || b.h.kh - a.h.kh);
    }
    return out;
  }

  function clearMarkers() {
    m.markers.forEach((mk) => mk.setMap(null));
    m.markers = [];
    m.markerById.clear();
  }

  function buildPricePinHtml({ label, tier, isLowest, isSelected, isHovered }) {
    const cls = [
      "map-price-pin",
      `pin-${tier}`,
      isLowest ? "is-lowest" : "",
      isSelected ? "is-selected" : "",
      isHovered ? "is-hovered" : "",
    ]
      .filter(Boolean)
      .join(" ");
    const star = isLowest ? `<span class="pin-star" aria-hidden="true">최저</span>` : "";
    return `<div class="${cls}">${star}<span class="tabular">${esc(label)}</span></div>`;
  }

  function buildRegionBubbleHtml({ sido, avg, cnt, tier }) {
    return `<div class="map-region-bubble pin-${tier}">
      <span class="rb-name">${esc(sido)}</span>
      <span class="rb-price tabular">${esc(fmtMan(avg))}</span>
      <span class="rb-cnt tabular">${cnt}곳</span>
    </div>`;
  }

  function renderMapMarkers(filtered) {
    if (!m.map || m.authFailed || !window.naver?.maps?.Marker) return;
    clearMarkers();

    const meta = getItemMeta();
    const zoom = m.map.getZoom();
    const isNationalZoom = zoom <= 9 && !m.searchQuery.trim();
    const modePill = $("#map-mode-pill");

    if (isNationalZoom) {
      // 전국 광역 뷰: 17개 시도별 평균 가격 버블 표시
      const sidos = (m.data?.sidos || []).filter((s) => s.avgs?.[m.activeItemCd]);
      const avgVals = sidos.map((s) => s.avgs[m.activeItemCd]).sort((a, b) => a - b);
      const q25 = avgVals[Math.floor((avgVals.length - 1) * 0.25)] || 0;
      const q75 = avgVals[Math.floor((avgVals.length - 1) * 0.75)] || 0;

      if (modePill) {
        modePill.textContent = `전국 ${sidos.length}개 시도 평균 비교 · 지역을 클릭하면 병원별 가격 핀이 표시됩니다`;
      }

      sidos.forEach((sd) => {
        const avg = sd.avgs[m.activeItemCd];
        const cnt = sd.cnts?.[m.activeItemCd] || sd.cnt;
        const tier = avg <= q25 ? "cheap" : avg > q75 ? "high" : "mid";
        const mk = new window.naver.maps.Marker({
          position: new window.naver.maps.LatLng(sd.la, sd.ln),
          map: m.map,
          zIndex: tier === "cheap" ? 30 : 20,
          icon: {
            content: buildRegionBubbleHtml({ sido: sd.nm, avg, cnt, tier }),
            anchor: new window.naver.maps.Point(40, 26),
          },
        });
        window.naver.maps.Event.addListener(mk, "click", () => {
          m.activePreset = `sido-${sd.nm}`;
          renderPresets();
          m.map.morph(new window.naver.maps.LatLng(sd.la, sd.ln), sd.nm === "서울" || sd.nm === "부산" || sd.nm === "대구" ? 12 : 11);
        });
        m.markers.push(mk);
      });
      return;
    }

    // 상세 병원 뷰: 현재 영역 내 최대 120개 병원 가격표 핀 표시 (저렴한 순 우선)
    const lowestPrice = filtered.length ? Math.min(...filtered.map((x) => x.price)) : 0;
    const toDraw = filtered.slice(0, 120);

    if (modePill) {
      modePill.textContent =
        filtered.length > 120
          ? `현재 지도 영역 ${filtered.length}곳 중 저렴한 상위 120곳 표시 · 지도를 확대하면 더 자세히 볼 수 있습니다`
          : `현재 지도 영역 병원 ${filtered.length}곳 표시 중`;
    }

    // Draw higher-priced first so cheaper & selected pins sit visually on top
    [...toDraw].reverse().forEach((entry) => {
      const { h, price, tier } = entry;
      const isLowest = price === lowestPrice && filtered.length >= 2;
      const isSelected = h.id === m.selectedHospId;
      const isHovered = h.id === m.hoveredHospId;
      const label = fmtMan(price);
      const mk = new window.naver.maps.Marker({
        position: new window.naver.maps.LatLng(h.la, h.ln),
        map: m.map,
        title: `${h.n} · ${fmtKrw(price)}`,
        zIndex: isSelected ? 500 : isHovered ? 400 : isLowest ? 250 : tier === "cheap" ? 150 : 100,
        icon: {
          content: buildPricePinHtml({ label, tier, isLowest, isSelected, isHovered }),
          anchor: new window.naver.maps.Point(34, 18),
        },
      });
      mk._entry = { h, price, tier, isLowest, label };
      window.naver.maps.Event.addListener(mk, "click", () => selectHospital(h.id, false));
      m.markers.push(mk);
      m.markerById.set(h.id, mk);
    });
  }

  function refreshMarkerActiveStates() {
    if (m.authFailed || !window.naver?.maps?.Point) return;
    m.markerById.forEach((mk, id) => {
      const { tier, isLowest, label } = mk._entry;
      const isSelected = id === m.selectedHospId;
      const isHovered = id === m.hoveredHospId;
      mk.setZIndex(isSelected ? 500 : isHovered ? 400 : isLowest ? 250 : tier === "cheap" ? 150 : 100);
      mk.setIcon({
        content: buildPricePinHtml({ label, tier, isLowest, isSelected, isHovered }),
        anchor: new window.naver.maps.Point(34, 18),
      });
    });
  }

  /* ---------- 5. KPI Summary, List, Regional Comparison & Detail Card ---------- */
  function renderSummaryStrip(filtered) {
    const meta = getItemMeta();
    const elCount = $("#map-stat-count");
    const elMin = $("#map-stat-min");
    const elAvg = $("#map-stat-avg");
    const elMax = $("#map-stat-max");
    const elCheapLegend = $("#map-legend-cheap");
    const elHighLegend = $("#map-legend-high");

    if (meta && elCheapLegend && elHighLegend) {
      elCheapLegend.textContent = `저렴 (≤ ${fmtMan(meta.p25)})`;
      elHighLegend.textContent = `고가 (> ${fmtMan(meta.p75)})`;
    }

    if (!filtered.length) {
      if (elCount) elCount.textContent = "0곳";
      if (elMin) elMin.textContent = "-";
      if (elAvg) elAvg.textContent = "-";
      if (elMax) elMax.textContent = "-";
      return;
    }

    const prices = filtered.map((x) => x.price);
    const minP = Math.min(...prices);
    const maxP = Math.max(...prices);
    const avgP = Math.round(prices.reduce((a, b) => a + b, 0) / prices.length);
    if (elCount) elCount.textContent = `${filtered.length.toLocaleString()}곳`;
    if (elMin) elMin.textContent = fmtKrw(minP);
    if (elAvg) elAvg.textContent = fmtKrw(avgP);
    if (elMax) elMax.textContent = fmtKrw(maxP);
  }

  function renderRegionCompareBars() {
    const wrap = $("#map-region-bars");
    if (!wrap || !m.data) return;
    const meta = getItemMeta();
    const sidos = (m.data.sidos || [])
      .filter((s) => s.avgs?.[m.activeItemCd])
      .map((s) => ({
        nm: s.nm,
        la: s.la,
        ln: s.ln,
        avg: s.avgs[m.activeItemCd],
        min: s.mins?.[m.activeItemCd] || s.avgs[m.activeItemCd],
        cnt: s.cnts?.[m.activeItemCd] || s.cnt,
      }))
      .sort((a, b) => a.avg - b.avg);

    if (!sidos.length) {
      wrap.innerHTML = `<p class="text-[12px] text-muted-foreground">지역 통계 데이터가 없습니다.</p>`;
      return;
    }

    const maxAvg = Math.max(...sidos.map((s) => s.avg));
    const minAvg = Math.min(...sidos.map((s) => s.avg));
    const natAvg = meta?.avg || Math.round(sidos.reduce((a, b) => a + b.avg, 0) / sidos.length);
    const gap = maxAvg - minAvg;

    const head = document.createElement("div");
    head.className = "mb-2.5 flex items-center justify-between gap-2 text-[12px]";
    head.innerHTML = `
      <span class="font-bold text-foreground">17개 시도 평균가 비교 <span class="font-normal text-muted-foreground">(저렴한 순)</span></span>
      <span class="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-bold text-emerald-700 tabular">지역 격차 ${fmtKrw(gap)}</span>
    `;

    const list = document.createElement("div");
    list.className = "space-y-1.5";
    sidos.forEach((sd, idx) => {
      const diffPct = natAvg ? Math.round(((sd.avg - natAvg) / natAvg) * 1000) / 10 : 0;
      const pctW = Math.max(18, Math.round((sd.avg / maxAvg) * 100));
      const barTone = idx < 4 ? "bg-emerald-500" : idx >= sidos.length - 3 ? "bg-rose-500" : "bg-blue-500";
      const diffCls = diffPct <= -3 ? "text-emerald-700" : diffPct >= 5 ? "text-rose-600" : "text-muted-foreground";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "group flex w-full cursor-pointer items-center gap-2 rounded-lg px-2 py-1 text-left transition-colors hover:bg-slate-100";
      btn.innerHTML = `
        <span class="w-9 shrink-0 text-[12px] font-semibold text-foreground">${esc(sd.nm)}</span>
        <div class="h-2 flex-1 overflow-hidden rounded-full bg-slate-100">
          <div class="h-full rounded-full ${barTone}" style="width:${pctW}%"></div>
        </div>
        <span class="w-14 shrink-0 text-right text-[12px] font-bold text-foreground tabular">${fmtMan(sd.avg)}원</span>
        <span class="w-12 shrink-0 text-right text-[11px] font-semibold ${diffCls} tabular">${diffPct > 0 ? "+" : ""}${diffPct.toFixed(1)}%</span>
      `;
      btn.addEventListener("click", () => {
        m.activePreset = `sido-${sd.nm}`;
        renderPresets();
        if (m.map && !m.authFailed && window.naver?.maps?.LatLng) {
          m.map.morph(new window.naver.maps.LatLng(sd.la, sd.ln), sd.nm === "서울" || sd.nm === "부산" || sd.nm === "대구" ? 12 : 11);
        } else {
          m.searchQuery = sd.nm;
          const inp = $("#map-search");
          if (inp) inp.value = sd.nm;
          updateViewportAndRender();
        }
      });
      list.appendChild(btn);
    });

    wrap.innerHTML = "";
    wrap.append(head, list);
  }

  function renderHospitalList(filtered) {
    const container = $("#map-hosp-list");
    if (!container) return;
    const meta = getItemMeta();
    const natAvg = meta?.avg || 0;
    container.innerHTML = "";

    if (!filtered.length) {
      container.innerHTML = `
        <div class="flex flex-col items-center gap-2 px-4 py-12 text-center">
          <i data-lucide="map-pin-off" class="size-6 text-muted-foreground" aria-hidden="true"></i>
          <p class="text-[13.5px] font-semibold text-foreground">현재 지도 영역에 조건에 맞는 병원이 없습니다</p>
          <p class="text-[12px] text-muted-foreground">지도를 축소하거나 필터를 해제해 다른 지역을 둘러보세요.</p>
          <button type="button" id="map-empty-reset" class="btn mt-2" data-variant="outline" data-size="sm">전국 비교로 이동</button>
        </div>`;
      container.querySelector("#map-empty-reset")?.addEventListener("click", () => jumpToPreset("all"));
      if (window.lucide) window.lucide.createIcons();
      return;
    }

    const lowestPrice = Math.min(...filtered.map((x) => x.price));
    const fragment = document.createDocumentFragment();

    filtered.slice(0, 80).forEach((entry, idx) => {
      const { h, price, maxPrice, tier } = entry;
      const diffPct = natAvg ? Math.round(((price - natAvg) / natAvg) * 1000) / 10 : 0;
      const isLowest = price === lowestPrice && filtered.length >= 2;
      const isSelected = h.id === m.selectedHospId;

      const tierPillCls =
        tier === "cheap"
          ? "bg-emerald-50 text-emerald-700 border-emerald-200"
          : tier === "high"
            ? "bg-rose-50 text-rose-700 border-rose-200"
            : "bg-blue-50 text-blue-700 border-blue-200";
      const diffText =
        diffPct <= -1
          ? `전국 평균 대비 ${diffPct.toFixed(1)}% 저렴`
          : diffPct >= 1
            ? `전국 평균 대비 +${diffPct.toFixed(1)}%`
            : "전국 평균 수준";

      const btn = document.createElement("button");
      btn.type = "button";
      btn.dataset.hospId = String(h.id);
      btn.className = `map-hosp-item w-full cursor-pointer border-b border-border px-4 py-3.5 text-left transition-colors hover:bg-slate-50 ${
        isSelected ? "bg-blue-50/70 ring-1 ring-inset ring-blue-300" : "bg-card"
      }`;
      btn.innerHTML = `
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1.5">
              <span class="text-[11px] font-bold text-muted-foreground tabular">#${idx + 1}</span>
              ${isLowest ? `<span class="rounded bg-emerald-600 px-1.5 py-0.5 text-[10px] font-bold text-white">영역 최저</span>` : ""}
              <span class="truncate text-[14px] font-bold text-foreground">${esc(h.n)}</span>
            </div>
            <p class="mt-0.5 truncate text-[12px] text-muted-foreground">${esc(h.sd)} ${esc(h.sg)} · ${esc(h.t)}</p>
          </div>
          <div class="shrink-0 text-right tabular">
            <p class="text-[15px] font-extrabold ${tier === "cheap" ? "text-emerald-700" : tier === "high" ? "text-rose-600" : "text-foreground"}">${fmtKrw(price)}</p>
            ${maxPrice > price ? `<p class="text-[10.5px] text-muted-foreground">~ ${fmtKrw(maxPrice)}</p>` : ""}
          </div>
        </div>
        <div class="mt-2 flex flex-wrap items-center gap-1.5">
          <span class="rounded-full border px-2 py-0.5 text-[11px] font-semibold tabular ${tierPillCls}">${diffText}</span>
          ${h.s24 ? `<span class="rounded-full bg-slate-100 px-2 py-0.5 text-[10.5px] font-semibold text-slate-700">실손24</span>` : ""}
          ${h.kh ? `<span class="rounded-full bg-indigo-50 px-2 py-0.5 text-[10.5px] font-semibold text-indigo-700">국가인증</span>` : ""}
        </div>
      `;
      btn.addEventListener("mouseenter", () => {
        m.hoveredHospId = h.id;
        refreshMarkerActiveStates();
      });
      btn.addEventListener("mouseleave", () => {
        if (m.hoveredHospId === h.id) {
          m.hoveredHospId = null;
          refreshMarkerActiveStates();
        }
      });
      btn.addEventListener("click", () => selectHospital(h.id, true));
      fragment.appendChild(btn);
    });

    container.appendChild(fragment);
  }

  function selectHospital(hospId, panMap = true) {
    const h = m.data?.hospitals?.find((x) => x.id === hospId);
    if (!h) return;
    m.selectedHospId = hospId;
    renderDetailCard(h);
    refreshMarkerActiveStates();

    // Highlight active item in list
    document.querySelectorAll(".map-hosp-item").forEach((el) => {
      const active = Number(el.dataset.hospId) === hospId;
      el.classList.toggle("bg-blue-50/70", active);
      el.classList.toggle("ring-1", active);
      el.classList.toggle("ring-inset", active);
      el.classList.toggle("ring-blue-300", active);
      if (active && !panMap) el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });

    if (panMap && m.map && !m.authFailed && window.naver?.maps?.LatLng) {
      const targetZoom = Math.max(m.map.getZoom(), 14);
      m.map.morph(new window.naver.maps.LatLng(h.la, h.ln), targetZoom);
    }
  }

  function renderDetailCard(h) {
    const card = $("#map-detail-card");
    if (!card) return;
    if (!h) {
      card.hidden = true;
      card.innerHTML = "";
      return;
    }

    const meta = getItemMeta();
    const pair = h.pr[m.activeItemCd];
    const price = pair ? pair[0] : 0;
    const maxPrice = pair ? pair[1] : price;
    const tier = getTier(price, meta);
    const natAvg = meta?.avg || 0;
    const sidoAvg = m.sidosByNm.get(h.sd)?.avgs?.[m.activeItemCd] || 0;
    const natDiff = natAvg ? price - natAvg : 0;
    const natPct = natAvg ? (natDiff / natAvg) * 100 : 0;
    const sidoDiff = sidoAvg ? price - sidoAvg : 0;

    const otherItems = Object.entries(h.pr || {})
      .filter(([cd]) => cd !== m.activeItemCd && m.itemsByCd.has(cd))
      .slice(0, 5);

    const naverSearchUrl = `https://map.naver.com/p/search/${encodeURIComponent(`${h.n} ${h.sg}`)}`;

    card.hidden = false;
    card.innerHTML = `
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0">
          <div class="flex flex-wrap items-center gap-1.5">
            <h3 class="truncate text-[16px] font-bold text-foreground">${esc(h.n)}</h3>
            <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-semibold text-muted-foreground">${esc(h.t)}</span>
            ${h.s24 ? `<span class="rounded bg-blue-50 px-1.5 py-0.5 text-[11px] font-semibold text-blue-700">실손24</span>` : ""}
            ${h.kh ? `<span class="rounded bg-indigo-50 px-1.5 py-0.5 text-[11px] font-semibold text-indigo-700">국가 급성기 인증</span>` : ""}
          </div>
          <p class="mt-0.5 text-[12px] text-muted-foreground">${esc(h.a || `${h.sd} ${h.sg}`)}</p>
        </div>
        <button type="button" id="map-detail-close" class="btn shrink-0" data-variant="ghost" data-size="icon-sm" aria-label="상세 닫기">
          <i data-lucide="x" aria-hidden="true"></i>
        </button>
      </div>

      <div class="mt-3 grid gap-2 rounded-xl bg-slate-50 p-3 sm:grid-cols-[auto_1fr] sm:items-center sm:gap-4">
        <div class="tabular">
          <p class="text-[11px] font-semibold text-muted-foreground">${esc(meta?.nm || "")} 공시가</p>
          <p class="text-[22px] font-extrabold leading-tight ${tier === "cheap" ? "text-emerald-700" : tier === "high" ? "text-rose-600" : "text-primary"}">${fmtKrw(price)}</p>
          ${maxPrice > price ? `<p class="text-[11px] text-muted-foreground">최고 ${fmtKrw(maxPrice)}</p>` : ""}
        </div>
        <div class="space-y-1 text-[12px] tabular">
          <p class="font-semibold ${natDiff <= 0 ? "text-emerald-700" : "text-rose-600"}">
            전국 평균(${fmtKrw(natAvg)}) 대비 ${natDiff <= 0 ? `${fmtKrw(Math.abs(natDiff))} 저렴 (${natPct.toFixed(1)}%)` : `${fmtKrw(natDiff)} 높음 (+${natPct.toFixed(1)}%)`}
          </p>
          ${
            sidoAvg
              ? `<p class="text-muted-foreground">${esc(h.sd)} 평균(${fmtKrw(sidoAvg)}) 대비 ${
                  sidoDiff <= 0 ? `${fmtKrw(Math.abs(sidoDiff))} 저렴` : `+${fmtKrw(sidoDiff)}`
                }</p>`
              : ""
          }
        </div>
      </div>

      ${
        otherItems.length
          ? `<div class="mt-2.5 flex flex-wrap items-center gap-1.5">
              <span class="text-[11px] font-semibold text-muted-foreground">이 병원 다른 항목:</span>
              ${otherItems
                .map(
                  ([cd, pr]) =>
                    `<button type="button" data-switch-item="${esc(cd)}" class="rounded-full border border-border bg-white px-2 py-0.5 text-[11px] font-medium text-foreground hover:border-primary hover:text-primary tabular">${esc(m.itemsByCd.get(cd).nm)} ${fmtMan(pr[0])}</button>`,
                )
                .join("")}
            </div>`
          : ""
      }

      <div class="mt-3.5 flex flex-wrap items-center gap-2">
        <button type="button" id="map-btn-silson" class="btn touch-44 flex-1" data-size="sm">
          <i data-lucide="calculator" aria-hidden="true"></i>
          실손 손익 바로 계산
        </button>
        <button type="button" id="map-btn-ask" class="btn touch-44 flex-1" data-variant="outline" data-size="sm">
          <i data-lucide="sparkles" aria-hidden="true"></i>
          AI에게 상세 비교 묻기
        </button>
        <a href="${naverSearchUrl}" target="_blank" rel="noopener noreferrer" class="btn touch-44" data-variant="ghost" data-size="sm">
          네이버 지도 ↗
        </a>
      </div>
    `;

    card.querySelector("#map-detail-close")?.addEventListener("click", () => {
      m.selectedHospId = null;
      renderDetailCard(null);
      refreshMarkerActiveStates();
    });
    card.querySelectorAll("[data-switch-item]").forEach((b) =>
      b.addEventListener("click", () => {
        setActiveItem(b.dataset.switchItem);
        renderDetailCard(h);
      }),
    );
    card.querySelector("#map-btn-silson")?.addEventListener("click", () => {
      onOpenSilson?.({
        cost: price,
        region: `${h.sd} ${h.sg}`,
        item: meta?.nm || "허리 MRI",
        hospitalName: h.n,
      });
    });
    card.querySelector("#map-btn-ask")?.addEventListener("click", () => {
      const prompt = `${h.sd} ${h.sg} ${h.n}의 ${meta?.nm || "허리 MRI"} 공시가 ${fmtKrw(price)}가 주변 병원 대비 적정한지 비교하고, 가상 4세대 실손(월 비급여 특약료 3만 원, 직전 1년 수령액 85만 원, 산정특례 미적용) 청구 손익을 분석해 줘.`;
      onAskAgent?.(prompt);
    });
    if (window.lucide) window.lucide.createIcons();
  }

  /* ---------- 6. Controls Rendering ---------- */
  function renderItemSelector() {
    const sel = $("#map-item-select");
    if (!sel || !m.data) return;
    sel.innerHTML = (m.data.items || [])
      .map(
        (it) =>
          `<option value="${esc(it.cd)}" ${it.cd === m.activeItemCd ? "selected" : ""}>${esc(it.nm)} (${it.cnt}곳 · 평균 ${fmtMan(it.avg)})</option>`,
      )
      .join("");
  }

  function setRegionPopoverOpen(open) {
    const pop = $("#map-region-popover");
    const trig = $("#map-region-trigger");
    const chev = $("#map-region-chevron");
    if (!pop || !trig) return;
    pop.hidden = !open;
    trig.setAttribute("aria-expanded", String(open));
    if (chev) chev.classList.toggle("rotate-180", open);
  }

  function renderPresets() {
    const activeObj = REGION_PRESETS.find((p) => p.id === m.activePreset);
    const curEl = $("#map-region-current");
    if (curEl) curEl.textContent = activeObj ? activeObj.label : "지역 선택";

    // 1. 데스크톱(xl+) 빠른 이동 칩 4개 (잘림 0)
    const inlineWrap = $("#map-region-presets");
    if (inlineWrap) {
      inlineWrap.innerHTML = "";
      INLINE_QUICK_IDS.forEach((id) => {
        const p = REGION_PRESETS.find((x) => x.id === id);
        if (!p) return;
        const b = document.createElement("button");
        b.type = "button";
        b.className = "chip";
        b.setAttribute("aria-pressed", String(p.id === m.activePreset));
        b.textContent = p.label;
        b.addEventListener("click", () => jumpToPreset(p.id));
        inlineWrap.appendChild(b);
      });
    }

    // 2. 팝오버 — 주요 권역 4곳
    const hubsWrap = $("#map-region-hubs");
    if (hubsWrap) {
      hubsWrap.innerHTML = "";
      QUICK_HUBS.forEach((p) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "region-grid-btn justify-center text-center";
        b.setAttribute("aria-pressed", String(p.id === m.activePreset));
        b.textContent = p.label;
        b.addEventListener("click", () => {
          setRegionPopoverOpen(false);
          jumpToPreset(p.id);
        });
        hubsWrap.appendChild(b);
      });
    }

    // 3. 팝오버 — 전국 17개 시도 전체 + 현재 선택 항목 평균가·저렴/고가 점 표시
    const sidosWrap = $("#map-region-sidos");
    if (sidosWrap) {
      const avgs = ALL_17_SIDOS.map((p) => m.sidosByNm.get(p.sido)?.avgs?.[m.activeItemCd] || 0)
        .filter((v) => v > 0)
        .sort((a, b) => a - b);
      const q25 = avgs[Math.floor((avgs.length - 1) * 0.25)] || 0;
      const q75 = avgs[Math.floor((avgs.length - 1) * 0.75)] || 0;

      sidosWrap.innerHTML = "";
      ALL_17_SIDOS.forEach((p) => {
        const sd = m.sidosByNm.get(p.sido);
        const avg = sd?.avgs?.[m.activeItemCd] || 0;
        const cnt = sd?.cnts?.[m.activeItemCd] || sd?.cnt || 0;
        const dotCls = !avg
          ? "bg-slate-300"
          : avg <= q25
            ? "bg-emerald-500"
            : avg > q75
              ? "bg-rose-500"
              : "bg-blue-500";
        const b = document.createElement("button");
        b.type = "button";
        b.className = "region-grid-btn justify-between";
        b.setAttribute("aria-pressed", String(p.id === m.activePreset));
        b.innerHTML = `
          <span class="flex items-center gap-1.5 font-semibold">
            <span class="size-2 shrink-0 rounded-full ${dotCls}" aria-hidden="true"></span>
            <span>${esc(p.label)}</span>
          </span>
          <span class="text-[11px] font-medium opacity-80 tabular">${avg ? fmtMan(avg) : `${cnt}곳`}</span>
        `;
        b.addEventListener("click", () => {
          setRegionPopoverOpen(false);
          jumpToPreset(p.id);
        });
        sidosWrap.appendChild(b);
      });
    }
  }

  function jumpToPreset(presetId) {
    const p = REGION_PRESETS.find((x) => x.id === presetId);
    if (!p) return;
    m.activePreset = p.id;
    m.searchQuery = "";
    const inp = $("#map-search");
    if (inp) inp.value = "";
    renderPresets();

    if (m.map && !m.authFailed && window.naver?.maps?.LatLng) {
      m.map.morph(new window.naver.maps.LatLng(p.lat, p.lng), p.zoom);
      setTimeout(() => updateViewportAndRender(), 260);
    } else {
      updateViewportAndRender();
    }
  }

  function setActiveItem(cd) {
    if (!m.itemsByCd.has(cd)) return;
    m.activeItemCd = cd;
    const sel = $("#map-item-select");
    if (sel) sel.value = cd;
    renderPresets();
    renderRegionCompareBars();
    updateViewportAndRender();
  }

  function updateViewportAndRender() {
    if (!m.data) return;
    const zoom = m.map && !m.authFailed ? m.map.getZoom() : 12;
    const isNationalZoom = zoom <= 9 && !m.searchQuery.trim();
    const filtered = getFilteredHospitals(!isNationalZoom);
    m.visibleHospitals = filtered;
    renderSummaryStrip(filtered);
    renderHospitalList(filtered);
    renderMapMarkers(filtered);
  }

  function bindControlsOnce() {
    if (m.initialized) return;
    m.initialized = true;

    $("#map-item-select")?.addEventListener("change", (e) => setActiveItem(e.target.value));
    $("#map-sort-select")?.addEventListener("change", (e) => {
      m.sortBy = e.target.value;
      updateViewportAndRender();
    });

    // Region Picker Popover open/close + click-outside + Escape
    $("#map-region-trigger")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const pop = $("#map-region-popover");
      if (pop) setRegionPopoverOpen(pop.hidden);
    });
    $("#map-region-close")?.addEventListener("click", () => setRegionPopoverOpen(false));
    document.addEventListener("click", (e) => {
      const pop = $("#map-region-popover");
      const trig = $("#map-region-trigger");
      if (pop && !pop.hidden && !pop.contains(e.target) && !trig?.contains(e.target)) {
        setRegionPopoverOpen(false);
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") setRegionPopoverOpen(false);
    });

    let searchTimer = null;
    $("#map-search")?.addEventListener("input", (e) => {
      m.searchQuery = e.target.value || "";
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        const hits = getFilteredHospitals(false);
        if (m.searchQuery.trim() && hits.length && m.map && !m.authFailed) {
          const top = hits[0].h;
          m.map.morph(new window.naver.maps.LatLng(top.la, top.ln), hits.length === 1 ? 15 : 12);
        }
        updateViewportAndRender();
      }, 180);
    });

    const toggleBind = (id, key) => {
      const btn = $(id);
      if (!btn) return;
      btn.setAttribute("aria-pressed", String(m[key]));
      btn.addEventListener("click", () => {
        m[key] = !m[key];
        btn.setAttribute("aria-pressed", String(m[key]));
        updateViewportAndRender();
      });
    };
    toggleBind("#map-filter-cheap", "onlyCheap");
    toggleBind("#map-filter-s24", "onlyS24");
    toggleBind("#map-filter-koiha", "onlyKoiha");
    toggleBind("#map-filter-no-special", "excludeSpecial");

    $("#map-toggle-regions")?.addEventListener("click", () => {
      m.showRegionCompare = !m.showRegionCompare;
      $("#map-toggle-regions").setAttribute("aria-pressed", String(m.showRegionCompare));
      const box = $("#map-region-bars");
      if (box) box.hidden = !m.showRegionCompare;
    });

    $("#map-btn-national")?.addEventListener("click", () => jumpToPreset("all"));

    $("#map-btn-locate")?.addEventListener("click", () => {
      if (!navigator.geolocation) {
        onToast?.("브라우저 위치 서비스를 지원하지 않습니다.");
        return;
      }
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          if (m.map && !m.authFailed) {
            m.activePreset = "";
            renderPresets();
            m.map.morph(new window.naver.maps.LatLng(pos.coords.latitude, pos.coords.longitude), 13);
            onToast?.("현재 위치 주변 병원으로 이동했습니다.");
          }
        },
        () => onToast?.("위치 권한이 허용되지 않았습니다. 상단 지역 버튼을 이용해 주세요."),
        { timeout: 6000 },
      );
    });
  }

  /* ---------- Public API ---------- */
  return {
    setClientId(clientId) {
      m.clientId = (clientId || "").trim();
    },
    async activate() {
      bindControlsOnce();
      try {
        await loadMapData();
      } catch {
        setStatusOverlay(`<p class="text-[13px] font-medium text-rose-700">병원 지도 데이터를 불러오지 못했습니다.</p>`, true);
        return;
      }

      if (!m.clientId) {
        setStatusOverlay(
          `<div class="space-y-1 text-left">
            <p class="font-bold text-slate-900">네이버 지도 Client ID 설정 대기 중</p>
            <p class="text-[12.5px] text-slate-600">서버 환경변수 <code>NCP_MAP_CLIENT_ID</code>가 설정되면 실시간 네이버 지도가 활성화됩니다. 좌측 가격 리스트와 지역 비교는 지금도 이용 가능합니다.</p>
          </div>`,
          false,
        );
        updateViewportAndRender();
        return;
      }

      const ok = await loadNaverMapsSdk(m.clientId);
      if (ok && !m.authFailed) {
        setStatusOverlay("");
        initNaverMapInstance();
        requestAnimationFrame(() => {
          if (m.map && window.naver?.maps?.Event) {
            window.naver.maps.Event.trigger(m.map, "resize");
          }
          updateViewportAndRender();
        });
      } else {
        updateViewportAndRender();
      }
    },
    resize() {
      if (m.map && window.naver?.maps?.Event) {
        window.naver.maps.Event.trigger(m.map, "resize");
      }
    },
  };
}
