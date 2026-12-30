<#
Copyright (c) 2026 Jianbin Liu.

Modifications by Jianbin Liu:
- Disabled shared compiler and MSBuild servers so clean distro rebuilds do not retain locks under the script-owned temporary root.
- Added a ros2cs overlay closure gate before ros2cs test execution.
- Routes child-process temporary output to the script-owned workspace root.
- Added isolated source and run-root parameters for parallel release matrix execution.
- Treats ParallelWorkers as the bounded native-job limit for one isolated R2FU child.
- Added owned subst-drive mappings so MSVC receives short logical paths while artifacts remain at long physical paths.
- Recorded the Visual Studio toolchain, .NET SDK and ROS 2 root of runs that build, and failed fast on CMake caches built by another compiler.
- Read the baseline tag, path and SHA-256 from native_inventory_baseline.json, and kept the forbidden DLL check when the baseline ZIP is absent.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

.SYNOPSIS
Runs the Windows full validation ladder for Ros2ForUnity.

.DESCRIPTION
This wrapper derives all paths from its own location. It does not hard-code a
machine-specific workspace path, and it keeps build/log/temp/report output
inside the workspace .build directory.

Default ladder:
1. Check the selected ROS 2 Windows build environment.
2. Build the Ros2ForUnity standalone asset with ros2cs tests enabled.
3. Run ros2cs_tests.
4. Collect verbose colcon test results.
5. Check required managed and native plugin files in the staged Unity asset.

.EXAMPLE
.\Scripts\validate\run_r2fu_windows_validation.ps1

.EXAMPLE
.\Scripts\validate\run_r2fu_windows_validation.ps1 -Clean -ParallelWorkers 8

.PARAMETER ParallelWorkers
Maximum native Ninja jobs for this R2FU child. R2FU serializes colcon package
scheduling so this value remains a real per-child limit.

.PARAMETER Redeploy
Refresh both Unity asset directories from the standalone installation already
under RunRoot. Use with SkipBuild and an existing Ros2ForUnity staging tree.

.EXAMPLE
.\Scripts\validate\run_r2fu_windows_validation.ps1 -DryRun
#>

[CmdletBinding()]
param(
    [switch]$Clean,
    [switch]$DryRun,
    [switch]$SkipBuild,
    [switch]$Redeploy,
    [switch]$SkipTests,
    [switch]$SkipAssetSanity,
    [switch]$ConsoleDirect,
    [switch]$QuietBuild,
    [ValidateSet("humble", "jazzy", "lyrical")]
    [string]$RosDistro = "jazzy",
    [ValidateRange(1, 256)]
    [int]$ParallelWorkers = [System.Environment]::ProcessorCount,
    [string]$R2fuRoot,
    [string]$Ros2csRoot,
    [string]$RunRoot,
    [string]$NativePluginExpectedZip,
    [string]$NativePluginExpectedSha256,
    [switch]$RequireNativePluginInventory
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
if ($Redeploy -and (-not $SkipBuild -or $Clean)) {
    throw "-Redeploy requires -SkipBuild without -Clean."
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$workspaceRoot = [System.IO.Path]::GetFullPath((Join-Path -Path $scriptDir -ChildPath "..\.."))
$workspaceBuildRoot = Join-Path -Path $workspaceRoot -ChildPath ".build"
$hasExplicitRunRoot = -not [string]::IsNullOrWhiteSpace($RunRoot)
if ($hasExplicitRunRoot) {
    $workspaceBuildRootFull = [System.IO.Path]::GetFullPath($workspaceBuildRoot).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
    $buildRoot = [System.IO.Path]::GetFullPath($RunRoot).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
    $workspaceBuildPrefix = $workspaceBuildRootFull + [System.IO.Path]::DirectorySeparatorChar
    if (-not $buildRoot.StartsWith($workspaceBuildPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "RunRoot must stay below '$workspaceBuildRootFull'. Got '$buildRoot'."
    }

    # A release matrix invocation owns every mutable build product below this run root.
    $buildBase = Join-Path -Path $buildRoot -ChildPath "build"
    $logBase = Join-Path -Path $buildRoot -ChildPath "log"
    $testLogBase = Join-Path -Path $buildRoot -ChildPath "test-log"
    $tempRoot = Join-Path -Path $buildRoot -ChildPath "tmp"
    $reportRoot = Join-Path -Path $buildRoot -ChildPath "reports"
} else {
    $buildRoot = $workspaceBuildRoot
    $pathSuffix = if ($RosDistro -eq "jazzy") { "" } else { "_$RosDistro" }
    $buildBase = Join-Path -Path $buildRoot -ChildPath "b$pathSuffix"
    $logBase = Join-Path -Path $buildRoot -ChildPath "l$pathSuffix"
    $testLogBase = Join-Path -Path $buildRoot -ChildPath "tl$pathSuffix"
    $tempRoot = Join-Path -Path $buildRoot -ChildPath "tmp"
    $reportRoot = Join-Path -Path $buildRoot -ChildPath "reports"
}
$runId = Get-Date -Format "yyyyMMdd-HHmmss"
$summaryPath = Join-Path -Path $reportRoot -ChildPath "r2fu-$RosDistro-windows-full-validation-$runId.json"

# Keep compiler-server state inside this invocation so -Clean can remove the temporary root on the next distro build.
$env:UseSharedCompilation = "false"
$env:DOTNET_CLI_DO_NOT_USE_MSBUILD_SERVER = "1"
$env:MSBUILDDISABLENODEREUSE = "1"

function Resolve-SourceRepo {
    param([Parameter(Mandatory = $true)][string]$Name)

    $thirdPartyPath = Join-Path -Path $workspaceRoot -ChildPath "third-party\$Name"
    if (Test-Path -LiteralPath $thirdPartyPath) {
        return $thirdPartyPath
    }
    return (Join-Path -Path $workspaceRoot -ChildPath $Name)
}

$r2fuRoot = if ([string]::IsNullOrWhiteSpace($R2fuRoot)) {
    Resolve-SourceRepo "ros2-for-unity"
} else {
    [System.IO.Path]::GetFullPath($R2fuRoot)
}
$ros2csRoot = if ([string]::IsNullOrWhiteSpace($Ros2csRoot)) {
    Resolve-SourceRepo "ros2cs"
} else {
    [System.IO.Path]::GetFullPath($Ros2csRoot)
}
$envScriptByDistro = @{
    humble = "Enter-Ros2HumbleEnv.py"
    jazzy = "Enter-Ros2JazzyEnv.py"
    lyrical = "Enter-Ros2LyricalEnv.py"
}
$envScriptName = $envScriptByDistro[$RosDistro]
$envScript = Join-Path -Path $workspaceRoot -ChildPath "Scripts\env\$envScriptName"
$r2fuBuildScript = Join-Path -Path $r2fuRoot -ChildPath "build.ps1"
$ros2csInstall = if ($hasExplicitRunRoot) {
    Join-Path -Path $buildRoot -ChildPath "install"
} else {
    Join-Path -Path $ros2csRoot -ChildPath "install-$RosDistro"
}
$ros2Root = Join-Path -Path $workspaceRoot -ChildPath "ros2-windows\ros2_$RosDistro"
$overlayValidationScript = Join-Path -Path $workspaceRoot -ChildPath "Scripts\validate\validate_ros2cs_overlay.py"
$nativePluginCompileSurfaceScript = Join-Path -Path $workspaceRoot -ChildPath "Scripts\validate\verify_r2fu_native_plugin_bootstrap.py"
$nativePluginInventoryScript = Join-Path -Path $workspaceRoot -ChildPath "Scripts\validate\validate_r2fu_native_plugin_inventory.py"
$opensslPreflightScript = Join-Path -Path $workspaceRoot -ChildPath "Scripts\validate\validate_r2fu_windows_openssl.py"
$assetRoot = Join-Path -Path $r2fuRoot -ChildPath "install\asset\Ros2ForUnity"
$nativePluginBaselinePath = Join-Path -Path $PSScriptRoot -ChildPath "native_inventory_baseline.json"
$nativePluginBaseline = Get-Content -LiteralPath $nativePluginBaselinePath -Raw | ConvertFrom-Json
$defaultNativePluginExpectedZip = Join-Path -Path $workspaceRoot -ChildPath ("{0}\{1}\windows_x86_64\Ros2ForUnity_{1}_standalone_windows_x86_64.zip" -f $nativePluginBaseline.localDir, $RosDistro)
$effectiveNativePluginExpectedZip = if ([string]::IsNullOrWhiteSpace($NativePluginExpectedZip)) {
    $defaultNativePluginExpectedZip
} else {
    [System.IO.Path]::GetFullPath($NativePluginExpectedZip)
}
if ($RequireNativePluginInventory -and -not $DryRun -and -not (Test-Path -LiteralPath $effectiveNativePluginExpectedZip)) {
    throw "Required native plugin baseline ZIP missing: $effectiveNativePluginExpectedZip"
}
$pluginRoot = Join-Path -Path $assetRoot -ChildPath "Plugins"

$script:Rows = New-Object System.Collections.Generic.List[object]
$script:SubstMappings = New-Object System.Collections.Generic.List[object]
$script:SubstExecutable = $null
$script:Toolchain = $null
$script:SubstDriveCandidates = @("R", "S", "T", "U", "V", "W", "X", "Y", "Z", "Q", "P", "O", "N", "M", "L", "K", "J", "I", "H", "G", "F")
$script:PathMapping = [ordered]@{
    enabled = $false
    mode = "subst"
    drives = [ordered]@{}
    physicalRunRoot = $buildRoot
    physicalR2fuRoot = $r2fuRoot
    physicalRos2csRoot = $ros2csRoot
    physicalRos2csBuildBase = $buildBase
    physicalRos2csInstallBase = $ros2csInstall
    mappedR2fuRoot = $null
    mappedRos2csRoot = $null
    mappedRos2csBuildBase = $null
    mappedRos2csLogBase = $null
    mappedRos2csInstallBase = $null
    mappedTempRoot = $null
}


. (Join-Path -Path $PSScriptRoot -ChildPath "_validation_subst.ps1")
. (Join-Path -Path $PSScriptRoot -ChildPath "_validation_runner.ps1")

function Assert-CachedCompilersMatch {
    param(
        [Parameter(Mandatory = $true)][string]$BuildBase,
        [Parameter(Mandatory = $true)][string]$SelectedCompiler
    )

    # An incremental build reuses each CMakeCache.txt, whose compiler wins over the selected environment.
    $selected = [System.IO.Path]::GetFullPath($SelectedCompiler)
    $mismatches = @()
    foreach ($cache in Get-ChildItem -LiteralPath $BuildBase -Filter "CMakeCache.txt" -File -Recurse -Depth 2 -ErrorAction SilentlyContinue) {
        foreach ($line in Get-Content -LiteralPath $cache.FullName) {
            if ($line -match "^CMAKE_(C|CXX)_COMPILER:[A-Z]+=(.+)$") {
                $cached = [System.IO.Path]::GetFullPath($Matches[2].Trim())
                if (-not [string]::Equals($cached, $selected, [System.StringComparison]::OrdinalIgnoreCase)) {
                    $mismatches += "  $($cache.FullName): $cached"
                }
            }
        }
    }
    if ($mismatches.Count -gt 0) {
        throw ("Toolchain mismatch: the selected compiler is $selected, but existing CMake caches use another compiler. Re-run with -Clean.`n" + ($mismatches -join "`n"))
    }
}

Require-Path -Path $r2fuRoot -Label "ros2-for-unity repository"
Require-Path -Path $ros2csRoot -Label "ros2cs repository"
Require-Path -Path $envScript -Label "$RosDistro environment wrapper"
Require-Path -Path $r2fuBuildScript -Label "Ros2ForUnity build script"
Require-Path -Path $ros2Root -Label "$RosDistro ROS 2 root"
Require-Path -Path $overlayValidationScript -Label "ros2cs overlay validation script"
Require-Path -Path $nativePluginCompileSurfaceScript -Label "R2FU native plugin compile-surface script"

New-Item -ItemType Directory -Force -Path $buildRoot, $reportRoot, $tempRoot | Out-Null

if ($Clean) {
    Remove-OwnedPath -Path $buildBase
    Remove-OwnedPath -Path $logBase
    Remove-OwnedPath -Path $testLogBase
    Remove-OwnedPath -Path $tempRoot
    if (-not $DryRun) {
        $ros2csInstallOwner = if ($hasExplicitRunRoot) { $buildRoot } else { $ros2csRoot }
        Remove-ScopedOwnedPath -Path $ros2csInstall -Root $ros2csInstallOwner -Label "ros2cs install"
    }
}

New-Item -ItemType Directory -Force -Path $buildBase, $logBase, $testLogBase, $tempRoot | Out-Null
if (-not $DryRun) {
    New-Item -ItemType Directory -Force -Path $ros2csInstall | Out-Null
}

$mappedBuildRoot = $null
$mappedR2fuRoot = $null
$mappedRos2csRoot = $null
$mappedBuildBase = $null
$mappedLogBase = $null
$mappedTestLogBase = $null
$mappedRos2csInstall = $null
$mappedTempRoot = $null
$mappedR2fuBuildScript = $null

try {
    # MSVC cannot reliably consume direct extended-length source paths. Keep physical paths intact and map three short logical drive roots.
    $mappedBuildRoot = New-OwnedSubstDrive -Target $buildRoot -Label "build root"
    $mappedR2fuRoot = New-OwnedSubstDrive -Target $r2fuRoot -Label "ros2-for-unity repository"
    $mappedRos2csRoot = New-OwnedSubstDrive -Target $ros2csRoot -Label "ros2cs repository"
    $mappedBuildBase = Get-MappedChildPath -Path $buildBase -PhysicalRoot $buildRoot -MappedRoot $mappedBuildRoot -Label "ros2cs build base"
    $mappedLogBase = Get-MappedChildPath -Path $logBase -PhysicalRoot $buildRoot -MappedRoot $mappedBuildRoot -Label "ros2cs log base"
    $mappedTestLogBase = Get-MappedChildPath -Path $testLogBase -PhysicalRoot $buildRoot -MappedRoot $mappedBuildRoot -Label "ros2cs test log base"
    $mappedTempRoot = Get-MappedChildPath -Path $tempRoot -PhysicalRoot $buildRoot -MappedRoot $mappedBuildRoot -Label "temporary output"
    $mappedRos2csInstall = if ($hasExplicitRunRoot) {
        Get-MappedChildPath -Path $ros2csInstall -PhysicalRoot $buildRoot -MappedRoot $mappedBuildRoot -Label "ros2cs install base"
    } else {
        Get-MappedChildPath -Path $ros2csInstall -PhysicalRoot $ros2csRoot -MappedRoot $mappedRos2csRoot -Label "ros2cs install base"
    }
    $mappedR2fuBuildScript = Join-Path -Path $mappedR2fuRoot -ChildPath "build.ps1"
    Require-Path -Path $mappedR2fuBuildScript -Label "mapped Ros2ForUnity build script"

    $script:PathMapping = [ordered]@{
        enabled = $true
        mode = "subst"
        drives = [ordered]@{
            build = Split-Path -Qualifier $mappedBuildRoot
            r2fu = Split-Path -Qualifier $mappedR2fuRoot
            ros2cs = Split-Path -Qualifier $mappedRos2csRoot
        }
        physicalRunRoot = $buildRoot
        physicalR2fuRoot = $r2fuRoot
        physicalRos2csRoot = $ros2csRoot
        physicalRos2csBuildBase = $buildBase
        physicalRos2csInstallBase = $ros2csInstall
        mappedRunRoot = $mappedBuildRoot
        mappedR2fuRoot = $mappedR2fuRoot
        mappedRos2csRoot = $mappedRos2csRoot
        mappedRos2csBuildBase = $mappedBuildBase
        mappedRos2csLogBase = $mappedLogBase
        mappedRos2csInstallBase = $mappedRos2csInstall
        mappedTempRoot = $mappedTempRoot
    }

    $env:TEMP = $mappedTempRoot
    $env:TMP = $mappedTempRoot
    $env:R2FU_ROS2CS_ROOT = $mappedRos2csRoot
    $env:R2FU_ROS2CS_BUILD_BASE = $mappedBuildBase
    $env:R2FU_ROS2CS_LOG_BASE = $mappedLogBase
    $env:R2FU_ROS2CS_INSTALL_BASE = $mappedRos2csInstall
    # R2FU consumes this as its native Ninja job bound while colcon schedules one package at a time.
    $env:ROS2CS_PARALLEL_WORKERS = [string]$ParallelWorkers

    Invoke-LoggedCommand `
        -Name "$RosDistro environment check" `
        -WorkingDirectory $workspaceRoot `
        -Executable (Resolve-RequiredCommand -Name "python" -Hint "Install Python or run from a terminal where Python is on PATH.") `
        -Arguments @($envScript, "--temp-root", $mappedTempRoot, "--check")
    $envCheckLog = Join-Path -Path $reportRoot -ChildPath ((("$RosDistro environment check") -replace "[^A-Za-z0-9_.-]", "_") + ".log")
    # The toolchain describes binaries this run builds: a dry run reads no fresh check and -SkipBuild builds nothing.
    if (-not $DryRun -and -not $SkipBuild) {
        $envInfo = @{}
        foreach ($line in Get-Content -LiteralPath $envCheckLog) {
            if ($line -match "^(ROS2_ROOT|VS_VERSION|VSDEVCMD|CL)=(.*)$") {
                $envInfo[$Matches[1]] = $Matches[2].Trim()
            }
        }
        if (-not $envInfo["CL"]) {
            throw "$RosDistro environment check did not report the selected cl.exe. See $envCheckLog"
        }
        if (-not $envInfo["ROS2_ROOT"]) {
            throw "$RosDistro environment check did not report ROS2_ROOT. See $envCheckLog"
        }
        Assert-CachedCompilersMatch -BuildBase $buildBase -SelectedCompiler $envInfo["CL"]
        Invoke-RosCommand -Name "dotnet SDK version" -WorkingDirectory $mappedBuildRoot -Command @("dotnet", "--version")
        $dotnetSdk = Get-Content -LiteralPath (Join-Path -Path $reportRoot -ChildPath "dotnet_SDK_version.log") |
            Where-Object { $_ -match "^\d+\.\d+\.\d+\S*$" } | Select-Object -First 1
        if (-not $dotnetSdk) {
            throw "dotnet --version did not report an SDK version in the $RosDistro environment."
        }
        $script:Toolchain = [ordered]@{
            vsVersion = $envInfo["VS_VERSION"]
            vsDevCmd = $envInfo["VSDEVCMD"]
            cl = $envInfo["CL"]
            clFileVersion = if (Test-Path -LiteralPath $envInfo["CL"]) { (Get-Item -LiteralPath $envInfo["CL"]).VersionInfo.FileVersion } else { $null }
            # Select-Object keeps Get-Content's note properties, which ConvertTo-Json would write out.
            dotnetSdk = [string]::Copy($dotnetSdk)
            ros2Root = $envInfo["ROS2_ROOT"]
        }
    }

    if (-not $SkipBuild) {
        $opensslSelection = Join-Path -Path $reportRoot -ChildPath "openssl-$RosDistro-$runId-$PID.json"
        $opensslArgs = @(
            $opensslPreflightScript,
            "--ros-distro", $RosDistro,
            "--ros2-root", $ros2Root,
            "--ros2cs-root", $mappedRos2csRoot,
            "--build-base", $mappedBuildBase
        )
        Invoke-RosCommand `
            -Name "Windows OpenSSL preflight" `
            -WorkingDirectory $workspaceRoot `
            -Command (@("python") + $opensslArgs + @("--record-selection", $opensslSelection))

        Invoke-RosCommand `
            -Name "ros2cs dependency import" `
            -WorkingDirectory $mappedRos2csRoot `
            -Command @(
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy", "Bypass",
                "-File", (Join-Path -Path $mappedRos2csRoot -ChildPath "get_repos.ps1")
            )

        $buildArgs = @(
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-File", $mappedR2fuBuildScript,
            "-standalone",
            "-with_tests"
        )
        if ($Clean) {
            $buildArgs += @("-clean_install", "-skip_ros2cs_clean")
        }
        if ($QuietBuild -and -not $ConsoleDirect) {
            $buildArgs += "-quiet"
        }
        if ($ConsoleDirect) {
            $buildArgs += "-console_direct"
        }
        Invoke-RosCommand -Name "r2fu standalone build" -WorkingDirectory $mappedR2fuRoot -Command $buildArgs
        Invoke-RosCommand `
            -Name "Windows OpenSSL build cache check" `
            -WorkingDirectory $workspaceRoot `
            -Command (@("python") + $opensslArgs + @("--verify-selection", $opensslSelection))
    } elseif ($Redeploy) {
        $deployScript = Join-Path $mappedR2fuRoot "deploy_unity_plugins.ps1"
        $stagedPlugins = Join-Path $mappedR2fuRoot "install\asset\Ros2ForUnity\Plugins"
        if (-not $DryRun) {
            Require-Path -Path $deployScript -Label "R2FU deploy script"
            Require-Path -Path $stagedPlugins -Label "Staged Unity plugins"
            Require-Path -Path (Join-Path $mappedRos2csInstall "standalone") -Label "Existing standalone installation"
        }
        Invoke-RosCommand `
            -Name "r2fu standalone redeploy" `
            -WorkingDirectory $mappedR2fuRoot `
            -Command @("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $deployScript, $stagedPlugins, $mappedRos2csInstall)
    }

    if (-not $SkipAssetSanity) {
        Invoke-AssetSanity
    }

    Invoke-R2fuNativePluginCompileSurface
    Invoke-Ros2csOverlayClosure

    if (-not $SkipTests) {
        Invoke-RosCommand `
            -Name "ros2cs_tests" `
            -WorkingDirectory $mappedRos2csRoot `
            -Command @(
                "colcon",
                "--log-base", $mappedTestLogBase,
                "test",
                "--build-base", $mappedBuildBase,
                "--install-base", $mappedRos2csInstall,
                "--merge-install",
                "--packages-select", "ros2cs_tests"
            )

        Invoke-RosCommand `
            -Name "ros2cs test-result" `
            -WorkingDirectory $mappedRos2csRoot `
            -Command @(
                "colcon",
                "--log-base", $mappedTestLogBase,
                "test-result",
                "--test-result-base", $mappedBuildBase,
                "--verbose",
                "--all"
            )
    }

}
finally {
    $summary = [pscustomobject]@{
        runId = $runId
        dryRun = [bool]$DryRun
        redeploy = [bool]$Redeploy
        rosDistro = $RosDistro
        workspaceRoot = $workspaceRoot
        runRoot = $buildRoot
        r2fuRoot = $r2fuRoot
        ros2csRoot = $ros2csRoot
        buildRoot = $buildRoot
        ros2csBuildBase = $buildBase
        ros2csInstallBase = $ros2csInstall
        ros2csLogBase = $logBase
        testLogBase = $testLogBase
        reportRoot = $reportRoot
        parallelWorkers = $ParallelWorkers
        pathMapping = $script:PathMapping
        toolchain = $script:Toolchain
        rows = $script:Rows
    }
    try {
        $summary | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $summaryPath -Encoding UTF8
        Write-Host ""
        Write-Host "Validation summary written to: $summaryPath" -ForegroundColor Green
    }
    finally {
        Remove-OwnedSubstDrives
    }
}
