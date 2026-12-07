# 병원비패스 (MediPass) 2.1.0 외부 웹 화면 — Design System (`MediPass Studio`)

> **Style:** Commercial Korean Fintech SaaS App Shell (Toss × Stripe × Perplexity Pro)  
> **Stack:** Vanilla HTML + Tailwind CSS v4 (pre-built) + Basecoat (`basecoat-css`, shadcn/ui) + Microsoft Fluent 3D Icons (MIT) + Bespoke Sculpted Brand Emblem (`brand-mark.svg`) + Chart.js 4.5  
> **Source CSS:** `web/src/styles.css` → **Build Output:** `web/public/styles.css` (`npm run build:css`)

---

## 1. 핵심 구조 (App Shell + 3 Full-Canvas Workspaces)
- **좌측 딥 네이비 내비게이션 사이드바 (`#0F172A`, `md: 768px` 이상 상시 표시):** 브랜드 마크, 3개 풀-와이드 워크스페이스 전환 메뉴, 원클릭 실검증 시나리오 6종, 접이식 `Zero-Egress 시스템 구성`.
- **우측 단일 `56px` 컨텍스트 탑바:** 중복 헤더 제거. 활성 화면 제목 + `session_id` 배지 + `Be My Agent 2.1.0 LIVE` 상태 표시 + `새 대화`.
- **3개 풀-와이드 워크스페이스:**
  1. `AI 에이전트 상담`: 3D 스튜디오 아트워크 카드 3종 + 프로스트 바텀 컴포저 + 에디토리얼 응답 시트(숫자 열 `.num` 우측 정렬 · 15초 전화 대본 복사 · 답변 복사 · 멀티턴)
  2. `1~4세대 실손 시뮬레이터`: 2단 핀테크 대시보드 (`400px` 정밀 컨트롤 + 대형 36px 순손익 KPI + `h-56` 할증 절벽 차트 + 1~5등급 구간 안내)
  3. `전국 943코드 시세표`: 검색·카테고리 필터 + 최저–평균–최고 가격 분포 바(`.range-track`)가 포함된 상용 데이터 테이블
- **모바일 (`< 768px`):** 단일 56px 헤더 + 하단 3탭 도크(`AI 상담` · `실손 계산기` · `943 시세표`).

## 2. 비주얼 에셋 (`web/public/assets/`)
- `brand-mark.svg`: 다층 광원·프리즘 하이라이트를 적용한 전용 입체 브랜드 엠블럼
- `feat-hospital.png`, `feat-receipt.png`, `feat-shield.png`, `feat-chart.png`, `feat-search.png`, `feat-locked.png`: Microsoft Fluent 3D Studio PNG (MIT License)

## 3. 색상 토큰 (`:root`)
- **App Rail:** `--nav-bg: #0f172a`, `--nav-fg: #f8fafc`, active highlight `rgba(37, 99, 235, 0.22)`
- **Canvas / Surface:** `--background: #f4f6f9`, `--card: #ffffff`, `--border: #e5e8eb`, `--foreground: #191f28`, `--muted-foreground: #4e5968`
- **Brand & Semantic:** `--primary: #2563eb` (Royal Cobalt), `--positive: #059669`, `--negative: #e11d48`, `--info: #4f46e5`
