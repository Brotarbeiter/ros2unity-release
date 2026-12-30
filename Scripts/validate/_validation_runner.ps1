# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0
# Logged command, asset-sanity, overlay, and compile-surface helpers for run_r2fu_windows_validation.ps1.

function Invoke-LoggedCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][string]$Executable,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )

    Require-Path -Path $WorkingDirectory -Label "$Name working directory"
    $logPath = Join-Path -Path $reportRoot -ChildPath (($Name -replace "[^A-Za-z0-9_.-]", "_") + ".log")
    $commandText = ($Executable + " " + (($Arguments | ForEach-Object {
        if ($_ -match "\s") { '"' + $_ + '"' } else { $_ }
    }) -join " "))

    Write-Host ""
    Write-Host "==> $Name" -ForegroundColor Cyan
    Write-Host "cwd: $WorkingDirectory"
    Write-Host "cmd: $commandText"
    Write-Host "log: $logPath"

    if ($DryRun) {
        Add-ResultRow -Name $Name -Command $commandText -WorkingDirectory $WorkingDirectory -ExitCode 0 -LogPath $logPath -Elapsed ([TimeSpan]::Zero)
        return
    }

    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    Push-Location $WorkingDirectory
    $logWriter = $null
    $stdoutPath = $null
    $stderrPath = $null
    try {
        $logWriter = [System.IO.StreamWriter]::new($logPath, $false, [System.Text.UTF8Encoding]::new($false))
        $logWriter.WriteLine("==> $Name")
        $logWriter.WriteLine("cwd: $WorkingDirectory")
        $logWriter.WriteLine("cmd: $commandText")
        $logWriter.WriteLine("")

        $positions = @{
            stdout = [int64]0
            stderr = [int64]0
            lastOutput = Get-Date
            lastHeartbeat = Get-Date
        }

        function Write-CommandOutput {
            param(
                [Parameter(Mandatory = $true)][string]$Path,
                [Parameter(Mandatory = $true)][string]$Key,
                [Parameter(Mandatory = $true)][bool]$IsError
            )

            if (-not (Test-Path -LiteralPath $Path)) {
                return
            }

            $stream = $null
            $reader = $null
            try {
                $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
                [void]$stream.Seek($positions[$Key], [System.IO.SeekOrigin]::Begin)
                $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8, $true)
                $text = $reader.ReadToEnd()
                $positions[$Key] = $stream.Position
            }
            finally {
                if ($null -ne $reader) {
                    $reader.Dispose()
                }
                elseif ($null -ne $stream) {
                    $stream.Dispose()
                }
            }

            if ([string]::IsNullOrEmpty($text)) {
                return
            }

            $positions["lastOutput"] = Get-Date
            foreach ($line in ($text -split "\r?\n")) {
                if ($line.Length -eq 0) {
                    continue
                }
                $logWriter.WriteLine($line)
                $logWriter.Flush()
                if ($IsError) {
                    if ($line -match "ERRORFailed to load RTI Connext DDS Micro" -or
                        $line -match "^Link libraries:" -or
                        $line -match "^--- stderr:") {
                        Write-Host $line -ForegroundColor DarkYellow
                    }
                    else {
                        Write-Host $line -ForegroundColor Yellow
                    }
                }
                else {
                    Write-Host $line
                }
            }
        }

        $startInfo = [System.Diagnostics.ProcessStartInfo]::new()
        $startInfo.FileName = $Executable
        $startInfo.Arguments = (($Arguments | ForEach-Object {
            if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
        }) -join " ")
        $startInfo.WorkingDirectory = $WorkingDirectory
        $startInfo.UseShellExecute = $false
        $stdoutPath = Join-Path -Path $reportRoot -ChildPath (($Name -replace "[^A-Za-z0-9_.-]", "_") + ".stdout.tmp")
        $stderrPath = Join-Path -Path $reportRoot -ChildPath (($Name -replace "[^A-Za-z0-9_.-]", "_") + ".stderr.tmp")
        $startInfo.RedirectStandardOutput = $false
        $startInfo.RedirectStandardError = $false
        $startInfo.RedirectStandardInput = $false

        $process = [System.Diagnostics.Process]::new()
        $process.StartInfo = $startInfo
        $commandForCmd = '"' + ($Executable -replace '"', '\"') + '" ' + $startInfo.Arguments +
            ' > "' + $stdoutPath + '" 2> "' + $stderrPath + '"'
        $startInfo.FileName = "$env:ComSpec"
        $startInfo.Arguments = "/d /s /c `"$commandForCmd`""
        [void]$process.Start()
        while (-not $process.HasExited) {
            Write-CommandOutput -Path $stdoutPath -Key "stdout" -IsError $false
            Write-CommandOutput -Path $stderrPath -Key "stderr" -IsError $true

            $now = Get-Date
            if (($now - $positions["lastOutput"]).TotalSeconds -ge 15 -and
                ($now - $positions["lastHeartbeat"]).TotalSeconds -ge 15) {
                $heartbeat = "[still running] $Name elapsed=$([Math]::Round($watch.Elapsed.TotalSeconds, 1))s log=$logPath"
                $logWriter.WriteLine($heartbeat)
                $logWriter.Flush()
                Write-Host $heartbeat -ForegroundColor DarkGray
                $positions["lastHeartbeat"] = $now
            }

            Start-Sleep -Milliseconds 500
        }
        $process.WaitForExit()
        Write-CommandOutput -Path $stdoutPath -Key "stdout" -IsError $false
        Write-CommandOutput -Path $stderrPath -Key "stderr" -IsError $true
        $exitCode = $process.ExitCode

        $logWriter.WriteLine("")
        $logWriter.WriteLine("exitCode: $exitCode")
        $logWriter.WriteLine("elapsedSeconds: $([Math]::Round($watch.Elapsed.TotalSeconds, 3))")
    }
    finally {
        if ($null -ne $logWriter) {
            $logWriter.Dispose()
        }
        if ($stdoutPath -and (Test-Path -LiteralPath $stdoutPath)) {
            Remove-Item -LiteralPath $stdoutPath -Force
        }
        if ($stderrPath -and (Test-Path -LiteralPath $stderrPath)) {
            Remove-Item -LiteralPath $stderrPath -Force
        }
        Pop-Location
        $watch.Stop()
    }

    Add-ResultRow -Name $Name -Command $commandText -WorkingDirectory $WorkingDirectory -ExitCode $exitCode -LogPath $logPath -Elapsed $watch.Elapsed
    if ($exitCode -ne 0) {
        throw "$Name failed with exit code $exitCode. See $logPath"
    }
}

function Invoke-RosCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][string[]]$Command
    )

    $python = Resolve-RequiredCommand -Name "python" -Hint "Install Python or run from a terminal where Python is on PATH."
    $args = @($envScript, "--temp-root", $mappedTempRoot, "--quiet", "--") + $Command
    Invoke-LoggedCommand -Name $Name -WorkingDirectory $WorkingDirectory -Executable $python -Arguments $args
}

function Invoke-AssetSanity {
    $name = "asset sanity"
    $logPath = Join-Path -Path $reportRoot -ChildPath "asset_sanity.log"
    Write-Host ""
    Write-Host "==> $name" -ForegroundColor Cyan
    Write-Host "root: $pluginRoot"
    Write-Host "log: $logPath"

    if ($DryRun) {
        Add-ResultRow -Name $name -Command "asset file sanity checks" -WorkingDirectory $workspaceRoot -ExitCode 0 -LogPath $logPath -Elapsed ([TimeSpan]::Zero)
        return
    }

    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $requiredFiles = @(
        "ros2cs_common.dll",
        "ros2cs_core.dll",
        "composition_interfaces_assembly.dll",
        "lifecycle_msgs_assembly.dll",
        "statistics_msgs_assembly.dll",
        "stereo_msgs_assembly.dll",
        "Windows\x86_64\static_transform_broadcaster_node.dll",
        "Windows\x86_64\tf2.dll",
        "Windows\x86_64\tf2_ros.dll",
        "Windows\x86_64\metadata_ros2cs.xml",
        "Windows\x86_64\class_loader.dll",
        "Windows\x86_64\rcl.dll",
        "Windows\x86_64\rmw_implementation.dll",
        "Windows\x86_64\yaml.dll",
        "Windows\x86_64\yaml-cpp.dll",
        "Windows\x86_64\spdlog.dll",
        "Windows\x86_64\share\ament_index\resource_index\packages\rmw_implementation",
        "Windows\x86_64\share\ament_index\resource_index\rmw_typesupport\rmw_fastrtps_cpp",
        "StreamingAssets\Ros2ForUnity\share\ament_index\resource_index\packages\rmw_implementation",
        "StreamingAssets\Ros2ForUnity\share\ament_index\resource_index\rmw_typesupport\rmw_fastrtps_cpp"
    )
    if ($RosDistro -eq "lyrical") {
        $requiredFiles += @(
            "type_description_interfaces_assembly.dll",
            "Windows\x86_64\fmt.dll",
            "Windows\x86_64\fastdds-3.6.dll",
            "Windows\x86_64\libssl-3-x64.dll",
            "Windows\x86_64\libcrypto-3-x64.dll",
            "Windows\x86_64\rcl_logging_implementation.dll",
            "Windows\x86_64\rosidl_buffer_backend_registry.dll",
            "Windows\x86_64\rosidl_dynamic_typesupport_fastrtps.dll",
            "Windows\x86_64\share\ament_index\resource_index\packages\rosidl_buffer_backend",
            "Windows\x86_64\share\ament_index\resource_index\packages\rosidl_dynamic_typesupport_fastrtps",
            "StreamingAssets\Ros2ForUnity\share\ament_index\resource_index\packages\rosidl_buffer_backend",
            "StreamingAssets\Ros2ForUnity\share\ament_index\resource_index\packages\rosidl_dynamic_typesupport_fastrtps"
        )
    }
    elseif ($RosDistro -eq "humble") {
        $requiredFiles += @(
            "actionlib_msgs_assembly.dll",
            "Windows\x86_64\fastrtps-2.6.dll",
            "Windows\x86_64\libssl-1_1-x64.dll",
            "Windows\x86_64\libcrypto-1_1-x64.dll",
            "Windows\x86_64\rcl_logging_spdlog.dll"
        )
    }
    else {
        $requiredFiles += @(
            "type_description_interfaces_assembly.dll",
            "Windows\x86_64\fmt.dll",
            "Windows\x86_64\fastrtps-2.14.dll",
            "Windows\x86_64\libssl-3-x64.dll",
            "Windows\x86_64\libcrypto-3-x64.dll",
            "Windows\x86_64\rcl_logging_spdlog.dll"
        )
    }

    $lines = New-Object System.Collections.Generic.List[string]
    $missing = New-Object System.Collections.Generic.List[string]
    $assetInstallRoot = Split-Path -Parent $assetRoot
    foreach ($relativePath in $requiredFiles) {
        $checkRoot = if ($relativePath.StartsWith("StreamingAssets\")) { $assetInstallRoot } else { $pluginRoot }
        $candidate = Join-Path -Path $checkRoot -ChildPath $relativePath
        $exists = Test-Path -LiteralPath $candidate -PathType Leaf
        $lines.Add(("{0}: {1}" -f $relativePath, $exists)) | Out-Null
        if (-not $exists) {
            $missing.Add($relativePath) | Out-Null
        }
    }

    $expectedZip = $effectiveNativePluginExpectedZip
    $expectedSha256 = if ([string]::IsNullOrWhiteSpace($NativePluginExpectedSha256)) {
        $nativePluginBaseline.sha256.$RosDistro
    } else {
        $NativePluginExpectedSha256
    }
    $inventoryReport = Join-Path -Path $reportRoot -ChildPath "native_plugin_inventory.json"
    if (Test-Path -LiteralPath $expectedZip) {
        $inventoryArgs = @(
            "python",
            $nativePluginInventoryScript,
            "--asset-dir", $assetRoot,
            "--expected-zip", $expectedZip,
            "--expected-sha256", $expectedSha256,
            "--ros-distro", $RosDistro,
            "--report", $inventoryReport
        )
        if ([string]::IsNullOrWhiteSpace($NativePluginExpectedZip)) {
            $inventoryArgs += @("--expected-removed-config", $nativePluginBaselinePath)
        }
        Invoke-RosCommand `
            -Name "native plugin inventory" `
            -WorkingDirectory $workspaceRoot `
            -Command $inventoryArgs
    } elseif ($RequireNativePluginInventory -or -not [string]::IsNullOrWhiteSpace($NativePluginExpectedZip)) {
        throw "Required native plugin baseline ZIP missing: $expectedZip"
    } else {
        Write-Warning ("Native plugin baseline ZIP not present: {0}. Checking forbidden DLLs only; restore the baseline with Scripts\validate\fetch_r2fu_inventory_baseline.py --ros-distro {1}" -f $expectedZip, $RosDistro)
        Invoke-RosCommand `
            -Name "native plugin forbidden DLLs" `
            -WorkingDirectory $workspaceRoot `
            -Command @(
                "python",
                $nativePluginInventoryScript,
                "--asset-dir", $assetRoot,
                "--ros-distro", $RosDistro,
                "--report", $inventoryReport
            )
        $lines.Add("nativePluginInventory: forbidden DLLs only; baseline not present") | Out-Null
    }

    $fileCount = if (Test-Path -LiteralPath $assetRoot) {
        (Get-ChildItem -LiteralPath $assetRoot -Recurse -File | Measure-Object).Count
    } else {
        0
    }
    $lines.Add("assetFileCount: $fileCount") | Out-Null
    $lines | Set-Content -LiteralPath $logPath -Encoding UTF8
    $watch.Stop()

    $exitCode = if ($missing.Count -eq 0) { 0 } else { 1 }
    Add-ResultRow -Name $name -Command "asset file sanity checks" -WorkingDirectory $workspaceRoot -ExitCode $exitCode -LogPath $logPath -Elapsed $watch.Elapsed
    if ($missing.Count -gt 0) {
        throw "Asset sanity failed. Missing: $($missing -join ', '). See $logPath"
    }
}

function Invoke-Ros2csOverlayClosure {
    Invoke-RosCommand `
        -Name "ros2cs overlay closure" `
        -WorkingDirectory $workspaceRoot `
        -Command @(
            "python",
            $overlayValidationScript,
            "--install-base", $mappedRos2csInstall,
            "--ros2-root", $ros2Root
        )
}


function Invoke-R2fuNativePluginCompileSurface {
    $command = @(
        $nativePluginCompileSurfaceScript,
        "--r2fu-root", $mappedR2fuRoot,
        "--scratch-root", $mappedTempRoot
    )
    $python = Resolve-RequiredCommand -Name "python" -Hint "Install Python or run from a terminal where Python is on PATH."
    Invoke-LoggedCommand -Name "r2fu native plugin compile surface" -WorkingDirectory $workspaceRoot -Executable $python -Arguments $command
}

foreach ($pathInfo in @(
    @{ Path = $buildRoot; Label = "build root" },
    @{ Path = $buildBase; Label = "build base" },
    @{ Path = $logBase; Label = "log base" },
    @{ Path = $testLogBase; Label = "test log base" },
    @{ Path = $tempRoot; Label = "temp root" },
    @{ Path = $reportRoot; Label = "report root" },
    @{ Path = $r2fuRoot; Label = "ros2-for-unity repository" },
    @{ Path = $ros2csRoot; Label = "ros2cs repository" }
)) {
    Assert-PathUnder -Path $pathInfo.Path -Root $workspaceRoot -Label $pathInfo.Label
}

