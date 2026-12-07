<#
.SYNOPSIS
병원비패스 (MediPass) 2.1.0 운영 엔드포인트 단일·멀티턴(session_id) 실동작 검증 스크립트.

.DESCRIPTION
환경 변수 MEDIPASS_REVIEW_KEY (또는 AGENTBUILDER_API_KEY)에 Be My Agent API 키를 설정한 뒤 실행하면
실제 운영 엔드포인트(https://medipass-9579a2.agent.be-myagent.ai/agent/v1/run)에
1) 구미 MRI 단일 호출, 2) 판교 허리 MRI + 3) 동일 session_id 4세대 실손 멀티턴 보완 호출을 수행합니다.
API 키는 스크립트에 절대 하드코딩하지 않습니다.
#>

$ErrorActionPreference = 'Stop'
$Endpoint = 'https://medipass-9579a2.agent.be-myagent.ai/agent/v1/run'
$ApiKey = if ($env:MEDIPASS_REVIEW_KEY) { $env:MEDIPASS_REVIEW_KEY } else { $env:AGENTBUILDER_API_KEY }

if (-not $ApiKey) {
    Write-Error "환경 변수 MEDIPASS_REVIEW_KEY 또는 AGENTBUILDER_API_KEY를 먼저 설정해 주세요. 예: `$env:MEDIPASS_REVIEW_KEY = 'pk_prod_...'"
    exit 1
}

function Invoke-MediPass {
    param(
        [Parameter(Mandatory)][string]$Prompt,
        [Parameter(Mandatory)][string]$SessionId,
        [Parameter(Mandatory)][string]$Label
    )
    Write-Host "`n=== [$Label] (session_id=$SessionId) ===" -ForegroundColor Cyan
    $body = @{
        input_value = $Prompt
        input_type  = 'chat'
        output_type = 'chat'
        session_id  = $SessionId
    } | ConvertTo-Json -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($body)
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $resp = Invoke-WebRequest -Uri $Endpoint -Method Post `
        -Headers @{ 'Content-Type' = 'application/json; charset=utf-8'; 'x-api-key' = $ApiKey } `
        -Body $bytes -TimeoutSec 120 -UseBasicParsing
    $sw.Stop()
    $res = [System.Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray()) | ConvertFrom-Json
    $msg = $res.outputs[0].outputs[0].results.message
    $text = if ($msg.data -and $msg.data.text) { $msg.data.text } else { $msg.text }
    Write-Host ("HTTP {0} OK ({1:N1}s)" -f $resp.StatusCode, $sw.Elapsed.TotalSeconds) -ForegroundColor Green
    Write-Host $text
}

$sidSingle = "verify-v210-gumi-" + [guid]::NewGuid().ToString("N").Substring(0, 6)
$sidMulti  = "verify-v210-mt-" + [guid]::NewGuid().ToString("N").Substring(0, 6)

Invoke-MediPass -Label "1. 단일 호출 (구미 MRI 전국 DB)" -SessionId $sidSingle `
    -Prompt "구미에서 mri 검사 받아야하는데 어디에 가는게좋을까?"

Invoke-MediPass -Label "2. 멀티턴 Turn 1 (판교 허리 MRI 심층 DB)" -SessionId $sidMulti `
    -Prompt "판교역 근처 허리 MRI 공시 가격이 낮은 일반 병원 3곳을 비교해 줘."

Invoke-MediPass -Label "3. 멀티턴 Turn 2 (직전 1순위 기준 4세대 실손)" -SessionId $sidMulti `
    -Prompt "그럼 방금 추천한 1순위 병원 기준으로, 가상 4세대 실손(월 비급여 특약료 3만 원, 직전 1년 수령액 85만 원, 산정특례 미적용) 청구하면 이득이야?"

Write-Host "`n[완료] Be My Agent 모니터링 탭(버전 2.1.0)에서 방금 실행된 3건의 호출 로그를 확인하세요." -ForegroundColor Yellow
