"""Unit tests for Set-UnityFirewallRules.ps1 helpers using mocked NetSecurity cmdlets."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest


SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "firewall" / "Set-UnityFirewallRules.ps1"


def powershell_engines() -> list[str]:
    return [engine for engine in ("powershell", "pwsh") if shutil.which(engine)]


def extract_functions(text: str, names: tuple[str, ...]) -> str:
    blocks = []
    for name in names:
        match = re.search(rf"^function {re.escape(name)} \{{.*?^\}}$", text, re.MULTILINE | re.DOTALL)
        if not match:
            raise AssertionError(f"Function {name} not found in {SCRIPT_PATH}")
        blocks.append(match.group(0))
    return "\n\n".join(blocks)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell firewall script")
class SetUnityFirewallRulesTest(unittest.TestCase):
    def run_ps(self, engine: str, body: str) -> subprocess.CompletedProcess[str]:
        text = SCRIPT_PATH.read_text(encoding="utf-8-sig")
        helpers = extract_functions(
            text,
            (
                "ConvertTo-NormalizedProgramPath",
                "Test-IsRequestedUnityProgram",
                "Test-LooksLikeUnityEditorProgram",
                "Get-UnityEditorBlockRuleCandidates",
                "Install-R2FURules",
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            script = pathlib.Path(directory) / "test.ps1"
            script.write_text(
                "[CmdletBinding(SupportsShouldProcess = $true)]\nparam()\n$ErrorActionPreference = 'Stop'\n"
                + helpers + "\n" + body + "\n",
                encoding="utf-8",
            )
            return subprocess.run(
                [engine, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                capture_output=True,
                text=True,
            )

    def test_block_rule_matching_is_exact_by_default_and_opt_in_broad(self):
        body = r"""
$target = 'C:\Program Files\Unity\Hub\Editor\6000.3.14f1\Editor\Unity.exe'
$other = 'D:\CustomApp\Editor\Unity.exe'
$script:Rules = @(
    [pscustomobject]@{ Name = 'r1'; DisplayName = 'Unity Editor Block'; Action = 'Block'; Enabled = 'True'; Program = $target },
    [pscustomobject]@{ Name = 'r2'; DisplayName = 'Other Unity Editor Block'; Action = 'Block'; Enabled = 'True'; Program = $other }
)
function NetSecurity\Get-NetFirewallRule { param([string]$DisplayName, [string]$ErrorAction) return $script:Rules }
function NetSecurity\Get-NetFirewallApplicationFilter {
    param([Parameter(ValueFromPipeline)]$Rule)
    process { return [pscustomobject]@{ Program = $Rule.Program } }
}
$exact = @(Get-UnityEditorBlockRuleCandidates -ResolvedUnityPath $target)
$broad = @(Get-UnityEditorBlockRuleCandidates -ResolvedUnityPath $target -IncludeOtherUnityEditors)
if ($exact.Count -ne 1 -or $exact[0].Name -ne 'r1') { throw "Expected only exact rule r1, got: $($exact.Name -join ',')" }
if ($broad.Count -ne 2) { throw "Expected both rules with opt-in flag, got: $($broad.Count)" }
"""
        for engine in powershell_engines():
            with self.subTest(engine=engine):
                result = self.run_ps(engine, body)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_install_updates_existing_allow_rule_in_place_before_removing_duplicates(self):
        body = r"""
$script:Events = New-Object System.Collections.Generic.List[string]
$script:Existing = @(
    [pscustomobject]@{ Name = 'in-1'; DisplayName = 'P Inbound Allow' },
    [pscustomobject]@{ Name = 'in-2'; DisplayName = 'P Inbound Allow' }
)
function NetSecurity\Get-NetFirewallRule {
    param([string]$DisplayName, [string]$ErrorAction)
    if ($DisplayName -eq 'P Inbound Allow') { return $script:Existing }
    return @()
}
function NetSecurity\Set-NetFirewallRule {
    param($InputObject, $Direction, $Action, $Enabled, $Profile)
    $script:Events.Add("set:$($InputObject.Name):$Direction")
}
function NetSecurity\Set-NetFirewallApplicationFilter {
    param($AssociatedNetFirewallRule, $Program)
    $script:Events.Add("filter:$($AssociatedNetFirewallRule.Name)")
}
function NetSecurity\Remove-NetFirewallRule {
    param($InputObject)
    $script:Events.Add("remove:$($InputObject.Name)")
}
function NetSecurity\New-NetFirewallRule {
    param($DisplayName, $Direction, $Action, $Program, $Enabled, $Profile)
    $script:Events.Add("new:$Direction")
}
Install-R2FURules -ResolvedUnityPath 'C:\Unity\Unity.exe' -Prefix 'P' -Profiles @('Any')
$actual = $script:Events -join ','
$expected = 'set:in-1:Inbound,filter:in-1,remove:in-2,new:Outbound'
if ($actual -ne $expected) { throw "Unexpected event order: $actual (expected $expected)" }
"""
        for engine in powershell_engines():
            with self.subTest(engine=engine):
                result = self.run_ps(engine, body)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
