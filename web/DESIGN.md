# 병원비패스 (MediPass) 2.1.0 외부 웹 화면 — Design System (`Clinical Ledger`)

> **Mode:** Operate (작업 수행형 의료·실손 분석 워크스페이스)  
> **Stack:** Vanilla HTML + Tailwind CSS v4 (pre-built) + Basecoat (`basecoat-css`, shadcn/ui design system for Vanilla HTML) + Lucide Icons + Chart.js 4.5  
> **Source CSS:** `web/src/styles.css` → **Build Output:** `web/public/styles.css` (`npm run build:css`)

---

## 1. 디자인 원칙 (Clinical Ledger)
1. **정확하고 절제된 명세서 미학:** 색은 판단(손익·차단)과 핵심 행동(전송·추천 요청)에만 사용하고, 중립 표면과 1px 테두리로 정보 구조를 나눕니다.
2. **숫자가 주인공:** 금액·백분율·등급·응답 시간은 모두 `tabular-nums`를 적용하고, 마크다운 표의 숫자 열은 자동 우측 정렬(`.num`)합니다.
3. **비즈니스 로직 불변 · 상태 속성 분리:** JS는 클래스 문자열을 조합하지 않고 `aria-selected`, `aria-pressed`, `data-state`, `data-tone`, `hidden` 속성으로만 상태를 바꿉니다.
4. **접근성·모바일 기본값 준수:** WAI-ARIA 탭 방향키 이동, `focus-visible` 링, `aria-live` 안내, 터치 기기 44px 조작 영역, `h-dvh`, iOS 입력창 16px, `prefers-reduced-motion`을 기본으로 포함합니다.

---

## 2. 색상 토큰 (`:root`, Light Single Theme)

| Token | Hex | Role |
| :--- | :--- | :--- |
| `--background` | `#f6f8f7` | 전체 캔버스 (미세 틸 틴트 오프화이트) |
| `--card` | `#ffffff` | 패널·카드·헤더 표면 |
| `--foreground` | `#0f201f` | 본문 주 텍스트 (대비 ≥ 14:1) |
| `--muted` | `#eef2f1` | 세그먼트 트랙·표 헤더·인용문 배경 |
| `--muted-foreground` | `#556866` | 보조 텍스트·메타 정보 (대비 ≥ 5.5:1) |
| `--border` / `--input` | `#e1e7e5` / `#d5dddb` | 1px 구분선·입력 경계 |
| `--primary` | `#0b5f5c` | 브랜드 딥 틸 (전송·실행 주 CTA 전용) |
| `--accent` / `--accent-foreground` | `#e6f1ef` / `#0a4744` | 사용자 말풍선·전화 대본 박스·아이콘 강조 |
| `--ring` | `#2f8f8a` | 키보드 포커스 링 |
| `--positive` | `#0b6b4f` | 청구 유리·정상 완료 숫자/아이콘 (면 전체 채움 금지) |
| `--negative` / `--destructive` | `#b42318` | 할증 역전·가드레일 차단·오류 |
| `--info` | `#285a8a` | 산정특례 제외·최적 분할청구 안내 |

---

## 3. 타이포그래피 & 공간 규격
- **서체:** `Pretendard Variable` (`word-break: keep-all`, `letter-spacing: -0.006em`)
- **스케일:** `12px`(메타·표 헤더) · `13px`(보조 본문·표 셀·칩) · `14px`(기본 본문·입력 데스크톱) · `15–16px`(패널 제목·모바일 입력) · `22–26px`(빈 상태 제목) · `28px`(실손 순손익 핵심 수치)
- **본문 최대 폭:** `max-width: 72ch` (`.mp-prose`)
- **반경:** `--radius: 0.5rem` (입력·버튼 `8px`, 리스트·카드 `12px`, 칩·배지 pill)
- **간격:** 4px 그리드 (`8 / 12 / 16 / 20 / 24 / 32px`), 데스크톱 2컬럼 `380px + 1fr` (최대 `1600px`)

---

## 4. 컴포넌트 규약
- **Basecoat 기본 클래스:** `.btn` (`data-variant="primary|outline|ghost"`, `data-size="sm|lg|icon-sm"`), `.badge` (`data-variant="outline|secondary"`), `.alert` (`data-variant="destructive"`), `.input`, `.kbd`, `.skeleton`
- **앱 확장 클래스 (`web/src/styles.css`):**
  - `.segmented`: 세대 선택(4열)·좌측 탭(3열)·모바일 화면 전환(2열) 공용 트랙
  - `.list` / `.list-row`: 시나리오 6종, 빈 상태 추천 3종, 943코드 검색 행 리스트
  - `.chip`: 943코드 카테고리 필터 (`aria-pressed`)
  - `.msg-agent` + `.mp-prose` + `.mp-table-wrap`: 에이전트 응답 블록(헤더·본문·15초 전화 대본·하단 복사/멀티턴 액션)
  - `.step` (`data-state="idle|active|done"`): 예상 처리 단계 목록
  - `.status-dot` (`data-state="live|pending|error"`): 헤더 운영 상태 표시 (상시 펄스 없음)
