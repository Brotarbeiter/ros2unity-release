param(
    [string]$UnityEditor = "C:\Program Files\Unity\Hub\Editor\6000.3.14f1\Editor\Unity.exe",
    [string]$WorkspaceRoot = "",
    [string]$ProjectPath = "",
    [string]$WorkRoot = "",
    [string]$WslDistro = "Ubuntu",
    [string]$DomainId = "133",
    [string]$ServerPort = "11811",
    [string]$PublishTopic = "r2fu_wsl2_fastdds_r2fu_to_wsl",
    [string]$SubscribeTopic = "r2fu_wsl2_fastdds_wsl_to_r2fu",
    [switch]$SkipRuntime,
    [switch]$SkipPlayStop
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 3.0

if ([string]::IsNullOrWhiteSpace($WorkspaceRoot)) {
    $WorkspaceRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
} else {
    $WorkspaceRoot = [System.IO.Path]::GetFullPath($WorkspaceRoot)
}
if ([string]::IsNullOrWhiteSpace($ProjectPath)) {
    $ProjectPath = Join-Path $WorkspaceRoot "R2FUUnityLoadSmoke"
}
if ([string]::IsNullOrWhiteSpace($WorkRoot)) {
    $WorkRoot = Join-Path $WorkspaceRoot ".build\wsl2-r2fu-runtime-smoke"
}

$PublishMarker = "r2fu_to_wsl_discovery_server"
$SubscribeMarker = "wsl_to_r2fu_discovery_server"
$WslRosEnvWindows = Join-Path $WorkspaceRoot ".build\wsl2-discovery-test\wsl_ros_env.sh"
$WslRosEnv = ""
$WslRunToken = "r2fu_smoke_" + [guid]::NewGuid().ToString("N")

function ConvertTo-BashSingleQuoted {
    param([string]$Value)
    return "'" + $Value.Replace("'", "'\''") + "'"
}

function Require-Path {
    param([string]$Path, [string]$Label)
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "$Label not found: $Path"
    }
}

function Write-WslShellScript {
    param([string]$Path, [string]$Content)
    $normalized = $Content.Replace("`r`n", "`n").Replace("`r", "`n")
    [System.IO.File]::WriteAllText($Path, $normalized, (New-Object System.Text.UTF8Encoding($false)))
    $wslScriptPath = (& wsl.exe -d $WslDistro -e wslpath -a $Path).Trim()
    if ([string]::IsNullOrWhiteSpace($wslScriptPath)) {
        throw "Could not convert WSL script path: $Path"
    }
    return $wslScriptPath
}

function Stop-WslTrackedProcess {
    param([string]$PidFile)
    if ([string]::IsNullOrWhiteSpace($PidFile) -or -not (Test-Path -LiteralPath $PidFile)) {
        return
    }
    $pidText = Get-Content -Raw -LiteralPath $PidFile -ErrorAction SilentlyContinue
    if ($null -eq $pidText) {
        return
    }
    $pidValue = $pidText.Trim()
    if ($pidValue -notmatch '^[0-9]+$') {
        return
    }
    $stopScriptPath = "$PidFile.stop.sh"
    $tokenLiteral = ConvertTo-BashSingleQuoted $WslRunToken
    $stopScript = @"
set +e
pid='$pidValue'
token=$tokenLiteral
if [ -r "/proc/`$pid/environ" ] && tr '\0' '\n' < "/proc/`$pid/environ" | grep -Fxq "R2FU_SMOKE_RUN_ID=`$token"; then
  pgid=`$(ps -o pgid= -p "`$pid" 2>/dev/null | tr -d ' ')
  if [ "`$pgid" = "`$pid" ]; then
    kill -KILL -- "-`$pid" 2>/dev/null || true
  else
    kill -KILL "`$pid" 2>/dev/null || true
  fi
fi
"@
    try {
        $stopScriptWsl = Write-WslShellScript -Path $stopScriptPath -Content $stopScript
        & wsl.exe -d $WslDistro -e bash $stopScriptWsl 2>$null | Out-Null
    } catch {}
    Remove-Item -LiteralPath $stopScriptPath -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
}

function New-WslTrackedLauncher {
    param(
        [string]$ScriptPath,
        [string]$PidFile,
        [string[]]$CommandArguments
    )
    $pidFileWsl = (& wsl.exe -d $WslDistro -e wslpath -a $PidFile).Trim()
    if ([string]::IsNullOrWhiteSpace($pidFileWsl)) {
        throw "Could not convert WSL PID file path: $PidFile"
    }
    $tokenLiteral = ConvertTo-BashSingleQuoted $WslRunToken
    $pidFileLiteral = ConvertTo-BashSingleQuoted $pidFileWsl
    $execLine = ($CommandArguments | ForEach-Object { ConvertTo-BashSingleQuoted $_ }) -join " "
    $content = @"
set -eo pipefail
export R2FU_SMOKE_RUN_ID=$tokenLiteral
export ROS_DOMAIN_ID=$(ConvertTo-BashSingleQuoted $DomainId)
export RMW_IMPLEMENTATION='rmw_fastrtps_cpp'
export ROS_DISCOVERY_SERVER=$(ConvertTo-BashSingleQuoted "127.0.0.1:$ServerPort")
echo `$`$ > $pidFileLiteral
exec $execLine
"@
    return Write-WslShellScript -Path $ScriptPath -Content $content
}

function Wait-ProcessOrKill {
    param(
        [System.Diagnostics.Process]$Process,
        [int]$TimeoutSeconds,
        [string]$Label
    )
    if (-not $Process.WaitForExit($TimeoutSeconds * 1000)) {
        try { & taskkill /PID $Process.Id /T /F 2>$null | Out-Null } catch {}
        throw "$Label timed out after $TimeoutSeconds seconds"
    }
    $Process.Refresh()
    return $Process.ExitCode
}

function Invoke-WslRos2 {
    param([string[]]$Arguments)
    $output = & wsl.exe -d $WslDistro -e env `
        "ROS_DOMAIN_ID=$DomainId" `
        "RMW_IMPLEMENTATION=rmw_fastrtps_cpp" `
        "ROS_DISCOVERY_SERVER=127.0.0.1:$ServerPort" `
        bash $WslRosEnv @Arguments 2>&1
    $exitCode = $LASTEXITCODE
    if ($output) {
        $output | ForEach-Object { Write-Host $_ }
    }
    return $exitCode
}

function Start-FastDdsServer {
    param([string]$OutLog, [string]$ErrLog, [string]$ScriptPath, [string]$PidFile)
    $launcherWsl = New-WslTrackedLauncher `
        -ScriptPath $ScriptPath `
        -PidFile $PidFile `
        -CommandArguments @("bash", $WslRosEnv, "fastdds", "discovery", "-i", "0", "-l", "0.0.0.0", "-p", $ServerPort)
    return Start-Process -FilePath "wsl.exe" `
        -ArgumentList @("-d", $WslDistro, "-e", "setsid", "bash", $launcherWsl) `
        -RedirectStandardOutput $OutLog `
        -RedirectStandardError $ErrLog `
        -WindowStyle Hidden `
        -PassThru
}

function Set-UnityDiscoveryEnv {
    param([string]$WslIp)
    $env:ROS_DOMAIN_ID = $DomainId
    $env:RMW_IMPLEMENTATION = "rmw_fastrtps_cpp"
    $env:ROS_DISCOVERY_SERVER = "${WslIp}:$ServerPort"
    $env:ROS_AUTOMATIC_DISCOVERY_RANGE = "SUBNET"
}

function Assert-LogContains {
    param([string]$Path, [string]$Marker)
    $text = Get-Content -Raw -LiteralPath $Path -ErrorAction SilentlyContinue
    if ($text -notmatch [regex]::Escape($Marker)) {
        throw "Missing marker '$Marker' in $Path"
    }
}

function Wait-LogContains {
    param([string]$Path, [string]$Marker, [int]$TimeoutSeconds)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $text = Get-Content -Raw -LiteralPath $Path -ErrorAction SilentlyContinue
        if ($text -match [regex]::Escape($Marker)) {
            return
        }
        Start-Sleep -Milliseconds 500
    }
    throw "Timed out waiting for marker '$Marker' in $Path"
}

function Assert-NoCrashMarkers {
    param([string]$Path)
    $text = Get-Content -Raw -LiteralPath $Path -ErrorAction SilentlyContinue
    $patterns = @(
        "Access violation",
        "mono_gc_run_finalize",
        "Bug Reporter",
        "Fatal error",
        "Crash!!!",
        "Segmentation fault"
    )
    foreach ($pattern in $patterns) {
        if ($text -match [regex]::Escape($pattern)) {
            throw "Crash marker '$pattern' found in $Path"
        }
    }
}

function Remove-StaleUnityLock {
    param([string]$ProjectPath)

    $lockFile = Join-Path $ProjectPath "Temp\UnityLockfile"
    if (-not (Test-Path -LiteralPath $lockFile)) {
        return
    }

    $escapedProjectPath = [regex]::Escape($ProjectPath)
    $activeUnity = Get-CimInstance Win32_Process |
        Where-Object {
            $_.Name -eq "Unity.exe" -and
            $_.CommandLine -match $escapedProjectPath
        }

    if ($activeUnity) {
        throw "Unity project is already open; refusing to remove active UnityLockfile: $lockFile"
    }

    Remove-Item -LiteralPath $lockFile -Force
}

Require-Path $UnityEditor "Unity editor"
Require-Path $ProjectPath "Unity smoke project"
Require-Path $WslRosEnvWindows "WSL ROS env helper"
$WslRosEnv = (& wsl.exe -d $WslDistro -e wslpath -a $WslRosEnvWindows).Trim()
if ([string]::IsNullOrWhiteSpace($WslRosEnv)) {
    throw "Could not convert WSL ROS env helper path: $WslRosEnvWindows"
}
Remove-StaleUnityLock -ProjectPath $ProjectPath

$resolvedWork = [System.IO.Path]::GetFullPath($WorkRoot)
$buildRoot = [System.IO.Path]::GetFullPath((Join-Path $WorkspaceRoot ".build"))
if (-not $resolvedWork.StartsWith($buildRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Unsafe WorkRoot: $resolvedWork"
}
if (Test-Path -LiteralPath $WorkRoot) {
    Remove-Item -LiteralPath $WorkRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $WorkRoot | Out-Null

$WslIp = (& wsl.exe -d $WslDistro -e bash -lc "hostname -I | awk '{print `$1}'").Trim()
if ([string]::IsNullOrWhiteSpace($WslIp)) {
    throw "Could not determine WSL IP"
}

$serverOut = Join-Path $WorkRoot "fastdds-server.out.log"
$serverErr = Join-Path $WorkRoot "fastdds-server.err.log"
$serverScript = Join-Path $WorkRoot "fastdds-server.sh"
$serverPidFile = Join-Path $WorkRoot "fastdds-server.pid"
$wslEchoScript = Join-Path $WorkRoot "wsl-echo.sh"
$wslEchoPidFile = Join-Path $WorkRoot "wsl-echo.pid"
$server = Start-FastDdsServer -OutLog $serverOut -ErrLog $serverErr -ScriptPath $serverScript -PidFile $serverPidFile
$unityRuntime = $null
$unityPlayStop = $null
$wslEcho = $null

try {
    Start-Sleep -Seconds 5
    Write-Host "R2FU WSL2 Fast DDS smoke"
    Write-Host "WSL_IP=$WslIp"
    Write-Host "ROS_DOMAIN_ID=$DomainId"
    Write-Host "UNITY_ROS_DISCOVERY_SERVER=${WslIp}:$ServerPort"

    if (-not $SkipRuntime) {
        $runtimeLog = Join-Path $WorkRoot "unity-runtime-smoke.log"
        $wslEchoOut = Join-Path $WorkRoot "wsl-echo-r2fu-to-wsl.out.log"
        $wslEchoErr = Join-Path $WorkRoot "wsl-echo-r2fu-to-wsl.err.log"

        $wslEchoLauncherWsl = New-WslTrackedLauncher `
            -ScriptPath $wslEchoScript `
            -PidFile $wslEchoPidFile `
            -CommandArguments @("bash", $WslRosEnv, "timeout", "120", "ros2", "topic", "echo", "--once", "/$PublishTopic", "std_msgs/msg/String")
        $wslEcho = Start-Process -FilePath "wsl.exe" `
            -ArgumentList @("-d", $WslDistro, "-e", "setsid", "bash", $wslEchoLauncherWsl) `
            -RedirectStandardOutput $wslEchoOut `
            -RedirectStandardError $wslEchoErr `
            -WindowStyle Hidden `
            -PassThru

        Set-UnityDiscoveryEnv -WslIp $WslIp
        $unityRuntime = Start-Process -FilePath $UnityEditor `
            -ArgumentList @(
                "-projectPath", $ProjectPath,
                "-batchmode",
                "-nographics",
                "-quit",
                "-executeMethod", "R2FUWsl2DiscoverySmoke.RunRuntime",
                "-logFile", $runtimeLog
            ) `
            -WindowStyle Hidden `
            -PassThru

        Wait-LogContains -Path $runtimeLog -Marker "R2FU_WSL2_DISCOVERY_SUBSCRIBER_READY" -TimeoutSeconds 180
        $wslPubExit = Invoke-WslRos2 @(
            "timeout", "120",
            "ros2", "topic", "pub", "-w", "0", "--times", "20", "-r", "5",
            "/$SubscribeTopic",
            "std_msgs/msg/String",
            "{data: $SubscribeMarker}"
        )
        if ($wslPubExit -ne 0) {
            throw "WSL publisher failed with exit code $wslPubExit"
        }

        $unityExit = Wait-ProcessOrKill -Process $unityRuntime -TimeoutSeconds 240 -Label "Unity runtime smoke"
        if ($unityExit -ne 0) {
            throw "Unity runtime smoke failed with exit code $unityExit"
        }

        Wait-ProcessOrKill -Process $wslEcho -TimeoutSeconds 30 -Label "WSL echo" | Out-Null
        $wslEchoText = (Get-Content -Raw -LiteralPath $wslEchoOut -ErrorAction SilentlyContinue) +
            (Get-Content -Raw -LiteralPath $wslEchoErr -ErrorAction SilentlyContinue)
        if ($wslEchoText -notmatch [regex]::Escape($PublishMarker)) {
            throw "WSL echo did not receive $PublishMarker"
        }

        Assert-LogContains -Path $runtimeLog -Marker "R2FU_WSL2_DISCOVERY_SMOKE_PASS"
        Assert-NoCrashMarkers -Path $runtimeLog
        Write-Host "R2FU_WSL2_DISCOVERY_BATCHMODE_GREEN"
    }

    if (-not $SkipPlayStop) {
        $playStopLog = Join-Path $WorkRoot "unity-play-stop-smoke.log"
        Set-UnityDiscoveryEnv -WslIp $WslIp
        $unityPlayStop = Start-Process -FilePath $UnityEditor `
            -ArgumentList @(
                "-projectPath", $ProjectPath,
                "-executeMethod", "R2FUWsl2DiscoverySmoke.RunPlayStop",
                "-logFile", $playStopLog
            ) `
            -PassThru

        $playStopExit = Wait-ProcessOrKill -Process $unityPlayStop -TimeoutSeconds 240 -Label "Unity Play/Stop smoke"
        if ($playStopExit -ne 0) {
            throw "Unity Play/Stop smoke failed with exit code $playStopExit"
        }

        Assert-LogContains -Path $playStopLog -Marker "R2FU_WSL2_PLAY_STOP_SMOKE_PASS"
        Assert-NoCrashMarkers -Path $playStopLog
        Write-Host "R2FU_WSL2_PLAY_STOP_GREEN"
    }

    Write-Host "R2FU_WSL2_FASTDDS_RUNTIME_SMOKE_GREEN"
}
finally {
    if ($unityRuntime -ne $null -and -not $unityRuntime.HasExited) {
        try { & taskkill /PID $unityRuntime.Id /T /F 2>$null | Out-Null } catch {}
    }
    if ($unityPlayStop -ne $null -and -not $unityPlayStop.HasExited) {
        try { & taskkill /PID $unityPlayStop.Id /T /F 2>$null | Out-Null } catch {}
    }
    if ($wslEcho -ne $null -and -not $wslEcho.HasExited) {
        try { & taskkill /PID $wslEcho.Id /T /F 2>$null | Out-Null } catch {}
    }
    if ($server -ne $null -and -not $server.HasExited) {
        try { & taskkill /PID $server.Id /T /F 2>$null | Out-Null } catch {}
    }
    # Terminate only the Linux process groups launched by this smoke run (verified by run token).
    Stop-WslTrackedProcess -PidFile $wslEchoPidFile
    Stop-WslTrackedProcess -PidFile $serverPidFile
    Write-Host "--- fastdds server stdout ---"
    Get-Content -Raw -LiteralPath $serverOut -ErrorAction SilentlyContinue | Write-Host
    Write-Host "--- fastdds server stderr ---"
    Get-Content -Raw -LiteralPath $serverErr -ErrorAction SilentlyContinue | Write-Host
}
