<#
.SYNOPSIS
병원비패스 (MediPass) 2.1.0 전국판 — 초고화질(Lanczos3 + CAS + CRF 13) 실제 Be My Agent Builder 시연 영상 합성기.

.DESCRIPTION
1. 100% 무축소 네이티브 1024x576 Be My Agent Builder 실제 화면(편집기 85% 고배율 5분할 · Knowledge v3 · Playground 8대 기능 · 릴리즈 · 모니터링) 사용
2. GitHub 오픈소스 한국어 TTS(supertone-inc/supertonic, F1 화자) 구어체 내레이션 자동 생성/결합
3. Pillow Lanczos3 + 텍스트 전용 UnsharpMask + AMD CAS 샤프닝 + x264 CRF 13(-tune stillimage) 고화질 렌더링
모든 프레임에서 상단 계정 이메일 영역과 좌측 사이드바는 크롭으로 완전히 제거됩니다.
#>

param(
    [switch]$ReuseAudio,
    [string]$Voice = "F1",
    [double]$Speed = 1.07,
    [int]$Crf = 13
)
$ErrorActionPreference = 'Stop'

$Root       = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$SandboxDir = "C:\Users\dbcdk\.gemini\antigravity\brain\eba1c26a-ea53-4788-a9a6-b43cf5dfb551\browser_sandbox\screenshots"
$CleanDir   = Join-Path $Root "docs\screenshots_v210"
$BuildDir   = Join-Path $Root "docs\video_build_live_v210"
$OutDir     = Join-Path $Root "docs\output"
New-Item -ItemType Directory -Force -Path $BuildDir, $OutDir | Out-Null

function Find-Shot([string]$pattern) {
    $m = Get-ChildItem $SandboxDir -Filter "*$pattern" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $m) { throw "Missing sandbox screenshot matching *$pattern" }
    return $m.FullName
}
function Clean-Shot([string]$name) {
    $p = Join-Path $CleanDir $name
    if (-not (Test-Path $p)) { throw "Missing clean screenshot: $p" }
    return $p
}

# Pixel-verified crop presets on native 1024x576 zero-downscale HD captures (ZERO email, ZERO sidebar!)
$C_HD_READY         = @(236.0,  68.0, 774.0, 488.0)   # hd_pg_ready.png
$C_EDITOR_OVERVIEW  = @(195.0,  52.0, 805.0, 575.0)   # 01_editor_12nodes.png (12노드 전체 구조 조감도)
$C_HD_EDITOR        = @(256.0,  64.0, 754.0, 494.0)   # hd_editor_* (85-87% high-zoom crisp nodes!)
$C_HD_KB            = @(238.0,  64.0, 770.0, 494.0)   # hd_kb_v3_files.png
$C_HD_RELEASES      = @(238.0,  68.0, 770.0, 488.0)   # hd_releases_210.png
$C_HD_MON_PODS      = @(238.0,  82.0, 770.0, 472.0)   # hd_monitoring_pods.png
$C_HD_MON_COMP      = @(238.0, 268.0, 770.0, 272.0)   # hd_monitoring_comp.png

$C_HD_S1_IN    = @(242.0, 168.0, 496.0, 376.0)   # hd_s1_type_1/2
$C_HD_S1_LOAD  = @(  0.0, 178.0, 984.0, 388.0)   # hd_s1_load
$C_HD_TOP_IN   = @(  0.0, 244.0, 488.0, 322.0)   # hd_s2/s3/s4_type_1/2
$C_HD_TOP_LOAD = @(  0.0, 244.0, 984.0, 322.0)   # hd_s2/s3/s4_load
$C_HD_MID_IN   = @(  0.0, 118.0, 488.0, 434.0)   # hd_s5/s6/s7/s8_type_1/2
$C_HD_DUAL     = @(  0.0, 118.0, 984.0, 434.0)   # hd_s1..s8_res & s5..s8_load (dual-pane crisp!)
$C_HD_RES_ZOOM = @(478.0, 118.0, 502.0, 434.0)   # hd_s1..s8_res close-up (~2.0x Lanczos upscale!)

$beats = @(
    @{
        Id = 1; TopLeft = "병원비패스 MediPass 2.1.0"; TopRight = "빌더 전체 구조 → 노드별 확대"
        Narration = "안녕하세요! 병원비 패스 이점일 버전, 실제로 어떤 기능들이 있는지 빌더 화면에서 바로 보여드릴게요. 외부로 데이터가 한 바이트도 나가지 않는 열두 개 네이티브 노드로 구성했고요. 전국 열일곱 개 시도, 팔천 이백여 개 병원 공시 데이터에 더해, 앞단 보안 가드레일과 세션 기반 멀티턴 대화까지 지원합니다."
        Subtitles = @(
            "병원비패스 2.1.0 전국판 — Be My Agent Builder 실제 실행 시연입니다.",
            "외부 데이터 유출 0바이트 Zero-Egress 12노드 전체 아키텍처 구조입니다.",
            "가드레일(6종 차단)·Knowledge v3(chunks 10)·메인 에이전트(claude-sonnet-5-5)를 연결했습니다.",
            "세션 컨텍스트(100턴)·에이전트 하네스·스킬까지 플랫폼 네이티브로 통합했습니다.",
            "Knowledge v3(20/20 처리 완료 · 128만 자)에 전국 8,273개 병원·943코드 기준가를 적재했습니다."
        )
        SubEnds = @(0.11, 0.27, 0.57, 0.77, 1.0)
        ShowCursor = $false; CrossfadeSec = 0.28
        Steps = @(
            @{ img=(Find-Shot "step_581_shot_1_hd_pg_ready.png");            crop=$C_HD_READY;        end=0.11; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Clean-Shot "01_editor_12nodes.png");                     crop=$C_EDITOR_OVERVIEW; end=0.27; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_543_shot_1_hd_editor_1_chat_guard.png"); crop=$C_HD_EDITOR;       end=0.37; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_543_shot_2_hd_editor_1_guard_kb.png");   crop=$C_HD_EDITOR;       end=0.47; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_553_shot_1_hd_editor_2a_agent_model.png");crop=$C_HD_EDITOR;      end=0.57; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_553_shot_2_hd_editor_2_agent_core.png"); crop=$C_HD_EDITOR;       end=0.67; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_555_shot_1_hd_editor_3_skills_out.png"); crop=$C_HD_EDITOR;       end=0.77; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_573_shot_2_hd_kb_v3_files.png");         crop=$C_HD_KB;           end=1.00; cx=0.5; cy=0.5; clk=0.0 }
        )
    },
    @{
        Id = 2; TopLeft = "Be My Agent Builder"; TopRight = "기능 1 · 판교 MRI 비교 & 실손 손익 입력"
        Narration = "첫 번째로 가장 많이 쓰시는 기능이에요. 판교역 근처 허리 엠알아이 병원 세 곳을 비교하면서, 4세대 실손으로 45만 원을 청구하면 이득인지 바로 물어볼게요. 실행을 누르면 내장 지식 데이터베이스와 계산기가 함께 돌아갑니다."
        Subtitles = @(
            "판교역 근처 허리 MRI 3곳 비교와 4세대 실손(45만 원) 청구 손익을 한 번에 물어봅니다.",
            "실행 버튼을 누르면 Knowledge v3와 내장 계산기가 병렬로 응답을 생성합니다."
        )
        SubEnds = @(0.60, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.16
        Steps = @(
            @{ img=(Find-Shot "step_581_shot_1_hd_pg_ready.png"); crop=$C_HD_READY;   end=0.14; cx=0.35; cy=0.72; clk=0.0 },
            @{ img=(Find-Shot "step_583_shot_1_hd_s1_type_1.png");crop=$C_HD_S1_IN;   end=0.36; cx=0.45; cy=0.36; clk=0.0 },
            @{ img=(Find-Shot "step_583_shot_2_hd_s1_type_2.png");crop=$C_HD_S1_IN;   end=0.60; cx=0.78; cy=0.84; clk=1.0 },
            @{ img=(Find-Shot "step_583_shot_3_hd_s1_load.png");  crop=$C_HD_S1_LOAD; end=1.00; cx=0.74; cy=0.66; clk=0.0 }
        )
    },
    @{
        Id = 3; TopLeft = "Be My Agent Builder"; TopRight = "기능 1 · 5대 공공데이터 심층 품질 비교"
        Narration = "결과를 크게 볼까요? 일반 이용 1순위로 바른세상병원 45만 원이 나오고요. 단순히 가격만 비교하는 게 아니라, 전문의 숫자와 심평원 1등급, 실손 24 참여 여부, 국가인증에 토요일 진료 시간까지 한 표로 깔끔하게 정리해 줘요."
        Subtitles = @(
            "일반 1순위 바른세상병원(450,000원)과 4세대 실손 순손익(-45,000원)을 먼저 요약합니다.",
            "전문의 수·심평원 1등급·실손24·4주기 국가인증·토요일 진료·역 거리를 한 표로 비교합니다."
        )
        SubEnds = @(0.42, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.24
        Steps = @(
            @{ img=(Find-Shot "step_592_shot_1_hd_s1_res_0.png"); crop=$C_HD_DUAL;     end=0.22; cx=0.72; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_592_shot_1_hd_s1_res_0.png"); crop=$C_HD_RES_ZOOM; end=0.46; cx=0.50; cy=0.44; clk=0.4 },
            @{ img=(Find-Shot "step_592_shot_2_hd_s1_res_1.png"); crop=$C_HD_RES_ZOOM; end=0.74; cx=0.52; cy=0.54; clk=0.0 },
            @{ img=(Find-Shot "step_592_shot_3_hd_s1_res_2.png"); crop=$C_HD_RES_ZOOM; end=1.00; cx=0.52; cy=0.58; clk=0.0 }
        )
    },
    @{
        Id = 4; TopLeft = "Be My Agent Builder"; TopRight = "기능 1 · 군병원 분리 · 할증 반전 · 액션 팩"
        Narration = "아래로 내려보면 국군수도병원은 일반인이 갈 수 없는 특수기관이라 순위에서 자동으로 분리해 뒀어요. 그리고 4세대 실손은 받을 돈 31만 5천 원보다 할증 36만 원이 더 커서 오히려 4만 5천 원 손해거든요. 그래서 자비 부담을 권하고, 15초 전화 대본과 3년 영수증 보관, 연말정산 공제까지 챙겨줍니다."
        Subtitles = @(
            "국군수도병원은 군·특수기관으로 자동 분리하고 4세대 실손 할증 손익을 계산합니다.",
            "예상 수령액 315,000원 < 3등급 할증 360,000원 → 순손익 -45,000원(자비 부담 유리).",
            "15초 전화 확인 대본·3년 소멸시효 영수증 보관·연말정산 의료비 15% 공제까지 안내합니다."
        )
        SubEnds = @(0.28, 0.64, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.24
        Steps = @(
            @{ img=(Find-Shot "step_592_shot_3_hd_s1_res_2.png"); crop=$C_HD_RES_ZOOM; end=0.24; cx=0.48; cy=0.52; clk=0.5 },
            @{ img=(Find-Shot "step_592_shot_4_hd_s1_res_3.png"); crop=$C_HD_RES_ZOOM; end=0.58; cx=0.50; cy=0.56; clk=0.6 },
            @{ img=(Find-Shot "step_592_shot_5_hd_s1_res_4.png"); crop=$C_HD_RES_ZOOM; end=0.84; cx=0.50; cy=0.58; clk=0.0 },
            @{ img=(Find-Shot "step_592_shot_6_hd_s1_res_5.png"); crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.60; clk=0.0 }
        )
    },
    @{
        Id = 5; TopLeft = "Be My Agent Builder"; TopRight = "기능 2 · 전국 17개 시도 확장 (경북 구미 MRI)"
        Narration = "자, 이제 수도권 말고 경북 구미로 가볼까요? 사용자가 촬영 부위를 빼먹고 그냥 구미 엠알아이 어디가 좋냐고 물어도 멈추지 않아요. 가장 많이 찾는 허리 기준으로 경북 평균과 구미 여섯 개 병원의 실손 24, 국가인증, 도로명 위치까지 바로 비교해 주죠."
        Subtitles = @(
            "'구미에서 mri 검사 받아야하는데 어디에 가는게좋을까?' — 부위 없이 자연어로 질문합니다.",
            "부위가 빠져도 허리 MRI 기본 기준으로 경북 평균(512,252원)과 구미 6곳을 즉시 제시합니다.",
            "구미현대병원·바른유병원(40만 원)부터 구미차·순천향대병원까지 실손24·인증·도로명 위치를 비교합니다."
        )
        SubEnds = @(0.32, 0.64, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.20
        Steps = @(
            @{ img=(Find-Shot "step_595_shot_1_hd_s2_type_1.png"); crop=$C_HD_TOP_IN;   end=0.10; cx=0.34; cy=0.34; clk=0.0 },
            @{ img=(Find-Shot "step_595_shot_2_hd_s2_type_2.png"); crop=$C_HD_TOP_IN;   end=0.20; cx=0.80; cy=0.90; clk=1.0 },
            @{ img=(Find-Shot "step_595_shot_3_hd_s2_load.png");   crop=$C_HD_TOP_LOAD; end=0.30; cx=0.72; cy=0.66; clk=0.0 },
            @{ img=(Find-Shot "step_604_shot_1_hd_s2_res_0.png");  crop=$C_HD_DUAL;     end=0.44; cx=0.72; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_604_shot_1_hd_s2_res_0.png");  crop=$C_HD_RES_ZOOM; end=0.58; cx=0.50; cy=0.44; clk=0.5 },
            @{ img=(Find-Shot "step_604_shot_2_hd_s2_res_1.png");  crop=$C_HD_RES_ZOOM; end=0.72; cx=0.50; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_604_shot_3_hd_s2_res_2.png");  crop=$C_HD_RES_ZOOM; end=0.86; cx=0.50; cy=0.56; clk=0.0 },
            @{ img=(Find-Shot "step_604_shot_5_hd_s2_res_4.png");  crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.58; clk=0.0 }
        )
    },
    @{
        Id = 6; TopLeft = "Be My Agent Builder"; TopRight = "기능 3 · 견적 적정가 5등급 역검증"
        Narration = "병원에서 받은 견적이 비싼 건지 헷갈릴 때도 많잖아요? 구미 허리 엠알아이 65만 원 견적을 그대로 넣어보면, 경북 평균보다 26.9퍼센트 비싼 고가 주의 등급으로 딱 짚어줍니다. 40만 원대 대안 병원으로 최대 25만 원 아끼는 법까지 알려주니까 든든하죠."
        Subtitles = @(
            "'구미에서 허리 MRI 65만 원 견적 받았는데 적정한가요?' 견적 적정가를 역검증합니다.",
            "경북 평균(512,252원) 대비 +137,748원(+26.9%) → '고가 주의' 등급으로 즉시 판정합니다.",
            "구미현대·바른유병원(40만 원) 대안으로 최대 25만 원 절감과 옵션 확인 질문까지 안내합니다."
        )
        SubEnds = @(0.30, 0.64, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.20
        Steps = @(
            @{ img=(Find-Shot "step_606_shot_1_hd_s3_type_1.png"); crop=$C_HD_TOP_IN;   end=0.10; cx=0.34; cy=0.34; clk=0.0 },
            @{ img=(Find-Shot "step_606_shot_2_hd_s3_type_2.png"); crop=$C_HD_TOP_IN;   end=0.20; cx=0.80; cy=0.90; clk=1.0 },
            @{ img=(Find-Shot "step_606_shot_3_hd_s3_load.png");   crop=$C_HD_TOP_LOAD; end=0.29; cx=0.72; cy=0.66; clk=0.0 },
            @{ img=(Find-Shot "step_624_shot_1_hd_s3_res_0.png");  crop=$C_HD_DUAL;     end=0.44; cx=0.72; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_624_shot_1_hd_s3_res_0.png");  crop=$C_HD_RES_ZOOM; end=0.60; cx=0.50; cy=0.44; clk=0.5 },
            @{ img=(Find-Shot "step_624_shot_2_hd_s3_res_1.png");  crop=$C_HD_RES_ZOOM; end=0.74; cx=0.50; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_624_shot_3_hd_s3_res_2.png");  crop=$C_HD_RES_ZOOM; end=0.88; cx=0.50; cy=0.56; clk=0.0 },
            @{ img=(Find-Shot "step_624_shot_5_hd_s3_res_4.png");  crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.58; clk=0.0 }
        )
    },
    @{
        Id = 7; TopLeft = "Be My Agent Builder"; TopRight = "기능 4 · 다회차 도수 10회 분할청구 최적화"
        Narration = "여기서 정말 실속 있는 기능이 하나 더 있어요. 강남에서 도수치료 10만 원짜리 열 번 패키지를 끊었을 때, 다 청구하면 좋을 것 같잖아요? 계산해 보면 열 번 다 청구할 때보다 딱 다섯 번만 선별 청구해서 2등급을 지키는 게 만 원 더 남고요, 강남 실손 24 병원 시세까지 같이 보여줍니다."
        Subtitles = @(
            "강남 도수치료 10만 원×10회 패키지(4세대·직전 누적 60만) 전액 vs 분할청구를 비교합니다.",
            "5회 선별청구(+350,000원·2등급 유지)가 10회 전액청구(+340,000원·3등급 할증)보다 +10,000원 유리!",
            "강남 실손24 참여 병원(강남세브란스·우리들·더드림·트리니티) 시세와 청구 서류까지 안내합니다."
        )
        SubEnds = @(0.30, 0.68, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.20
        Steps = @(
            @{ img=(Find-Shot "step_634_shot_1_hd_s6_type_1.png"); crop=$C_HD_MID_IN;   end=0.09; cx=0.34; cy=0.36; clk=0.0 },
            @{ img=(Find-Shot "step_634_shot_2_hd_s6_type_2.png"); crop=$C_HD_MID_IN;   end=0.19; cx=0.80; cy=0.84; clk=1.0 },
            @{ img=(Find-Shot "step_634_shot_3_hd_s6_load.png");   crop=$C_HD_DUAL;     end=0.28; cx=0.72; cy=0.60; clk=0.0 },
            @{ img=(Find-Shot "step_636_shot_1_hd_s6_res_0.png");  crop=$C_HD_DUAL;     end=0.44; cx=0.72; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_636_shot_2_hd_s6_res_1.png");  crop=$C_HD_RES_ZOOM; end=0.66; cx=0.50; cy=0.50; clk=0.6 },
            @{ img=(Find-Shot "step_636_shot_4_hd_s6_res_3.png");  crop=$C_HD_RES_ZOOM; end=0.84; cx=0.50; cy=0.54; clk=0.0 },
            @{ img=(Find-Shot "step_636_shot_5_hd_s6_res_4.png");  crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.58; clk=0.0 }
        )
    },
    @{
        Id = 8; TopLeft = "Be My Agent Builder"; TopRight = "기능 5 · 토요일 진료 필터 & 복합 묶음 분할"
        Narration = "평일에 시간 내기 어려운 분들을 위한 토요일 진료 필터와 복합 묶음 계산도 돼요. 분당 토요일 도수치료 병원으로 밤 여덟 시까지 여는 본플러스 분당병원을 찾아주고요. 엠알아이, 도수, 충격파를 묶어서 받을 때 최적 분할 조합을 골라 전액 청구보다 17만 원이나 아껴줍니다."
        Subtitles = @(
            "분당 토요일 도수치료 병원 필터와 MRI+도수+충격파 복합 묶음 최적 분할청구를 계산합니다.",
            "토요일 09:00~20:00 진료 본플러스재단 분당병원(도수 7~10만·실손24·정자역 350m)을 추천합니다.",
            "최적 분할(MRI 1+도수 1+충격파 1 → +435,000원) vs 전액(+265,000원) — 170,000원 절약!"
        )
        SubEnds = @(0.28, 0.60, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.20
        Steps = @(
            @{ img=(Find-Shot "step_638_shot_1_hd_s7_type_1.png"); crop=$C_HD_MID_IN;   end=0.09; cx=0.34; cy=0.36; clk=0.0 },
            @{ img=(Find-Shot "step_638_shot_2_hd_s7_type_2.png"); crop=$C_HD_MID_IN;   end=0.19; cx=0.80; cy=0.84; clk=1.0 },
            @{ img=(Find-Shot "step_638_shot_3_hd_s7_load.png");   crop=$C_HD_DUAL;     end=0.28; cx=0.72; cy=0.60; clk=0.0 },
            @{ img=(Find-Shot "step_647_shot_1_hd_s7_res_0.png");  crop=$C_HD_DUAL;     end=0.46; cx=0.72; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_647_shot_1_hd_s7_res_0.png");  crop=$C_HD_RES_ZOOM; end=0.62; cx=0.50; cy=0.46; clk=0.5 },
            @{ img=(Find-Shot "step_647_shot_4_hd_s7_res_3.png");  crop=$C_HD_RES_ZOOM; end=0.84; cx=0.50; cy=0.54; clk=0.6 },
            @{ img=(Find-Shot "step_647_shot_5_hd_s7_res_4.png");  crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.58; clk=0.0 }
        )
    },
    @{
        Id = 9; TopLeft = "Be My Agent Builder"; TopRight = "기능 6 · 1~4세대 가입시기 자동 판별 (광주 동구)"
        Narration = "실손 보험이 몇 세대인지 헷갈리는 분들도 걱정 없어요. 광주 동구 엠알아이와 함께 2019년 가입이라고만 적으면, 자동으로 3세대 착한실손으로 판별합니다. 3세대는 비급여 할증이 없으니 28만 원 바로 청구하시라고 알려주고, 동명병원과 전남대, 조선대병원까지 함께 비교해 줘요."
        Subtitles = @(
            "광주 동구 허리 MRI와 '2019년 가입 실손(40만 원)'의 할증 여부를 질문합니다.",
            "가입시기 2019년 → 3세대 착한실손(비급여 할증 0원·예상 수령액 280,000원 청구 유리) 자동 판별!",
            "전남·광주 평균과 동명병원(50만)·전남대·조선대병원(실손24·국가인증)까지 한 번에 비교합니다."
        )
        SubEnds = @(0.28, 0.64, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.20
        Steps = @(
            @{ img=(Find-Shot "step_610_shot_1_hd_s4_type_1.png"); crop=$C_HD_TOP_IN;   end=0.10; cx=0.34; cy=0.34; clk=0.0 },
            @{ img=(Find-Shot "step_610_shot_2_hd_s4_type_2.png"); crop=$C_HD_TOP_IN;   end=0.20; cx=0.80; cy=0.90; clk=1.0 },
            @{ img=(Find-Shot "step_610_shot_3_hd_s4_load.png");   crop=$C_HD_TOP_LOAD; end=0.29; cx=0.72; cy=0.66; clk=0.0 },
            @{ img=(Find-Shot "step_620_shot_1_hd_s4_res_0.png");  crop=$C_HD_DUAL;     end=0.45; cx=0.72; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_620_shot_1_hd_s4_res_0.png");  crop=$C_HD_RES_ZOOM; end=0.62; cx=0.50; cy=0.46; clk=0.5 },
            @{ img=(Find-Shot "step_612_shot_2_hd_s4_res_1.png");  crop=$C_HD_RES_ZOOM; end=0.80; cx=0.50; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_612_shot_4_hd_s4_res_3.png");  crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.56; clk=0.0 }
        )
    },
    @{
        Id = 10; TopLeft = "Be My Agent Builder"; TopRight = "기능 7 · 전국 943코드 시세 & 1등급 할인 상실 함정"
        Narration = "엠알아이 말고도 치과 지르코니아 크라운이나 가다실 나인 같은 전국 구백 사십삼 개 비급여 시세를 다 조회할 수 있어요. 거기에 무청구 1등급 할인 함정까지 잡아주는데요. 4만 원을 청구해서 만 원 받으려다 할인 만 오천 원을 잃는 5천 원 손해 구간을 정확히 막아줍니다."
        Subtitles = @(
            "치과 지르코니아 크라운·가다실9 전국 시세와 4세대 1등급(-5%) 소액 청구 손익을 조회합니다.",
            "크라운 전국 평균 573,801원 · 가다실9 217,177원 등 943코드 기준가를 즉시 제시합니다.",
            "통원 4만 원 청구: 수령 10,000원 < 1등급 할인 상실 15,000원 → 순손익 -5,000원(자비 부담 유리)."
        )
        SubEnds = @(0.28, 0.56, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.20
        Steps = @(
            @{ img=(Find-Shot "step_649_shot_1_hd_s8_type_1.png"); crop=$C_HD_MID_IN;   end=0.09; cx=0.34; cy=0.36; clk=0.0 },
            @{ img=(Find-Shot "step_649_shot_2_hd_s8_type_2.png"); crop=$C_HD_MID_IN;   end=0.19; cx=0.80; cy=0.84; clk=1.0 },
            @{ img=(Find-Shot "step_649_shot_3_hd_s8_load.png");   crop=$C_HD_DUAL;     end=0.28; cx=0.72; cy=0.60; clk=0.0 },
            @{ img=(Find-Shot "step_661_shot_1_hd_s8_res_0.png");  crop=$C_HD_DUAL;     end=0.45; cx=0.72; cy=0.52; clk=0.0 },
            @{ img=(Find-Shot "step_661_shot_2_hd_s8_res_1.png");  crop=$C_HD_RES_ZOOM; end=0.62; cx=0.50; cy=0.48; clk=0.0 },
            @{ img=(Find-Shot "step_661_shot_4_hd_s8_res_3.png");  crop=$C_HD_RES_ZOOM; end=0.86; cx=0.50; cy=0.54; clk=0.6 },
            @{ img=(Find-Shot "step_661_shot_5_hd_s8_res_4.png");  crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.58; clk=0.0 }
        )
    },
    @{
        Id = 11; TopLeft = "Be My Agent Builder"; TopRight = "기능 8 · 앞단 보안 가드레일 5초 즉시 차단"
        Narration = "마지막으로 보안 기능도 꼭 확인해 봐야죠. 주민등록번호나 수술 여부를 묻는 민감한 질문을 입력해 볼게요. 메인 모델이 열리기도 전에 앞단 가드레일이 5초 만에 바로 차단하고, 개인정보를 빼고 다시 물어보라는 안전 안내를 띄워줍니다."
        Subtitles = @(
            "주민등록번호와 의학적 수술 진단 질문을 입력하고 실행해 봅니다.",
            "앞단 가드레일(claude-haiku-5-5)이 5.3초 만에 개인정보·의료진단 경계를 즉시 차단합니다."
        )
        SubEnds = @(0.40, 1.0)
        ShowCursor = $true; CrossfadeSec = 0.18
        Steps = @(
            @{ img=(Find-Shot "step_632_shot_1_hd_s5_type_1.png"); crop=$C_HD_MID_IN;   end=0.14; cx=0.34; cy=0.36; clk=0.0 },
            @{ img=(Find-Shot "step_632_shot_2_hd_s5_type_2.png"); crop=$C_HD_MID_IN;   end=0.28; cx=0.80; cy=0.84; clk=1.0 },
            @{ img=(Find-Shot "step_632_shot_3_hd_s5_load.png");   crop=$C_HD_DUAL;     end=0.40; cx=0.72; cy=0.60; clk=0.0 },
            @{ img=(Find-Shot "step_632_shot_4_hd_s5_res_0.png");  crop=$C_HD_DUAL;     end=0.64; cx=0.72; cy=0.50; clk=0.5 },
            @{ img=(Find-Shot "step_632_shot_4_hd_s5_res_0.png");  crop=$C_HD_RES_ZOOM; end=1.00; cx=0.50; cy=0.44; clk=0.0 }
        )
    },
    @{
        Id = 12; TopLeft = "Be My Agent Builder"; TopRight = "2.1.0 운영 배포 & 모니터링 확인"
        Narration = "지금 보신 병원비 패스 이점일 전국판은 보안 검수를 통과해 운영 중 상태로 배포되어 있어요. 모니터링 화면에서도 파드 정상 가동과 지식 데이터베이스, 두 모델의 연결을 바로 확인할 수 있습니다. 지금까지 병원비 패스 실제 시연이었습니다. 감사합니다!"
        Subtitles = @(
            "릴리즈 2.1.0 보안 검수 통과 · 운영 중 배포 완료 (미사용 MCP·구버전 안전 중지).",
            "모니터링 확인 — Ready Pods 1/1 · POST https://medipass-9579a2.agent.be-myagent.ai/agent/v1/run",
            "Knowledge v3(처리 완료) · claude-haiku-5-5 · claude-sonnet-5-5 정상 연결을 확인합니다."
        )
        SubEnds = @(0.32, 0.70, 1.0)
        ShowCursor = $false; CrossfadeSec = 0.30
        Steps = @(
            @{ img=(Find-Shot "step_557_shot_2_hd_releases_210.png");     crop=$C_HD_RELEASES; end=0.32; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_573_shot_1_hd_monitoring_pods.png");  crop=$C_HD_MON_PODS; end=0.70; cx=0.5; cy=0.5; clk=0.0 },
            @{ img=(Find-Shot "step_559_shot_2_hd_monitoring_comp.png");  crop=$C_HD_MON_COMP; end=1.00; cx=0.5; cy=0.5; clk=0.0 }
        )
    }
)

Write-Host "=== 병원비패스 2.1.0 초고화질(Lanczos3+CAS+CRF $Crf) 12구간 시연 영상 합성 시작 ==="

# 1. GitHub 오픈소스 TTS (Supertone/supertonic) 배치 합성
$missingWav = $false
$ttsManifest = @()
foreach ($b in $beats) {
    $wavPath = Join-Path $BuildDir ("beat_{0:D2}.wav" -f $b.Id)
    $ttsManifest += @{ id = $b.Id; text = $b.Narration; wav = $wavPath }
    if (-not (Test-Path $wavPath)) { $missingWav = $true }
}
if (-not $ReuseAudio -or $missingWav) {
    $manifestPath = Join-Path $BuildDir "tts_manifest.json"
    $ttsManifest | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 $manifestPath
    $ttsScript = Join-Path $PSScriptRoot "tts_supertonic.py"
    Write-Host "  [TTS] Supertone/supertonic ($Voice, speed=$Speed) 합성 중..."
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & uv run --with supertonic python $ttsScript --manifest $manifestPath --voice $Voice --speed $Speed --steps 10 --silence 0.20
    $rcTts = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($rcTts -ne 0) { throw "Supertone TTS failed (exit=$rcTts)" }
} else {
    Write-Host "  [TTS] 기존 검청 완료된 Supertone WAV 12종 재사용 (-ReuseAudio)"
}

# 2. 고화질 렌더 플랜 JSON 생성 및 Python Lanczos3+CAS+CRF13 렌더러 실행
$plan = @()
foreach ($b in $beats) {
    $plan += @{
        id            = $b.Id
        wav           = (Join-Path $BuildDir ("beat_{0:D2}.wav" -f $b.Id))
        handle_sec    = 0.45
        top_left      = $b.TopLeft
        top_right     = $b.TopRight
        subtitles     = $b.Subtitles
        sub_ends      = $b.SubEnds
        show_cursor   = $b.ShowCursor
        crossfade_sec = $b.CrossfadeSec
        steps         = $b.Steps
    }
}
$planPath = Join-Path $BuildDir "render_plan_hd.json"
$plan | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 $planPath

$finalMain = Join-Path $OutDir "타야야야잇_병원비패스_공모전_최종시연.mp4"
$finalV210 = Join-Path $OutDir "타야야야잇_병원비패스_2_1_0_공모전_시연영상.mp4"
$renderer  = Join-Path $PSScriptRoot "render_hd_live_demo.py"

$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& uv run --with pillow --with numpy python $renderer `
    --plan $planPath `
    --build-dir $BuildDir `
    --out-main $finalMain `
    --out-copy $finalV210 `
    --fps 24 `
    --crf $Crf
$rcRender = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($rcRender -ne 0) { throw "HD render failed (exit=$rcRender)" }
