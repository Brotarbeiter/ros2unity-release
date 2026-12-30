param(
    [string]$UnityEditor = "C:\Program Files\Unity\Hub\Editor\6000.3.14f1\Editor\Unity.exe",
    [string]$WorkspaceRoot = "",
    [string]$ProjectPath = "",
    [string]$WorkRoot = "",
    [string]$WslDistro = "Ubuntu",
    [string]$DomainId = "134",
    [string]$PublishTopic = "r2fu_local_default_r2fu_to_win",
    [string]$SubscribeTopic = "r2fu_local_default_win_to_r2fu",
    [switch]$FailOnUnityCrash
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
    $WorkRoot = Join-Path $WorkspaceRoot ".build\wsl2-r2fu-default-discovery-smoke"
}

$PublishMarker = "r2fu_to_win_local_default"
$SubscribeMarker = "win_to_r2fu_local_default"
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

function Wait-LogContains {
    param([string]$Path, [string]$Marker, [int]$TimeoutSeconds)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $text = Get-Content -Raw -LiteralPath $Path -ErrorAction SilentlyContinue
        if ($text -match [regex]::Escape($Marker)) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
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

function Set-UnityDefaultDiscoveryEnv {
    $env:ROS_DOMAIN_ID = $DomainId
    $env:RMW_IMPLEMENTATION = "rmw_fastrtps_cpp"
    $env:ROS_AUTOMATIC_DISCOVERY_RANGE = "SUBNET"
    Remove-Item Env:\ROS_DISCOVERY_SERVER -ErrorAction SilentlyContinue
    Remove-Item Env:\FASTRTPS_DEFAULT_PROFILES_FILE -ErrorAction SilentlyContinue
    Remove-Item Env:\FASTDDS_DEFAULT_PROFILES_FILE -ErrorAction SilentlyContinue
    Remove-Item Env:\SKIP_DEFAULT_XML -ErrorAction SilentlyContinue
}

function New-WslDefaultDiscoveryCommand {
    param(
        [string]$Ros2Command,
        [string]$PidFileWsl
    )

    $pidFileLiteral = ConvertTo-BashSingleQuoted $PidFileWsl
    $tokenLiteral = ConvertTo-BashSingleQuoted $WslRunToken
    return @"
set -eo pipefail
export R2FU_SMOKE_RUN_ID=$tokenLiteral
echo `$`$ > $pidFileLiteral
source /opt/ros/jazzy/setup.bash
export ROS_DOMAIN_ID='$DomainId'
export RMW_IMPLEMENTATION='rmw_fastrtps_cpp'
export ROS_AUTOMATIC_DISCOVERY_RANGE='SUBNET'
unset ROS_DISCOVERY_SERVER
unset FASTRTPS_DEFAULT_PROFILES_FILE
unset FASTDDS_DEFAULT_PROFILES_FILE
unset SKIP_DEFAULT_XML
exec $Ros2Command
"@
}

Require-Path $UnityEditor "Unity editor"
Require-Path $ProjectPath "Unity smoke project"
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

$runtimeLog = Join-Path $WorkRoot "unity-default-discovery-smoke.log"
$wslEchoOut = Join-Path $WorkRoot "wsl-echo-r2fu-to-wsl.out.log"
$wslEchoErr = Join-Path $WorkRoot "wsl-echo-r2fu-to-wsl.err.log"
$wslPubOut = Join-Path $WorkRoot "wsl-pub-wsl-to-r2fu.out.log"
$wslPubErr = Join-Path $WorkRoot "wsl-pub-wsl-to-r2fu.err.log"

$unityRuntime = $null
$wslEcho = $null
$wslPub = $null
$wslEchoPidFile = Join-Path $WorkRoot "wsl-echo.pid"
$wslPubPidFile = Join-Path $WorkRoot "wsl-pub.pid"

try {
    Write-Host "R2FU WSL2 default discovery smoke"
    Write-Host "ROS_DOMAIN_ID=$DomainId"
    Write-Host "RMW_IMPLEMENTATION=rmw_fastrtps_cpp"
    Write-Host "ROS_DISCOVERY_SERVER=<unset>"
    Write-Host "ROS_AUTOMATIC_DISCOVERY_RANGE=SUBNET"

    $wslEchoScript = Join-Path $WorkRoot "wsl-echo.sh"
    $wslEchoPidFileWsl = (& wsl.exe -d $WslDistro -e wslpath -a $wslEchoPidFile).Trim()
    if ([string]::IsNullOrWhiteSpace($wslEchoPidFileWsl)) {
        throw "Could not convert WSL echo PID file path: $wslEchoPidFile"
    }
    $wslEchoCommand = New-WslDefaultDiscoveryCommand `
        -Ros2Command "timeout 120 ros2 topic echo --once /$PublishTopic std_msgs/msg/String" `
        -PidFileWsl $wslEchoPidFileWsl
    $wslEchoScriptWsl = Write-WslShellScript -Path $wslEchoScript -Content $wslEchoCommand
    $wslEchoArgs = @("-d", $WslDistro, "-e", "setsid", "bash", $wslEchoScriptWsl)
    $wslEcho = Start-Process -FilePath "wsl.exe" `
        -ArgumentList $wslEchoArgs `
        -RedirectStandardOutput $wslEchoOut `
        -RedirectStandardError $wslEchoErr `
        -WindowStyle Hidden `
        -PassThru

    Set-UnityDefaultDiscoveryEnv
    $unityRuntime = Start-Process -FilePath $UnityEditor `
        -ArgumentList @(
            "-projectPath", $ProjectPath,
            "-batchmode",
            "-nographics",
            "-quit",
            "-executeMethod", "R2FUWsl2DiscoverySmoke.RunRuntimeLocalDefault",
            "-logFile", $runtimeLog
        ) `
        -WindowStyle Hidden `
        -PassThru

    $subscriberReady = Wait-LogContains -Path $runtimeLog -Marker "R2FU_LOCAL_DEFAULT_SUBSCRIBER_READY" -TimeoutSeconds 180
    if (-not $subscriberReady) {
        throw "Timed out waiting for R2FU_LOCAL_DEFAULT_SUBSCRIBER_READY"
    }

    $wslPubScript = Join-Path $WorkRoot "wsl-pub.sh"
    $wslPubPidFileWsl = (& wsl.exe -d $WslDistro -e wslpath -a $wslPubPidFile).Trim()
    if ([string]::IsNullOrWhiteSpace($wslPubPidFileWsl)) {
        throw "Could not convert WSL publisher PID file path: $wslPubPidFile"
    }
    $wslPubCommand = New-WslDefaultDiscoveryCommand `
        -Ros2Command "timeout 120 ros2 topic pub -w 0 --times 20 -r 5 /$SubscribeTopic std_msgs/msg/String `"{data: $SubscribeMarker}`"" `
        -PidFileWsl $wslPubPidFileWsl
    $wslPubScriptWsl = Write-WslShellScript -Path $wslPubScript -Content $wslPubCommand
    $wslPubArgs = @("-d", $WslDistro, "-e", "setsid", "bash", $wslPubScriptWsl)
    $wslPub = Start-Process -FilePath "wsl.exe" `
        -ArgumentList $wslPubArgs `
        -RedirectStandardOutput $wslPubOut `
        -RedirectStandardError $wslPubErr `
        -WindowStyle Hidden `
        -PassThru

    $unityExit = Wait-ProcessOrKill -Process $unityRuntime -TimeoutSeconds 240 -Label "Unity default discovery smoke"
    Wait-ProcessOrKill -Process $wslEcho -TimeoutSeconds 30 -Label "WSL echo" | Out-Null
    if ($wslPub -ne $null -and -not $wslPub.HasExited) {
        Wait-ProcessOrKill -Process $wslPub -TimeoutSeconds 30 -Label "WSL publisher" | Out-Null
    }

    $unityText = Get-Content -Raw -LiteralPath $runtimeLog -ErrorAction SilentlyContinue
    $wslEchoText = (Get-Content -Raw -LiteralPath $wslEchoOut -ErrorAction SilentlyContinue) +
        (Get-Content -Raw -LiteralPath $wslEchoErr -ErrorAction SilentlyContinue)

    $unityReceived = $unityText -match [regex]::Escape("R2FU_LOCAL_DEFAULT_RECEIVED=$SubscribeMarker")
    $unityPass = $unityText -match [regex]::Escape("R2FU_LOCAL_DEFAULT_SMOKE_PASS")
    $wslReceived = $wslEchoText -match [regex]::Escape($PublishMarker)

    Write-Host "Unity exit code: $unityExit"
    Write-Host "Unity received WSL marker: $unityReceived"
    Write-Host "Unity pass marker: $unityPass"
    Write-Host "WSL received R2FU marker: $wslReceived"

    if ($unityReceived -and $unityPass -and $wslReceived) {
        Write-Host "R2FU_WSL2_DEFAULT_DISCOVERY_COMMUNICATION_GREEN"
        if ($unityExit -eq 0) {
            Write-Host "R2FU_WSL2_DEFAULT_DISCOVERY_PROCESS_GREEN"
            exit 0
        }

        Write-Host "R2FU_WSL2_DEFAULT_DISCOVERY_PROCESS_RED_EXIT_$unityExit" -ForegroundColor Yellow
        if ($FailOnUnityCrash) {
            exit 1
        }
        exit 0
    }

    Write-Host "R2FU_WSL2_DEFAULT_DISCOVERY_COMMUNICATION_RED" -ForegroundColor Red
    exit 1
}
finally {
    if ($unityRuntime -ne $null -and -not $unityRuntime.HasExited) {
        try { & taskkill /PID $unityRuntime.Id /T /F 2>$null | Out-Null } catch {}
    }
    if ($wslEcho -ne $null -and -not $wslEcho.HasExited) {
        try { & taskkill /PID $wslEcho.Id /T /F 2>$null | Out-Null } catch {}
    }
    if ($wslPub -ne $null -and -not $wslPub.HasExited) {
        try { & taskkill /PID $wslPub.Id /T /F 2>$null | Out-Null } catch {}
    }
    # Terminate only the Linux process groups launched by this smoke run (verified by run token).
    Stop-WslTrackedProcess -PidFile $wslEchoPidFile
    Stop-WslTrackedProcess -PidFile $wslPubPidFile
}
