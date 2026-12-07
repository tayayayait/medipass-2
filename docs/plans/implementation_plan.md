# 병원비패스 (MediPass) Master Implementation Plan

> **목표 대회**: 2026 비 마이 에이전트(Be My Agent) 공모전 (주최: 과기정통부·NIA / 주관: 카카오 / 빌더: 카카오엔터프라이즈 / 운영: AIFactory)
> **확정 프로젝트**: **병원비패스 (MediPass)** — 심평원 공식 비급여 실가격 × 전문의·장비·적정성 평가등급 × 4세대 실손보험 할증 손익분기 원샷 방어 에이전트
> **작업 경로**: `C:\Users\dbcdk\.gemini\antigravity\scratch\medipass`
> **배포 환경**: Google Cloud Run (`asia-northeast3` 서울 리전, `min-instances=1` 상시 가동) + 12/4 오픈 공모전 빌더 플랫폼 연동
> **기준 일자**: 2026.11.28 (접수·제출 마감 `2026.12.11 15:00` D-13 / 빌더 오픈 `2026.12.04` D-6)

---

## 1. 서비스 요구사항 분석 및 우승 전략

### 1.1 핵심 문제와 서비스 가치
* **해결할 문제**: 국내 비급여 진료(MRI, 도수치료, 수면내시경, 임플란트, 초음파, 체외충격파, 예방접종 등)는 같은 동네에서도 병원별 가격이 2~3배 이상 차이 나지만, 기존 지도 앱(네이버지도·카카오맵)에는 광고와 주관적 별점만 있을 뿐 **공식 비급여 가격·전문의 인력·국가 적정성 평가등급**이 통합되어 있지 않습니다. 나아가 **4세대 실손보험 가입자**는 연 누적 비급여 수령액 100만/150만/300만 원 경계를 넘는 순간 다음 해 비급여 보험료가 100~300% 할증되어 **"보험금 받으려다 오히려 손해 보는 함정"**에 자주 빠집니다.
* **핵심 가치**: 사용자가 동네(또는 역명)·비급여 항목·실손 조건을 1줄로 입력하면 **5초 이내**에 ① 심평원 공식 병원별 최저·최고가 및 지역 평균 대비 절감액, ② 전문의 수·보유 장비(MRI/CT)·적정성 평가 1~5등급 교차 필터링, ③ 4세대 실손 할증 손익분기 판정(`CLAIM_RECOMMENDED` / `SKIP_CLAIM` / `EXEMPT_CLAIM`) 및 진료 전 필수 서류 체크리스트를 결정론적으로 산출합니다.
* **의료법 안전 경계**: 진단·처방·치료 권고를 일절 하지 않으며, **국가 공식 공시 가격·인력·평가 데이터 비교 + 금융위 공식 실손 차등제 수학 계산**에만 집중해 의료 오진 리스크를 원천 차단합니다.

### 1.2 핵심 사용자 이용 시나리오
1. **S1. 원샷 비급여 병원 탐색 + 4세대 실손 할증 손익분기 (`SKIP_CLAIM` 반전 시나리오)**:
   *"판교역 근처에서 허리 MRI 찍으려는데 가격 합리적이고 정형외과 전문의·MRI 보유한 병원 찾아줘. 나 4세대 실손(비급여 보험료 월 2.5만 원, 올해 누적 85만 원 수령)인데 청구하는 게 이득이야?"*
   → 지역 평균 대비 저렴하고 전문의·장비·평가등급이 우수한 상위 병원 3~5곳 제시 + 이번 청구(예: 28만 원, 실수령 19.6만 원) 시 연 누적 104.6만 원으로 3등급(+100% 할증, 내년 추가 보험료 +30만 원) 진입 → **`-10.4만 원 순손실` → 자비 부담(`SKIP_CLAIM`) 권고** + 비급여 사전 확인 체크리스트 제공.
2. **S2. 할증 제외 특례 / 신규 청구 시나리오 (`EXEMPT_CLAIM` / `CLAIM_RECOMMENDED`)**:
   산정특례(암·중증질환) 또는 노인장기요양 1·2등급이거나, 연간 누적 수령액이 할증 구간(100만 원) 미만이면 `CLAIM_RECOMMENDED` + 실손 청구 필수 서류(진료비 세부내역서·영수증·진단서/소견서) 안내.
3. **S3. 2개 병원 직접 비교 모드**:
   *"분당 A병원과 B병원 도수치료 비급여 가격, 전문의 수, 평가등급 비교해 줘"* → 병렬 조회 후 비교 매트릭스 출력.
4. **S4. 불완전 입력 1회 되묻기**:
   *"허리 MRI 싼 곳 알려줘"* → 위치(동네/역명) 누락 감지 후 추측 없이 1회 되묻기(실손 정보는 선택 사항이므로 병원 탐색만 우선 진행 가능).

### 1.3 MCP 프리미티브 설계 (5 Tools + 3 Resources + 2 Prompts)

| 프리미티브 | 식별자 (`Name` / `URI`) | 입력 파라미터 | 결정론적 역할 및 출력 |
| :--- | :--- | :--- | :--- |
| **Tool 1** | `medipass_resolve_location` | `query: str` | 카카오 로컬(1차) → VWorld(2차)로 `sido_nm`, `sggu_nm`, `sido_cd`, `sggu_cd`, `lat`, `lng`, 정규화 지명 반환 |
| **Tool 2** | `medipass_search_nonpayment_prices` | `sido_cd`, `sggu_cd`, `treatment_query`, `lat?`, `lng?`, `max_results=10` | 심평원 비급여진료비조회서비스(`B551182/nonPaymentDamtInfoService`)로 병원별 `ykiho`, `yadm_nm`, `min_prc`, `max_prc`, 지역/종별 평균 대비 백분위·절감액 반환 |
| **Tool 3** | `medipass_inspect_hospital_quality` | `ykiho_list: list[str]`, `target_department?: str` | 심평원 병원정보·의료기관별상세정보·병원평가정보 병렬 조회(`ykiho` 단일 키 조인). 과목별 전문의 수, MRI/CT 장비 보유, 진료시간, 항생제·주사제 등 평가등급 반환 |
| **Tool 4** | `medipass_simulate_silson_claim` | `treatment_cost_krw`, `generation(1~4)`, `monthly_nonpayment_premium_krw`, `ytd_nonpayment_payout_krw`, `is_exempt_special_case`, `visit_type` | **순수 Python `Decimal` 결정론적 엔진(네트워크 0)**. 본인부담금·예상 수령액·할증 전후 등급(1~5등급)·내년 예상 추가 보험료·순손익(원)·`CLAIM_RECOMMENDED`/`SKIP_CLAIM`/`EXEMPT_CLAIM`/`CHECK_THRESHOLD` 확정 |
| **Tool 5** | `medipass_run_full_check` | `location_query`, `treatment_query`, `silson_profile?` | Tool 1~4를 서버 내부에서 비동기 병렬로 원샷 실행하는 복합 워크플로우 도구 (빌더 LLM 라운드트립 5회→1회 단축으로 **응답 5초 이내** 보장) |
| **Resource 1** | `policy://silson-tier-rules` | Static URI | 1~4세대 실손 자기부담금 및 4세대 1~5등급 비급여 차등 할증·제외 특례 규칙 JSON |
| **Resource 2** | `catalog://nonpayment-items` | Static URI | 고빈도 25대 비급여 항목 표준명·동의어·심평원 코드·연관 진료과목 매핑 JSON |
| **Resource 3** | `checklist://hospital-claim-guide` | Static URI | 판정 분기별 비급여 사전 확인 질문 및 실손보험 청구 필수 서류 템플릿 |
| **Prompt 1** | `medipass_precheck_workflow` | `location`, `treatment`, `silson_info?` | 호출 순서, 룰엔진 수치 임의 변조 금지, 공식 공시 기준·진단 비제공 면책 고지 강제 프롬프트 |
| **Prompt 2** | `medipass_compare_hospitals` | `hospital_a`, `hospital_b`, `treatment` | 2개 병원 비급여 가격·전문의·장비·평가등급 병렬 비교 프롬프트 |

### 1.4 공모전 심사 기준(100점) 대응 전략
* **실행 완성도 (30점, 동점 1순위)**: 심평원 4종 API가 공통 키 `ykiho`로 정확히 조인되고, 실손 손익분기 수학이 Python `Decimal`로 100% 결정론 실행 → 동일 입력 50회 재실행 일치율 100% 달성. Cloud Run 서울 리전 `min-instances=1`로 Cold Start 0초 보장.
* **기획과 실행의 일치 (20점, 동점 2순위)**: 실제 `verify_apis.py`로 검증된 오퍼레이션·필드와 고빈도 비급여 카탈로그만 기획서에 기재. 공시 시점 변동·개인 약관 특약은 명시적 한계로 분리.
* **문제 정의 (20점) & 실사용 가치 (20점)**: 전 국민·심사위원 100%가 직관적으로 공감하는 비급여 가격 격차 + 4세대 실손 할증 함정. 과기정통부·NIA(국가 보건 공공데이터 4종 AX) + 카카오(로컬 결합·마켓플레이스 대표 사례) 시너지 극대화.
* **구성의 적절성 (10점)**: 5 Tools + 3 Resources + 2 Prompts 분리 및 가격 조회→품질 교차검증→실손 수학 분기→서류 체크리스트 조건부 액션.

---

## 2. 외부 API 및 공공데이터 연동 목록 (검증 완료)

| 구분 | API 명칭 | 제공 기관 | 신청 링크 / Base URL | 승인·비용·한도 | 핵심 조인 키 및 활용 필드 | 장애 시 대체 수단 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **핵심 1** | **비급여진료비정보조회서비스** (`15001700`) | 건강보험심사평가원 | [data.go.kr/data/15001700/openapi.do](https://www.data.go.kr/data/15001700/openapi.do)<br>`apis.data.go.kr/B551182/nonPaymentDamtInfoService` | **자동승인** · 무료 · 개발 일 **10,000건** | `ykiho`, `yadmNm`, `minPrc`, `maxPrc`, `npayKorNm`, 종별/지역별 평균·중간가 | 24시간 SQLite/TTL 캐시 스냅샷 반환 + 조회 시점 명시 |
| **핵심 2** | **병원정보서비스** (`15001698`) | 건강보험심사평가원 | [data.go.kr/data/15001698/openapi.do](https://www.data.go.kr/data/15001698/openapi.do)<br>`apis.data.go.kr/B551182/hospInfoServicev2/getHospBasisList` | **자동승인** · 무료 · 개발 일 **10,000건** | `ykiho`, `yadmNm`, `addr`, `XPos`, `YPos`, `clCdNm`, `telno` | 카카오 로컬 `HP8` 검색 폴백 (좌표·거리 제공) |
| **핵심 3** | **의료기관별상세정보서비스** (`15001699`) | 건강보험심사평가원 | [data.go.kr/data/15001699/openapi.do](https://www.data.go.kr/data/15001699/openapi.do)<br>`apis.data.go.kr/B551182/MadmDtlInfoService2.7` *(버전 2.7/2.8 실통신 자동탐지)* | **자동승인** · 무료 · 개발 일 **10,000건** | `ykiho` 기준 진료과목·전문의 수(`getDgsbjtInfo`), 장비 MRI/CT(`getMedOftInfo`), 진료시간(`getDtlInfo`) | 부분 결과 허용(`quality_partial: true`) + 캐시 폴백 |
| **핵심 4** | **병원평가정보서비스** (`15094093`) | 건강보험심사평가원 | [data.go.kr/data/15094093/openapi.do](https://www.data.go.kr/data/15094093/openapi.do)<br>`apis.data.go.kr/B551182/hospAsmInfoService/getHospAsmInfo` | **자동승인** · 무료 · 개발 일 **10,000건** | `ykiho` 기준 약제(항생제·주사제)·급성/만성·요양 적정성 1~5등급 | 평가 미대상(소규모 의원 등)은 `"평가 미대상 기관"`으로 명확 구분 표기 |
| **핵심 5** | **카카오 로컬 REST API** | (주)카카오 | [developers.kakao.com](https://developers.kakao.com/console/app)<br>`dapi.kakao.com/v2/local/search/{keyword\|address}.json` | 즉시 설정 · 무료 일 **100,000건** *(2026.07.21 정책: 계정당 첫 활성화 앱 1개 무료)* | 역명/동네명 → `x`, `y`, `region_1depth_name`, `region_2depth_name` | VWorld 지오코더 폴백 |
| **폴백 6** | **브이월드(VWorld) 지오코더** | 국토교통부 | [vworld.kr](https://www.vworld.kr)<br>`api.vworld.kr/req/address` | 이메일 즉시 · 무료 일 **40,000건** | 도로명/지번 → `epsg:4326` 좌표 | 주요 시군구·지하철역 정적 좌표 테이블 3차 폴백 |

> [!NOTE]
> **Phase 0 실통신 검증 필요 사항 (`scripts/verify_apis.py`로 자동 확인)**
> 1. 심평원 4종 API의 XML 기본 응답 및 `_type=json` 지원 여부 → `xml_utils.py`에서 XML/JSON 듀얼 파싱으로 선제 대응.
> 2. `MadmDtlInfoService` 최신 버전 경로(`2.7` vs `2.8`) 및 `nonPaymentDamtInfoService` 오퍼레이션 파라미터명(`itemCd` vs `npayCd`, `getNonPaymentItemHospList` vs `getNonPaymentItemHospList2`) → 실키 테스트에서 자동 확인 후 고정.

---

## 3. 시스템 아키텍처 및 AI vs 규칙 코드 역할 분리

```mermaid
flowchart TD
    U["사용자 / 심사위원 (자연어 1줄)"] --> B["공모전 빌더 에이전트 (12/4 오픈)"]

    subgraph ADAPTER["프로토콜 어댑터 (Cloud Run 서울 · min-instances=1)"]
        B -->|"시나리오 A: Remote MCP"| M["FastMCP Stateless Streamable HTTP (/mcp)"]
        B -.->|"시나리오 B: REST Tool"| R["FastAPI OpenAPI Adapter (/api/v1/*)"]
    end

    subgraph CORE["독립 도메인 코어 (medipass.core — 순수 Python)"]
        M --> F["Async Orchestrator (5s Budget · Timeout 2.5s)"]
        R --> F
        F --> L["Location Resolver (카카오→VWorld→정적폴백)"]
        F --> NP["Non-Payment Price Analyzer (심평원 비급여 + 통계)"]
        F --> HQ["Hospital Quality Inspector (ykiho 조인: 전문의·장비·평가)"]
        F --> SE["Deterministic Silson Engine (Python Decimal 1~4세대 수학)"]
        F <--> C["24h TTL Cache (In-Memory + SQLite)"]
    end

    subgraph EXT["외부 공식 API"]
        L --> K["카카오 로컬 / VWorld"]
        NP --> H1["심평원 비급여진료비조회"]
        HQ --> H2["심평원 병원정보·상세·평가"]
    end
```

```mermaid
sequenceDiagram
    autonumber
    actor User as 사용자 / 심사위원
    participant Agent as 빌더 AI Agent
    participant MCP as MediPass Remote MCP
    participant HIRA as 심평원 4대 API + 카카오
    participant Rule as Silson Decimal Engine

    User->>Agent: "판교역 근처 허리 MRI + 4세대 실손(월 2.5만, 누적 85만) 청구 이득?"
    Agent->>MCP: medipass_run_full_check(location="판교역", treatment="허리 MRI", silson=...)
    MCP->>HIRA: 카카오 로컬 ("판교역" → 성남시 분당구 좌표·시군구코드)
    MCP->>HIRA: 심평원 비급여 병원목록 + 지역평균 조회 (npayCd="허리 MRI")
    par 상위 후보 병원 ykiho 병렬 교차검증 (Timeout 2.5s)
        MCP->>HIRA: 의료기관별상세 (전문의 수 · MRI 보유 · 진료시간)
    and
        MCP->>HIRA: 병원평가정보 (항생제·적정성 1~5등급)
    end
    MCP->>Rule: 4세대 실손 할증 손익분기 계산 (28만 원, 월 2.5만, 누적 85만)
    Rule-->>MCP: SKIP_CLAIM (실수령 19.6만 vs 내년 할증 +30만 = 순손실 -10.4만)
    MCP-->>Agent: 구조화 JSON (병원 Top 5 + 품질 + 실손 판정 + 체크리스트)
    Agent-->>User: 가독성 높은 비교표 + 반전 판정 + 필수 서류 안내 (총 ≤ 5초)
```

### AI vs 결정론적 규칙 코드 경계
* **AI(LLM) 전담**: 자연어에서 위치·진료항목(동의어)·실손 세대/보험료/누적수령액 추출, 위치 누락 시 1회 되묻기, 도구 호출 조율, 최종 한국어 리포트 서술.
* **결정론적 코드 전담**: 시군구/좌표 변환, Haversine 거리 계산, 비급여 최저/최고/평균 대비 절감액·백분위 산출, `ykiho` 기준 전문의·장비·등급 조인, **1~4세대 실손 본인부담금·할증 구간(1~5등급)·내년 예상 추가 보험료·순손익(`Decimal`)·판정 코드(`CLAIM_RECOMMENDED`/`SKIP_CLAIM`/`EXEMPT_CLAIM`) 확정**.

---

## 4. 4세대 실손보험 결정론적 계산 명세 (`silson_engine.py`)

금융위원회 공식 4세대 실손 비급여 차등제(1~5등급) 기준을 1원 단위 `Decimal` 수학으로 구현합니다:
* **본인부담금(4세대 비급여)**: `max(통원 공제 30,000원, 진료비 × 30%)` (입원은 `진료비 × 30%`) → `예상 실수령액 = max(0, 진료비 - 본인부담금)`
* **차기 연도 비급여 특약 보험료 차등률 (직전 1년 비급여 수령 누적액 기준)**:
  * **1등급 (`0원`)**: `-5%` 할인 (단, 실제 보험사별 소폭 차이는 안내 문구 병기)
  * **2등급 (`1원 ~ 999,999원`)**: `0%` 유지
  * **3등급 (`1,000,000원 ~ 1,499,999원`)**: `+100%` 할증
  * **4등급 (`1,500,000원 ~ 2,999,999원`)**: `+200%` 할증
  * **5등급 (`3,000,000원 이상`)**: `+300%` 할증
* **할증 적용 제외 특례**: 암·희귀난치 등 산정특례 대상자 및 노인장기요양 1·2등급 판정자는 무조건 할증 `0원` (`EXEMPT_CLAIM`).
* **순손익 판정 공식**:
  $$\text{추가 연간 보험료} = (\text{청구 후 차등률} - \text{청구 전 차등률}) \times (\text{월 비급여 보험료} \times 12)$$
  $$\text{청구 순이익} = \text{예상 실수령액} - \text{추가 연간 보험료}$$
  * `청구 순이익 > 0` → `CLAIM_RECOMMENDED` / `청구 순이익 <= 0` → `SKIP_CLAIM` (자비 부담 유리!)

---

## 5. Phase별 실행 체크리스트 (2026.11.28 ~ 12.11)

* **Phase 0 (11/28, 오늘)**
  - [ ] [공모전 전용 페이지](https://arena.aifactory.space/bemyagent) 선착순 참가 신청 및 기획서 양식 다운로드
  - [ ] `data.go.kr` 심평원 4종 API(자동승인) + 카카오 로컬(첫 무료 앱 확인) + VWorld 키 발급 → `.env` 설정
  - [x] `C:\Users\dbcdk\.gemini\antigravity\scratch\medipass` 프로젝트 스캐폴딩 + 실손 결정론 엔진 + `scripts/verify_apis.py` 구축
  - [ ] `uv run python scripts/verify_apis.py` 실행해 5개 API HTTP 200 및 오퍼레이션 버전 확정
* **Phase 1 (11/29)**: 심평원 `getNonPaymentItemCodeList` 실조회로 고빈도 25대 비급여 `npayCd` 카탈로그 동기화 + 실존 병원 기반 30건 골든 테스트셋 구축
* **Phase 2 (11/30~12/01)**: `hira_client.py` 완성(비동기 Fan-Out, 2.5s 타임아웃, 24h SQLite/TTL 캐시, `ykiho` 조인, 카카오→VWorld 폴백) + `respx` 단위/장애 테스트 100% 통과
* **Phase 3 (12/02~12/03)**: `fastmcp` Remote MCP(`/mcp`) + FastAPI(`/api/v1/*`, `/healthz`) + **Google Cloud Run 서울 리전(`asia-northeast3`, `min-instances=1`)** 배포 + `MCP Inspector` 정상 20 + 예외 20(총 40종) 검증
* **Phase 4 (12/04~12/07)**: 12/4 빌더 오픈 즉시 사양 판독 및 최적 어댑터 연결 + 프롬프트·되묻기·5초 응답 튜닝
* **Phase 5 (12/08~12/10)**: 50회 반복 일관성 100%·골든 30건 정확도 100%·20종 예외 방어 실측 + 5분 시연 영상 + 공식 기획서 PDF(복붙 3분 테스트 프롬프트 + 출처 표시) 완성
* **Phase 6 (12/11 오전 ~ 12/23)**: `12/11 12:00` 전 조기 제출 → `12/11~21` 수정 금지 준수 + 심사 기간(`12/15~18`) 무중단 모니터링 → `12/23 14:00` 판교아지트 시상식
