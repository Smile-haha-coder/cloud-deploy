param(
    [ValidateRange(1, 65535)]
    [int]$Port = 18080
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$script:Killed = $false
$handled = [System.Collections.Generic.HashSet[int]]::new()
$pidFiles = @(
    (Join-Path $PSScriptRoot "bin\web-$Port.pid"),
    (Join-Path $PSScriptRoot 'bin\web.pid')
)
$stopMarker = Join-Path $PSScriptRoot "bin\web-$Port.stop-requested"

function Get-CdpProcessInfo([int]$ProcessId) {
    try {
        Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
    } catch {
        $null
    }
}

function Test-CdpWebProcess([int]$ProcessId, [bool]$TrustedPidFile) {
    $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $process) { return $false }
    $info = Get-CdpProcessInfo $ProcessId
    if (-not $info) {
        # Win32_Process/Get-NetTCPConnection may require elevation on managed
        # Windows hosts. PID-file or listener ownership plus a Python process
        # is the safe fallback available without administrator privileges.
        return $process.ProcessName -match '^(python|pythonw)$'
    }
    $command = [string]$info.CommandLine
    if ($command -notmatch '(?i)(^|[\\/\s"'']+)web_server\.py([\s"'']|$)') { return $false }
    $escapedRoot = [Regex]::Escape($PSScriptRoot)
    $portPattern = '(?i)--port\s+["'']?{0}(?:\s|["'']|$)' -f $Port
    $pidPattern = "(?i)(web-$Port\.pid|web-\{port\}\.pid|bin[\\/]web\.pid)"
    if ($TrustedPidFile) {
        return $command -match $escapedRoot -or $command -match $pidPattern
    }
    return $command -match $escapedRoot -or $command -match $pidPattern -or
           $command -match $portPattern
}

function Stop-CdpWebProcess([int]$ProcessId, [bool]$TrustedPidFile) {
    if ($ProcessId -le 0 -or $handled.Contains($ProcessId)) { return }
    if (-not (Test-CdpWebProcess $ProcessId $TrustedPidFile)) {
        if (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue) {
            Write-Warning "Skip PID ${ProcessId}: it is not this CloudDeploy Pro Web process"
        }
        return
    }
    [void]$handled.Add($ProcessId)
    Set-Content -LiteralPath $stopMarker -Value $ProcessId -Encoding Ascii -Force
    Stop-Process -Id $ProcessId -Force -ErrorAction Stop
    try { Wait-Process -Id $ProcessId -Timeout 5 -ErrorAction SilentlyContinue } catch {}
    Write-Host "  Stopped PID $ProcessId"
    $script:Killed = $true
}

Write-Host "[web] Stopping service (port=$Port) ..."

foreach ($pidFile in $pidFiles) {
    if (-not (Test-Path -LiteralPath $pidFile)) { continue }
    $value = ([string](Get-Content -LiteralPath $pidFile -Raw -ErrorAction SilentlyContinue)).Trim()
    $processId = 0
    if ([int]::TryParse($value, [ref]$processId)) {
        Stop-CdpWebProcess $processId $true
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
}

try {
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop |
        Select-Object -ExpandProperty OwningProcess -Unique)
} catch {
    $listeners = @(& netstat -ano -p tcp 2>$null | ForEach-Object {
        if ($_ -match "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") {
            [int]$Matches[1]
        }
    } | Select-Object -Unique)
}
foreach ($processId in $listeners) {
    Stop-CdpWebProcess ([int]$processId) $false
}

if ($script:Killed) {
    Write-Host '[web] Stopped'
} else {
    Write-Host "[web] No matching service is listening on port $Port"
}
