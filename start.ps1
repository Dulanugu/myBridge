# 一键启动：检查 Docker → 准备 .env → 构建镜像 → 起容器 → 打开页面
#
#   .\start.ps1            正常启动
#   .\start.ps1 -Rebuild   强制重建镜像（改了 Dockerfile 或依赖时用）
#   .\start.ps1 -NoProxy   不走 Docker Desktop 内建代理（在能直连 gitlab 的机器上用）
param(
    [switch]$Rebuild,
    [switch]$NoProxy
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backend = Join-Path $root 'backend'

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

# 1. Docker 就绪？
Step '检查 Docker'
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw '没找到 docker 命令，请先安装 Docker Desktop。'
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    throw 'Docker 没有运行，请先启动 Docker Desktop 再试。'
}
Write-Host 'Docker 正常'

# 2. 配置文件
Step '准备配置'
$envPath = Join-Path $backend '.env'
if (-not (Test-Path $envPath)) {
    $secret = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 50 | ForEach-Object { [char]$_ })
    $content = (Get-Content (Join-Path $backend '.env.example') -Raw) -replace '(?m)^DJANGO_SECRET_KEY=.*$', "DJANGO_SECRET_KEY=$secret"
    # 必须用无 BOM 的 UTF-8：带 BOM 会让 .env 第一行变成 "\ufeffKEY"
    [IO.File]::WriteAllText($envPath, $content, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host '已生成 backend\.env（含随机 SECRET_KEY）'
} else {
    Write-Host 'backend\.env 已存在，沿用'
}

# 3. 构建镜像（第一次必须构建，之后按需）
Step '检查镜像'
Push-Location $backend
try {
    $image = docker images -q bridge-django 2>$null
    if ($Rebuild -or -not $image) {
        Write-Host '开始构建镜像（首次约 5–10 分钟，要编译 DDS）…'
        $args = @('build', '-f', 'Dockerfile.local', '-t', 'bridge-django')
        if (-not $NoProxy) {
            $proxy = 'http://http.docker.internal:3128'
            $args += @("--build-arg", "HTTP_PROXY=$proxy", "--build-arg", "HTTPS_PROXY=$proxy",
                       "--build-arg", "http_proxy=$proxy", "--build-arg", "https_proxy=$proxy")
        }
        $args += '.'
        & docker @args
        if ($LASTEXITCODE -ne 0) { throw '镜像构建失败，看上面最后几行报错。' }
    } else {
        Write-Host '镜像已存在，跳过构建（要重建加 -Rebuild）'
    }

    # 4. 起容器
    Step '启动服务'
    docker compose up -d --no-build
    if ($LASTEXITCODE -ne 0) { throw '启动失败，试试 docker compose logs django 看日志。' }
} finally {
    Pop-Location
}

# 5. 等端口
Step '等待服务就绪'
$ok = $false
foreach ($i in 1..40) {
    try {
        $r = Invoke-WebRequest -Uri 'http://localhost:9000/' -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { Start-Sleep -Seconds 2 }
}
if (-not $ok) {
    Write-Warning '等了一分多钟还没起来，用 docker compose logs django 看看。'
} else {
    Write-Host "`n服务已就绪：http://localhost:9000" -ForegroundColor Green
    Start-Process 'http://localhost:9000'
}
