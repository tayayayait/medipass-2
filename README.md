# 병원비패스 (MediPass) 2.1.0 전국판

2026 비 마이 에이전트(Be My Agent) 공모전 출품 프로젝트입니다.  
공공데이터포털 **5대 공식 보건·의료·보험 OpenAPI**(심평원 비급여·상세 v2.8·병원평가 + 보험개발원 실손24 59,329기관 + 의료기관평가인증원 급성기 인증 405기관)와 결정론적 **1~4세대 실손 할증·분할청구 엔진**을 결합해, Be My Agent 플랫폼 내부 `Knowledge`(`MediPass 공식 공시 DB v3 전국판`, 20/20파일 · 전국 17개 시도 236개 시군구 8,273개 병원 레코드 · 943코드 기준가) 기반 **Zero-Egress 12노드 네이티브 에이전트(`2.1.0 운영 중`)**로 배포했습니다.

- **운영 엔드포인트 (`2.1.0`):** `POST https://medipass-9579a2.agent.be-myagent.ai/agent/v1/run` (`x-api-key` 헤더 인증, `session_id` 멀티턴 지원)
- **운영 검증 스크립트:** `scripts/verify_live_v210.ps1` (`$env:MEDIPASS_REVIEW_KEY` 설정 후 실행)
- **최종 제출 패키지 (`docs/output/`):**
  - `타야야야잇_병원비패스_기획제안서.pdf` (A4 1p)
  - `타야야야잇_병원비패스_증빙설명자료.pdf` (A4 3p)
  - `타야야야잇_병원비패스_공모전_최종시연.mp4` (`1920×1080` 24fps 초고화질 `Lanczos3+CAS+CRF 13`, 4분 14초 Be My Agent Builder 2.1.0 8대 기능 실제 실행·스크롤 시연 영상, GitHub 오픈소스 `Supertone/supertonic` F1 자연 구어체 내레이션)

## 빠른 시작

```powershell
# 1. 의존성 설치
uv sync

# 2. 환경변수 설정 (.env.example 복사 후 API 키 입력)
Copy-Item .env.example .env

# 3. Phase 0 외부 API 실통신 검증
uv run python scripts/verify_apis.py

# 4. 테스트 및 린트 실행
uv run pytest
uv run ruff check .

# 5. 로컬 서버 실행 (/mcp + /api/v1/* + /healthz)
uv run uvicorn medipass.adapters.api_server:app --reload --port 8080
```

## 외부 웹 화면 (`web/` · Vercel 서버리스 프록시 배포)

Be My Agent `2.1.0` 운영 엔드포인트(`medipass-9579a2`)를 브라우저에서 원클릭으로 체험할 수 있는 공식 외부 웹 UI입니다.  
API 키는 서버리스 함수(`web/api/agent/run.mjs`) 환경변수에만 보관되며 브라우저에 절대 노출되지 않습니다(Zero-Storage · IP 레이트 리밋 적용).

```powershell
# 1. 심평원 943코드 정적 카탈로그 재생성 (필요 시)
uv run python scripts/export_web_catalog.py

# 2. 외부 웹 프록시·실손 엔진 유닛 테스트 (외부 npm 의존성 0개)
node --test web/tests/run.test.mjs

# 3. 로컬 실시간 프록시 개발 서버 실행 (http://127.0.0.1:3030)
$env:BE_MY_AGENT_API_KEY="<발급받은 웹 프록시 전용 키>"
node web/dev_server.mjs
```

- **Vercel 배포 설정:** GitHub 저장소 연결 → **Root Directory = `web`** → Environment Variables에 `BE_MY_AGENT_RUN_URL` 및 `BE_MY_AGENT_API_KEY` 등록 (Hobby 플랜 Fluid Compute 무료 구간 · `maxDuration: 120s`).

## Google Cloud Run 배포 (서울 리전 · 상시 1인스턴스)

```powershell
gcloud run deploy medipass-mcp `
  --source . `
  --region asia-northeast3 `
  --min-instances 1 `
  --max-instances 3 `
  --allow-unauthenticated
```
