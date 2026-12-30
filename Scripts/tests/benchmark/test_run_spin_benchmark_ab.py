#!/usr/bin/env python3
"""Unit tests for the Plan28 interleaved benchmark runner."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[2] / "benchmark" / "run_spin_benchmark_ab.py"


def load_module():
    spec = importlib.util.spec_from_file_location("run_spin_benchmark_ab", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class RunSpinBenchmarkAbTests(unittest.TestCase):
    def test_configuration_matrix_is_fixed(self):
        module = load_module()
        self.assertEqual(len(module.CONFIGURATIONS), 16)
        self.assertIn((500, "few-active"), module.CONFIGURATIONS)

    def test_install_pair_rejects_same_and_nested_paths(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            install_a = root / "a"
            install_b = root / "b"
            install_a.mkdir()
            install_b.mkdir()
            for install in (install_a, install_b):
                benchmark = install / "lib" / "ros2cs_spin_benchmarks" / "dotnet"
                benchmark.mkdir(parents=True)
                (benchmark / "ros2cs_spin_benchmark.dll").write_text("", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "different"):
                module.validate_install_pair(install_a, install_a)
            with self.assertRaisesRegex(RuntimeError, "nested"):
                module.validate_install_pair(install_a, install_a / "nested")

    def test_bootstrap_ci_is_deterministic(self):
        module = load_module()
        values = [float(index) for index in range(10)]
        self.assertEqual(module.bootstrap_ci(values), module.bootstrap_ci(values))
        self.assertEqual(len(module.bootstrap_ci(values)), 2)

    def test_execution_order_alternates_and_rejects_zero(self):
        module = load_module()
        self.assertEqual(module.execution_order(1), ("A", "B"))
        self.assertEqual(module.execution_order(2), ("B", "A"))
        self.assertEqual(module.execution_order(3), ("A", "B"))
        with self.assertRaises(ValueError):
            module.execution_order(0)

    def test_pair_summary_uses_median_for_relative_gate(self):
        module = load_module()
        baseline = [1.0, 2.0, 3.0, 4.0, 5.0, 100.0, 101.0, 102.0, 103.0, 104.0]
        candidate = [2.0, 3.0, 4.0, 5.0, 6.0, 1.0, 102.0, 103.0, 104.0, 105.0]
        summary = module.summarize_pair(
            baseline,
            candidate,
            lower_is_better=True,
        )
        self.assertEqual(summary["statistics"], "median")
        self.assertEqual(summary["relativeChangePercent"], -89.52380952380953)
        self.assertEqual(
            summary["relativeChange95Ci"],
            module.bootstrap_relative_change_ci(baseline, candidate)[0],
        )
        self.assertEqual(summary["differenceCandidateMinusBaseline"]["bootstrapStatistic"], "median")

    def test_relative_change_bootstrap_reports_zero_baseline_samples(self):
        module = load_module()
        summary = module.summarize_pair(
            [0.0, 0.0, 1.0, 1.0],
            [0.0, 1.0, 1.0, 1.0],
            lower_is_better=True,
        )
        self.assertIsNone(summary["relativeChange95Ci"])
        self.assertGreater(summary["relativeChangeBootstrap"]["invalidBaselineMedianSamples"], 0)
        self.assertEqual(summary["relativeChangeBootstrap"]["status"], "INVALID_BASELINE_MEDIAN")

    def test_pair_summary_reports_iqr_outliers(self):
        module = load_module()
        self.assertEqual(
            module.sample_outliers([1.0] * 9 + [100.0]),
            [{"repetition": 10, "value": 100.0}],
        )
        summary = module.summarize_pair(
            [1.0, 1.0, 2.0, 2.0, 100.0],
            [1.0, 1.0, 2.0, 2.0, 2.0],
            lower_is_better=True,
        )
        self.assertEqual(summary["baseline"]["outliers"], [{"repetition": 5, "value": 100.0}])
        self.assertEqual(summary["candidate"]["outliers"], [])

    def test_repetitions_require_protocol_minimum(self):
        module = load_module()
        with self.assertRaises(SystemExit):
            module.parse_args([
                "--source-a", ".",
                "--source-b", ".",
                "--install-a", "a",
                "--install-b", "b",
                "--output-dir", "out",
                "--repetitions", "9",
            ])

    def test_launcher_command_reapplies_install_overlay(self):
        module = load_module()
        command = module.make_launcher_command(
            Path("D:/tools/Enter-Ros2JazzyEnv.py"),
            ["dotnet", "benchmark.dll", "--output", "D:/results/run one.json"],
            Path("D:/installs/variant-a"),
        )
        script = command[-1]
        self.assertIn("$env:AMENT_PREFIX_PATH", script)
        self.assertIn("$env:COLCON_PREFIX_PATH", script)
        self.assertIn("variant-a", script)
        self.assertIn("'D:/results/run one.json'", script)

    def test_dirty_source_requires_label(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source / ".git").write_text("gitdir: metadata", encoding="utf-8")
            original = module.run_git
            try:
                module.run_git = lambda _root, *args: (
                    " M source.cs" if args == ("status", "--porcelain")
                    else "true" if args == ("rev-parse", "--is-inside-work-tree")
                    else "abc"
                )
                with self.assertRaisesRegex(RuntimeError, "dirty source requires"):
                    module.source_metadata(source, None)
            finally:
                module.run_git = original

    def test_spin_duration_capacity_must_not_expand(self):
        module = load_module()
        result = {"metrics": {"spinDurationCapacityExpansions": 0}}
        module.validate_spin_duration_capacity(result, "A", 10, "low")
        with self.assertRaisesRegex(RuntimeError, "expanded"):
            module.validate_spin_duration_capacity(
                {"metrics": {"spinDurationCapacityExpansions": 1}},
                "B",
                500,
                "few-active",
            )
        with self.assertRaisesRegex(RuntimeError, "invalid"):
            module.validate_spin_duration_capacity({"metrics": {}}, "A", 1, "idle")

    def test_run_timeout_seconds_validation(self):
        module = load_module()
        args = module.parse_args([
            "--source-a", ".", "--source-b", ".",
            "--install-a", "a", "--install-b", "b",
            "--output-dir", "out", "--run-timeout-seconds", "45",
        ])
        self.assertEqual(args.run_timeout_seconds, 45)
        with self.assertRaises(SystemExit):
            module.parse_args([
                "--source-a", ".", "--source-b", ".",
                "--install-a", "a", "--install-b", "b",
                "--output-dir", "out", "--run-timeout-seconds", "0",
            ])

    def test_run_one_kills_hung_process_tree_and_reads_utf8_bom_json(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            install = root / "install"
            dll = install / "lib" / "ros2cs_spin_benchmarks" / "dotnet" / "ros2cs_spin_benchmark.dll"
            dll.parent.mkdir(parents=True)
            dll.write_text("", encoding="utf-8")
            variant = module.Variant("A", root, install, "abc123", False, "clean")
            output_path = root / "out" / "rep-01-A.json"

            hung_proc = mock.Mock()
            hung_proc.pid = 9876
            hung_proc.wait.side_effect = [module.subprocess.TimeoutExpired(["dotnet"], 7), -1]
            with (
                mock.patch.object(module.subprocess, "Popen", return_value=hung_proc),
                mock.patch.object(module, "kill_process_tree") as kill_tree,
            ):
                with self.assertRaisesRegex(RuntimeError, "timed out after 7s"):
                    module.run_one(variant, "jazzy", "wait-set", 1, "low", 1, 1, output_path, None, timeout_seconds=7)
            kill_tree.assert_called_once_with(9876)

            bom_payload = {
                "status": "PASS",
                "commit": "abc123",
                "sourceDirty": "false",
                "metrics": {
                    "spinDurationCapacityExpansions": 0,
                    "allocationBytesPerSpin": 0.0,
                    "throughputMessagesPerSecond": 100.0,
                    "spinDurationP95Ms": 0.5,
                    "latencyP95Ms": 1.0,
                },
            }
            output_path.write_text(module.json.dumps(bom_payload), encoding="utf-8-sig")
            ok_proc = mock.Mock()
            ok_proc.wait.return_value = 0
            with mock.patch.object(module.subprocess, "Popen", return_value=ok_proc):
                result = module.run_one(variant, "jazzy", "wait-set", 1, "low", 1, 1, output_path, None, timeout_seconds=7)
            self.assertEqual(result["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
