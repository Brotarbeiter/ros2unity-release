# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0
# Path, command, result-row, owned subst-drive, and scoped cleanup helpers for run_r2fu_windows_validation.ps1.

function Get-FullPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    return [System.IO.Path]::GetFullPath($Path)
}

function Assert-PathUnder {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $fullPath = Get-FullPath $Path
    $fullRoot = (Get-FullPath $Root).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
    $rootPrefix = $fullRoot + [System.IO.Path]::DirectorySeparatorChar

    if ($fullPath -ne $fullRoot -and -not $fullPath.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "$Label must stay under '$fullRoot'. Got '$fullPath'."
    }
}

function Require-Path {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label
    )

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "$Label not found: $Path"
    }
}

function Resolve-RequiredCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Hint
    )

    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($null -eq $command) {
        throw "Required command '$Name' was not found. $Hint"
    }
    return $command.Source
}

function Remove-OwnedPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    Assert-PathUnder -Path $Path -Root $buildRoot -Label "Clean target"
    if ((Get-FullPath $Path) -eq (Get-FullPath $buildRoot)) {
        throw "Refusing to remove the build root itself: $Path"
    }

    if (Test-Path -LiteralPath $Path) {
        Write-Host "Removing $Path" -ForegroundColor Yellow
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
}

function Add-ResultRow {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Command,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][int]$ExitCode,
        [Parameter(Mandatory = $true)][string]$LogPath,
        [Parameter(Mandatory = $true)][TimeSpan]$Elapsed
    )

    $script:Rows.Add([pscustomobject]@{
        name = $Name
        command = $Command
        cwd = $WorkingDirectory
        exitCode = $ExitCode
        logPath = $LogPath
        elapsedSeconds = [Math]::Round($Elapsed.TotalSeconds, 3)
    }) | Out-Null
}


# Remove only a verified non-reparse directory below the explicitly owned physical root.
function Remove-ScopedOwnedPath {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Label
    )

    Assert-PathUnder -Path $Path -Root $Root -Label $Label
    if ((Get-FullPath $Path) -eq (Get-FullPath $Root)) {
        throw "Refusing to remove the $Label root itself: $Path"
    }

    if (Test-Path -LiteralPath $Path) {
        $item = Get-Item -LiteralPath $Path -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing recursive cleanup through a reparse point for ${Label}: $Path"
        }
        Write-Host "Removing $Path" -ForegroundColor Yellow
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
}

# Create one short logical path while preserving the caller's physical target path.
# Return one stable full path for ownership checks without dereferencing a subst drive.
function Get-ComparablePath {
    param([Parameter(Mandatory = $true)][string]$Path)

    $fullPath = Get-FullPath $Path
    if ($fullPath.Length -gt 3) {
        return $fullPath.TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
    }
    return $fullPath
}

# Resolve subst.exe only when this wrapper needs a logical Windows drive alias.
function Get-SubstExecutable {
    if ([string]::IsNullOrWhiteSpace($script:SubstExecutable)) {
        $script:SubstExecutable = Resolve-RequiredCommand -Name "subst.exe" -Hint "Windows subst.exe is required for transparent long-path builds."
    }
    return $script:SubstExecutable
}

# Return the target of one active subst mapping, or null when the drive is not subst-managed.
function Get-SubstDriveTarget {
    param([Parameter(Mandatory = $true)][string]$Drive)

    $normalizedDrive = $Drive.Trim().TrimEnd(':').ToUpperInvariant() + ":"
    $substExecutable = Get-SubstExecutable
    $lines = @(& $substExecutable 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "subst.exe could not list active mappings (exit code $LASTEXITCODE)."
    }

    $prefixPattern = [regex]::Escape($normalizedDrive + "\") + ":"
    foreach ($line in $lines) {
        $match = [regex]::Match([string]$line, "^\s*$prefixPattern\s*=>\s*(.+?)\s*$", [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
        if ($match.Success) {
            return (Get-ComparablePath $match.Groups[1].Value)
        }
    }
    return $null
}

# Map a presently unused drive letter to an existing physical path and register only mappings created here.
function New-OwnedSubstDrive {
    param(
        [Parameter(Mandatory = $true)][string]$Target,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $fullTarget = Get-ComparablePath $Target
    if (-not (Test-Path -LiteralPath $fullTarget)) {
        throw "$Label subst target does not exist: $fullTarget"
    }

    $substExecutable = Get-SubstExecutable
    $attempts = New-Object System.Collections.Generic.List[string]
    # GetDrives reads the drive table only; Test-Path on a disconnected network drive blocks for minutes.
    $usedDrives = @([System.IO.DriveInfo]::GetDrives() | ForEach-Object { $_.Name.Substring(0, 2).ToUpperInvariant() })
    foreach ($letter in $script:SubstDriveCandidates) {
        $drive = "$letter`:"
        if ($usedDrives -contains $drive -or $null -ne (Get-SubstDriveTarget -Drive $drive)) {
            continue
        }

        $output = @(& $substExecutable $drive $fullTarget 2>&1)
        if ($LASTEXITCODE -ne 0) {
            $attempts.Add("$drive exit=$LASTEXITCODE $($output -join ' ')") | Out-Null
            continue
        }

        $actualTarget = Get-SubstDriveTarget -Drive $drive
        if ($null -eq $actualTarget) {
            throw "$Label subst mapping was not visible after creation: $drive"
        }
        if ((Get-ComparablePath $actualTarget) -ne $fullTarget) {
            throw "$Label subst mapping target changed during creation: $drive => $actualTarget"
        }

        $script:SubstMappings.Add([pscustomobject]@{
            drive = $drive
            target = $fullTarget
            label = $Label
        }) | Out-Null
        return "$drive\"
    }

    throw "No unused subst drive is available for $Label. Attempts: $($attempts -join '; ')"
}

# Remove only subst mappings created by this invocation and still pointing at their registered physical targets.
function Remove-OwnedSubstDrives {
    foreach ($mapping in @($script:SubstMappings | Sort-Object drive -Descending)) {
        try {
            $actualTarget = Get-SubstDriveTarget -Drive $mapping.drive
            if ($null -eq $actualTarget) {
                continue
            }
            if ((Get-ComparablePath $actualTarget) -ne $mapping.target) {
                Write-Warning "Refusing to remove changed subst mapping '$($mapping.drive)' for '$($mapping.label)': '$actualTarget'."
                continue
            }

            $output = @(& (Get-SubstExecutable) $mapping.drive "/D" 2>&1)
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "Could not remove owned subst mapping '$($mapping.drive)': $($output -join ' ')"
            }
        } catch {
            Write-Warning "Could not inspect owned subst mapping '$($mapping.drive)': $($_.Exception.Message)"
        }
    }
    $script:SubstMappings.Clear()
}

# Translate an owned physical child path through a mapped root without resolving the logical drive spelling.
function Get-MappedChildPath {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$PhysicalRoot,
        [Parameter(Mandatory = $true)][string]$MappedRoot,
        [Parameter(Mandatory = $true)][string]$Label
    )

    Assert-PathUnder -Path $Path -Root $PhysicalRoot -Label $Label
    $fullPath = Get-ComparablePath $Path
    $fullRoot = Get-ComparablePath $PhysicalRoot
    if ($fullPath -eq $fullRoot) {
        return $MappedRoot
    }

    $relativePath = $fullPath.Substring($fullRoot.Length).TrimStart([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
    return (Join-Path -Path $MappedRoot -ChildPath $relativePath)
}

