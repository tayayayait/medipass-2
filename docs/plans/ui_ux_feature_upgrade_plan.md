# 병원비패스(MediPass) UI/UX 및 실사용 기능 고도화 계획서

> **대상 프로젝트:** `C:\Users\dbcdk\.gemini\antigravity\scratch\medipass`  
> **제약 조건 준수:** 운영 비용 **0원** · 허용 오픈소스 라이선스(**GPL 0건**) · 기존 `pytest 23/23` & Warm `0.63초` 응답 성능 보존 · **12월 4일 빌더 오픈 일정 호환**

---

## 1. 현재 프로그램 정밀 감사 (UI/UX · 기능 병목 진단)

현재 구현된 [demo.html](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/static/demo.html), [api_server.py](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/adapters/api_server.py), [pipeline.py](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/core/pipeline.py)를 실제 사용자와 심사위원 관점에서 점검한 결과, 핵심 백엔드·MCP 엔진은 완성도가 높으나 **프론트엔드 인터랙션과 실생활 의사결정 보조 기능**에 아래 7가지 공백이 확인되었습니다.

| 영역 | 현재 상태 (코드 근거) | 실제 사용자 불편 / 개선 기회 |
| :--- | :--- | :--- |
| **항목 탐색** | [demo.html#L64-L66](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/static/demo.html#L64-L66) 자유 텍스트 `<input>`만 제공 | DB에 **심평원 공식 943개 코드**가 이미 있는데 사용자가 항목명을 직접 외워서 쳐야 함 |
| **지도–병원 연동** | [demo.html#L353-L370](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/static/demo.html#L353-L370) 병원 카드 클릭 이벤트 없음 | 2~5순위 병원을 눌러도 지도가 이동하지 않고, **1순위 병원 가격으로만 실손 계산이 고정**됨 |
| **할증 직관성** | [demo.html#L331-L335](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/static/demo.html#L331-L335) 등급 변동을 1줄 텍스트로만 표기 | 핵심 가치인 **4세대 100·150·300만 원 할증 절벽**과 "몇 회까지 청구하면 이득인지"가 한눈에 안 보임 |
| **다회차·묶음 시술** | [silson_engine.py](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/core/silson_engine.py) 단건(1회) 금액만 계산 | 실제 도수치료·체외충격파는 **5~10회 패키지**가 흔하며, 분할 청구 전략 계산이 필요 |
| **비교·필터링** | 고정 5개 목록만 단순 나열 | 거리순·최저가순·1등급순 정렬, MRI 보유/주차 가능 필터, **2~3곳 나란히 비교** 부재 |
| **행동 연결** | 전화번호·주소 단순 텍스트 출력 | 병원 전화 확인 대본 복사, 네이버 지도 길찾기, 가족 카톡 공유용 요약 이미지 저장 부재 |
| **크래프트·접근성** | Pretendard 웹폰트 미로드, SVG 아이콘 없음, 오류 시 `alert()` 사용([demo.html#L409](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/src/medipass/static/demo.html#L409)), `<label for>` 누락, 제출 중 중복 클릭 미방지 | 의료 서비스 주 이용층(30~60대·부모님 세대)을 위한 가독성·접근성(WCAG 2.1 AA) 강화 필요 |

---

## 2. Find Skills 및 GitHub 오픈소스 선정 결과

### 2.1 선정 스킬 (`Find Skills` CLI 탐색 + 기존 설치 스킬)

`npx skills find`로 실제 에코시스템(`skills.sh`)을 검색하여, 현재 설치된 스킬과 시너지가 가장 큰 스킬을 선별했습니다.

| 구분 | 스킬 식별자 (`skills.sh`) | 설치 수 | 병원비패스 적용 역할 |
| :--- | :--- | :---: | :--- |
| **기존 보유 (즉시 활성)** | `ui-ux-pro-max` (`nextlevelbuilder/ui-ux-pro-max-skill`) | 482.5K | 헬스케어·핀테크 대시보드 디자인 토큰, 4.5:1 명도 대비, 44px 터치 타깃, SVG 아이콘 표준 |
| **기존 보유 (즉시 활성)** | `frontend-design` | — | 탈-템플릿(Anti-AI-Slop) 시그니처 비주얼, 타이포그래피·모션·정보 위계 디렉션 |
| **기존 보유 (즉시 활성)** | `Web Design Guidelines` (`vercel-labs/agent-skills`) | 926.6K | 폼·포커스·키보드 내비게이션·반응형 레이아웃 체크리스트 |
| **기존 보유 (즉시 활성)** | `a11y-debugging` (Chrome DevTools MCP) | — | 구현 후 실브라우저 접근성·대비·ARIA 자동 감사 |
| **신규 추천 1** | `addyosmani/web-quality-skills@accessibility` | 76.4K | Chrome 팀 Addy Osmani의 WCAG 2.1 AA·스크린리더·시맨틱 폼 기준 적용 |
| **신규 추천 2** | `pbakaus/impeccable@impeccable` | 449K | 대시보드 여백·카드 위계·인터랙션 디테일 최종 폴리싱 |
| **신규 추천 3** | `anthropics/knowledge-work-plugins@build-dashboard` | 10K | 의사결정 중심 KPI·차트·비교 매트릭스 정보 구조화 |

> [!TIP]
> 신규 추천 스킬 3종은 아래 명령으로 즉시 글로벌 설치할 수 있습니다(승인 시 자동 설치 가능).
> ```bash
> npx skills add addyosmani/web-quality-skills@accessibility -g -y
> npx skills add pbakaus/impeccable@impeccable -g -y
> npx skills add anthropics/knowledge-work-plugins@build-dashboard -g -y
> ```

---

### 2.2 선정 GitHub 오픈소스 스택 (No-Build 경량 · 100% 허용 라이선스)

> [!IMPORTANT]
> **아키텍처 판단 (Why No-Build CDN ESM?):** React/Vite로 프론트엔드를 전면 재작성하면 빌드 파이프라인과 Docker 이미지 크기가 늘어 12월 4일 빌더 연동 일정과 무료 티어 콜드스타트에 불리합니다. 기존 FastAPI 단일 서빙 구조를 유지하면서 **검증된 GitHub 경량 오픈소스 7종**만 조합하면 **빌드 비용 0 · 라이선스 충돌(GPL) 0건 · 1~2일 내 상용급 UI/UX 완성**이 가능합니다.

| 영역 | GitHub 오픈소스 | Stars | 라이선스 | 구체적 적용 위치 |
| :--- | :--- | :---: | :---: | :--- |
| **한글 타이포** | [orioncactus/pretendard](https://github.com/orioncactus/pretendard) | ~3.7k | **OFL-1.1** | Pretendard Variable 웹폰트 실제 로드 + 금액/점수 `tabular-nums` 정렬 |
| **SVG 아이콘** | [lucide-icons/lucide](https://github.com/lucide-icons/lucide) | ~26k | **ISC / MIT** | 병원·MRI·주차·전화·길찾기·보험 경고·체크리스트 24px 일관 SVG 아이콘 |
| **데이터 차트** | [chartjs/Chart.js](https://github.com/chartjs/Chart.js) | ~67.8k | **MIT** | ① 4세대 실손 1~5등급 할증 절벽 누적 막대 차트 ② 병원별 가격 범위 vs 지역 평균 비교 차트 |
| **한글 초성 검색** | [toss/es-hangul](https://github.com/toss/es-hangul) | ~1.9k | **MIT** | `"ㅎㄹ"`, `"ㄷㅅㅊㄹ"` 초성 입력만으로 943개 심평원 비급여 코드 즉시 자동완성 |
| **오타 허용 검색** | [krisk/Fuse](https://github.com/krisk/Fuse) | ~20.5k | **Apache-2.0** | 943개 카탈로그·병원명·진료과목 오타·동의어 퍼지 검색 및 필터링 |
| **토스트 알림** | [apvarun/toastify-js](https://github.com/apvarun/toastify-js) | ~2.5k | **MIT** | `alert()` 완전 제거 → 복사 완료·병원 기준 재계산·오류 안내 비침습 토스트 |
| **이미지 공유** | [bubkoo/html-to-image](https://github.com/bubkoo/html-to-image) | ~7.3k | **MIT** | 가족·부모님 카카오톡 공유용 **'병원비패스 사전검증 결과 카드 PNG 저장'** 원클릭 |

*(※ 상태 관리 규모가 커질 경우 [alpinejs/alpine](https://github.com/alpinejs/alpine) (MIT, ~32k stars)을 선택 도입하되, 우선순위는 바닐라 ES 모듈 구조화로 유지보수성과 로딩 속도를 극대화합니다.)*

---

## 3. 개선 아키텍처 흐름

```mermaid
flowchart LR
    U["사용자 입력<br/>(초성 자동완성 · 카테고리 칩 · What-If 슬라이더)"] --> FE["고도화 /demo UI<br/>(Pretendard · Lucide · Chart.js · es-hangul · Fuse.js)"]
    FE -->|"/api/v1/catalog/search (<5ms)"| CAT["SQLite 943코드<br/>사전색인"]
    FE -->|"/api/v1/precheck (0.63s)"| PIPE["MediPass 원샷 파이프라인<br/>(HIRA 4-API + NCP Maps)"]
    FE -->|"/api/v1/silson/simulate (<10ms)<br/>병원 클릭 · 횟수 슬라이더"| SIL["Decimal 1원 단위 실손 엔진<br/>(+ 다회차 최적 분할청구 계산)"]
    PIPE --> SYNC["양방향 연동 뷰<br/>(네이버 지도 핀 ↔ 병원 카드 ↔ 2~3곳 비교 매트릭스)"]
    SIL --> CHART["Chart.js 할증 절벽 게이지<br/>+ 전화 대본 복사 · 길찾기 · PNG 저장"]
    PIPE -.->|"동일 코어 공유"| MCP["Remote MCP /mcp<br/>(12/4 빌더 에이전트 연동)"]
```

---

## 4. 구체적 개선 항목 및 작업 우선순위 (P0 → P2)

### 🔥 P0 — 실사용 임팩트 최대화 & 핵심 기능 확장 (최우선 · 12/2 진행 권장)

1. **[P0-1 | 백엔드·MCP] 다회차 시술 시뮬레이션 & '100만 원 할증 회피 최적 청구 횟수 계산기'**
   - **문제:** 도수치료·체외충격파·증식치료는 보통 5~10회 패키지로 처방되지만 현재는 1회 금액만 계산.
   - **개선:** `SilsonSimulationInput` 및 `medipass_simulate_silson_claim` MCP 도구에 선택 파라미터 `session_count: int = 1` 추가(기본값 1 유지로 기존 23개 테스트 및 기획서 시나리오 100% 하위 호환).
   - **킬러 출력:** `session_count > 1`이면서 3등급(+100% 할증) 이상 진입 시, **할증 경계(999,999원) 직전까지 최대 몇 회만 청구하고 나머지를 자비 부담하면 순이익이 극대화되는지(`optimal_claim_sessions`, `optimal_net_benefit_krw`)**를 Python `Decimal`로 100% 결정론적 산출.
2. **[P0-2 | 백엔드·UX] 심평원 943개 공식 비급여 카탈로그 검색 API + 한글 초성 자동완성**
   - `GET /api/v1/catalog/search?q=...` 및 인기 카테고리 칩(`MRI·CT`, `도수·충격파`, `내시경`, `예방접종`, `치과·임플란트`) 추가.
   - 프론트엔드에 `toss/es-hangul` + `krisk/Fuse` 결합으로 `"ㅎㄹ"` → `허리 MRI (HE1110000)`, `"ㄷㅅ"` → `도수치료 (MX1220000)` 즉시 제안 + 전국 평균가 미리보기.
3. **[P0-3 | UI/UX 핵심] 병원 카드 ↔ 네이버 지도 양방향 동기화 + 클릭한 병원 기준 실손 즉시 재계산**
   - 병원 카드 클릭 시 ① 지도 `panTo` 이동 + 활성 핀 강조 + InfoWindow 오픈, ② **`/api/v1/silson/simulate`를 10ms 내 재호출해 클릭한 병원 가격 기준으로 실손 판정 카드 실시간 갱신**(최저가 / 대표가 / 최고가 3단 토글 포함).
   - 지도 핀 클릭 시 우측 해당 병원 카드 자동 스크롤 + 강조 테두리 표시.
4. **[P0-4 | 데이터 시각화] `Chart.js` 4세대 실손 1~5등급 할증 절벽 차트 & What-If 슬라이더**
   - 현재 누적 수령액(파랑) + 이번 청구 예상 수령액(에메랄드/로즈)을 **100만(+100%) · 150만(+200%) · 300만(+300%) 기준선** 위에 누적 막대로 시각화.
   - 치료 횟수(1~15회)·월 비급여료·올해 누적 수령액 슬라이더 조작 시 차트와 판정 배지(`CLAIM_RECOMMENDED` ↔ `SKIP_CLAIM` ↔ `EXEMPT_CLAIM`)가 즉각 반응.

---

### ⚡ P1 — 디자인 시스템 고도화 · 실생활 행동 연결 · 접근성 (차순위 · 12/2~12/3)

5. **[P1-1 | 디자인 시스템] `Pretendard` + `Lucide` + 스켈레톤·토스트 리뉴얼**
   - `Pretendard Variable` 웹폰트 로드, 금액·절감률 `font-variant-numeric: tabular-nums` 적용.
   - `Lucide` SVG 아이콘 전면 적용, Shimmer 스켈레톤 로딩 UI, `Toastify` 알림(`alert()` 제거), 요청 중 버튼 비활성화·로딩 스피너 적용.
   - 첫 접속 시 빈 점선 박스 대신 **즉시 대표 시나리오 안내 배너 + 인기 진료 퀵 카드** 제공.
6. **[P1-2 | 실생활 유틸리티] 병원 선택 후 3종 원클릭 행동 버튼 + 인터랙티브 체크리스트**
   - **병원 전화 문의 대본 복사**: 병원명·항목명·공시가를 자동 삽입한 질문 스크립트 클립보드 복사 (*"안녕하세요, 심평원 공시 기준 허리 MRI 일반 45만 원 확인했는데 조영제·판독료 포함 총액과 당일 촬영 가능 여부 알 수 있을까요?"*).
   - **네이버 지도 길찾기** 새 탭 딥링크 + 모바일 `tel:` 전화 걸기 버튼.
   - **`html-to-image` 결과 카드 PNG 저장**: 부모님·가족에게 카카오톡으로 전송할 수 있는 깔끔한 1장 요약 이미지 다운로드.
   - **체크 가능한 서류·사전확인 체크리스트** (`localStorage` 상태 유지).
7. **[P1-3 | 탐색·비교] 정렬·필터 바 + 2~3개 병원 나란히 비교 매트릭스**
   - 정렬(`추천점수순` / `최저가순` / `거리순` / `적정성 1등급순`) + 필터(`MRI/필수장비 보유` / `주차 가능` / `일반 민간병원만`).
   - 병원 카드의 `비교 담기` 체크(최대 3곳) → 하단 플로팅 바 클릭 시 **가격·절감액·전문의·장비·1등급·주차·예상 실손 순손익** 나란히 비교 모달 오픈.
8. **[P1-4 | 접근성·반응형] WCAG 2.1 AA 품질 게이트**
   - 모든 폼 `<label for>`, `aria-live="polite"`, 키보드 포커스 링(`focus-visible:ring-2`), 44×44px 터치 타깃, `prefers-reduced-motion`, 375px 모바일·1440px 데스크톱 전 구간 무결점 점검.

---

### 🚀 P2 — 심사위원 투명성 & 공모전 제출물 동기화 (마무리 · 12/3~12/4)

9. **[P2-1 | 심사 투명성] 접이식 '검증 근거 & MCP 데이터 트레이스' 드로어**
   - 일반 사용자는 깔끔한 결과만 보고, 심사위원이 원할 때만 펼쳐 **심평원 4-API 출처·`ykiho`·`audit_hash`·원본 JSON·결정론적 수식 내역**을 1초 만에 검증 가능.
10. **[P2-2 | 제출 PDF 동기화]**
    - [evidence.html](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/docs/pdf_src/evidence.html)에 신규 적용 오픈소스(`Pretendard`, `Lucide`, `Chart.js`, `es-hangul`, `Fuse.js`, `Toastify`, `html-to-image`) 라이선스 행 추가.
    - 고도화된 `/demo` 화면을 재캡처해 [proposal.html](file:///C:/Users/dbcdk/.gemini/antigravity/scratch/medipass/docs/pdf_src/proposal.html) 반영 후 `build_submission_pdfs.py`로 PDF 2종 재생성.

---

## 5. 파일별 구현 로드맵 및 검증 계획

### 변경 예정 파일 맵
| 단계 | 대상 파일 | 변경 내용 |
| :---: | :--- | :--- |
| **Step 1** | `src/medipass/core/models.py`<br>`src/medipass/core/silson_engine.py`<br>`src/medipass/adapters/mcp_server.py` | `session_count` 다회차 계산 및 `optimal_claim_sessions` 분할청구 최적화 로직 추가(기본값 1, 하위 호환 100%) |
| **Step 2** | `src/medipass/core/catalog.py`<br>`src/medipass/adapters/api_server.py` | `GET /api/v1/catalog/search` 및 인기 카테고리 API 추가, `POST /api/v1/silson/simulate` 다회차 확장 |
| **Step 3** | `src/medipass/static/demo.html`<br>`src/medipass/static/demo.js` *(신규 분리)* | 디자인 시스템 전면 리뉴얼, `Pretendard`·`Lucide`·`Chart.js`·`es-hangul`·`Fuse.js`·`Toastify`·`html-to-image` 연동, 양방향 지도 동기화, 비교 모달, 전화 대본·PNG 저장 |
| **Step 4** | `tests/test_silson_engine.py`<br>`tests/test_pipeline.py` | 다회차 최적 분할청구 경계값 테스트 + 카탈로그 검색 API 테스트 + 정적 자원 서빙 보안 테스트 추가 |
| **Step 5** | `docs/pdf_src/evidence.html`<br>`docs/pdf_src/proposal.html` | 신규 MIT/ISC/Apache/OFL 라이선스 증빙 표 업데이트 + 리뉴얼 UI 스크린샷 교체 및 PDF 2종 재빌드 |

### 검증 게이트 (구현 후 필수 통과 기준)
- [ ] **백엔드·MCP 회귀 테스트:** `uv run ruff check .` 경고 0건 + `uv run pytest -v` 전 테스트 통과(기존 23종 + 신규 6종 이상)
- [ ] **라이브 성능 유지:** `scripts/run_benchmark.py` 40종 100% + 50회 재실행 100% 일치 + Warm 응답 `< 1.0초` 유지
- [ ] **실브라우저 시각·접근성 QA:** `browser` subagent로 데스크톱(`1360×860`) 및 모바일(`390×844`) 전 인터랙션(초성 검색, 병원 클릭→지도·실손 재계산, 슬라이더 차트, 2~3곳 비교 모달, PNG 저장, 콘솔/네트워크 에러 0건) 검증
- [ ] **보안 점검:** Client Secret 미노출, `innerHTML` XSS 방지(텍스트 이스케이프 함수 적용), PDF/문서 내 시크릿 유출 0건

---

## 6. 사용자 확인 필요 사항 (구현 착수 전 결정)

1. **구현 범위 선택:** **P0 + P1 + P2 전체**를 한 번에 진행할까요, 아니면 먼저 **P0(핵심 실사용 기능·차트·지도 연동)**만 빠르게 구현해 보실까요?
2. **신규 추천 스킬 3종 설치 여부:** `npx skills find`로 찾은 `accessibility`(Addy Osmani), `impeccable`, `build-dashboard` 스킬을 글로벌 설치(`npx skills add ... -g -y`) 후 구현에 바로 적용할까요?
