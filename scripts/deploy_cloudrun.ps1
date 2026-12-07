<#
.SYNOPSIS
    병원비패스 (MediPass) Google Cloud Run (서울 리전 asia-northeast3, 상시 1인스턴스) 배포 스크립트.
.DESCRIPTION
    로컬 .env에서 API 키를 읽어 Secret/환경변수로 안전하게 전달하며,
    Cloud Build(--source .)로 Docker 이미지를 빌드·배포합니다.
    주의: 실행 전 `gcloud config get-value project`로 대상 GCP 프로젝트를 확인하세요.
#>
param(
    [string]$ServiceName = "medipass-mcp",
    [string]$Region = "asia-northeast1",
    [int]$MinInstances = 0,
    [int]$MaxInstances = 2
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $ProjectRoot ".env"

if (-not (Test-Path $EnvFile)) {
    throw ".env 파일이 없습니다: $EnvFile"
}

$envMap = @{}
Get-Content $EnvFile -Encoding UTF8 | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $idx = $line.IndexOf("=")
        $k = $line.Substring(0, $idx).Trim()
        $v = $line.Substring($idx + 1).Trim()
        if ($v) { $envMap[$k] = $v }
    }
}

$required = @("DATA_GO_KR_API_KEY", "NCP_MAP_CLIENT_ID", "NCP_MAP_CLIENT_SECRET")
foreach ($req in $required) {
    if (-not $envMap.ContainsKey($req)) {
        throw "필수 환경변수가 .env에 누락되었습니다: $req"
    }
}

$tmpYaml = Join-Path $env:TEMP "medipass_cloudrun_env.yaml"
$yamlLines = @(
    "APP_ENV: `"production`""
    "HIRA_MADM_VERSION: `"2.8`""
    "HIRA_HOSP_SERVICE: `"hospInfoServicev2`""
    "HIRA_ASM_SERVICE: `"hospAsmInfoService1`""
    "DATA_GO_KR_API_KEY: `"$($envMap['DATA_GO_KR_API_KEY'])`""
    "NCP_MAP_CLIENT_ID: `"$($envMap['NCP_MAP_CLIENT_ID'])`""
    "NCP_MAP_CLIENT_SECRET: `"$($envMap['NCP_MAP_CLIENT_SECRET'])`""
)
[System.IO.File]::WriteAllLines($tmpYaml, $yamlLines, [System.Text.UTF8Encoding]::new($false))

try {
    Push-Location $ProjectRoot
    Write-Host "Deploying $ServiceName to Cloud Run ($Region, min-instances=$MinInstances)..."
    gcloud run deploy $ServiceName `
        --source . `
        --region $Region `
        --min-instances $MinInstances `
        --max-instances $MaxInstances `
        --memory 512Mi `
        --cpu 1 `
        --timeout 30 `
        --allow-unauthenticated `
        --env-vars-file $tmpYaml
}
finally {
    Pop-Location
    if (Test-Path $tmpYaml) { Remove-Item $tmpYaml -Force }
}
