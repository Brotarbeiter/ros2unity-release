#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Generated Unity probe sources, native load checks, and IL2CPP manifest helpers."""

from __future__ import annotations

import json
from pathlib import Path

MARKER_EDITOR_LOAD = "R2FU_UNITY_EDITOR_LOAD_PASS"
MARKER_PLAYER_BUILD = "R2FU_UNITY_PLAYER_BUILD_PASS"
MARKER_PLAYER_RUN = "R2FU_UNITY_PLAYER_RUN_PASS"
MARKER_SAME_PROCESS_LIFECYCLE = "R2FU_SAME_PROCESS_INIT_SHUTDOWN_INIT_PASS"
MARKER_INTERNAL_PUBSUB = "R2FU_INTERNAL_PUBSUB_PASS"
MARKER_EXTERNAL_ECHO = "R2FU_EXTERNAL_ROS2_ECHO_PASS"
PLAYER_LOG_FORBIDDEN_PATTERNS = (
    "DllNotFoundException",
    "UnsatisfiedLinkError",
)
EXIT_SUCCESS = 0


def find_native_load_errors(log_path: Path) -> list[str]:
    if not log_path.exists():
        return []
    text = log_path.read_text(encoding="utf-8", errors="replace")
    return [pattern for pattern in PLAYER_LOG_FORBIDDEN_PATTERNS if pattern in text]


def assert_no_native_load_errors(log_path: Path) -> None:
    if not log_path.exists():
        raise RuntimeError(f"Player log not found for native load check: {log_path}")
    found = find_native_load_errors(log_path)
    if found:
        raise RuntimeError(
            f"Native library load error marker(s) found in {log_path}: {', '.join(found)}"
        )
EXIT_FAILURE = 1
EXIT_UNVERIFIED = 2


def write_project_version(project_root: Path) -> None:
    settings_root = project_root / "ProjectSettings"
    settings_root.mkdir(parents=True, exist_ok=True)
    project_version = settings_root / "ProjectVersion.txt"
    if not project_version.exists():
        project_version.write_text("m_EditorVersion: 6000.0.0f1\n", encoding="utf-8")


def write_smoke_sources(project_root: Path, topic: str, message: str) -> None:
    smoke_root = project_root / "Assets" / "R2FUPlayerSmoke"
    editor_root = project_root / "Assets" / "Editor"
    smoke_root.mkdir(parents=True, exist_ok=True)
    editor_root.mkdir(parents=True, exist_ok=True)

    (smoke_root / "R2FUPlayerSmokeBehaviour.cs").write_text(
        f"""using System;
using System.IO;
using UnityEngine;
using ROS2;

public sealed class R2FUPlayerSmokeBehaviour : MonoBehaviour
{{
    private ROS2UnityComponent ros2Unity;
    private ROS2Node node;
    private IPublisher<std_msgs.msg.String> publisher;
    private ISubscription<std_msgs.msg.String> subscription;
    private std_msgs.msg.String message;
    private bool initialized;
    private bool lifecyclePass;
    private bool internalPass;
    private float nextPublishTime;
    private float quitAt;
    private string doneFile;
    private const string TopicName = "{topic}";
    private const string Payload = "{message}";

    private void Start()
    {{
        Debug.Log("{MARKER_PLAYER_RUN}");
        doneFile = GetArg("-r2fuSmokeDoneFile");
        quitAt = Time.realtimeSinceStartup + 90.0f;
        lifecyclePass = RunSameProcessLifecycleProbe();
        if (!lifecyclePass)
        {{
            Debug.LogError("Same-process ROS2 lifecycle probe failed.");
            Application.Quit({EXIT_FAILURE});
            return;
        }}
        Debug.Log("{MARKER_SAME_PROCESS_LIFECYCLE}");
        ros2Unity = gameObject.AddComponent<ROS2UnityComponent>();
    }}

    private void Update()
    {{
        try
        {{
            if (!initialized && ros2Unity != null && ros2Unity.Ok())
            {{
                node = ros2Unity.CreateNode("r2fu_player_smoke_node");
                publisher = node.CreatePublisher<std_msgs.msg.String>(TopicName);
                subscription = node.CreateSubscription<std_msgs.msg.String>(
                    TopicName,
                    msg =>
                    {{
                        if (msg.Data == Payload && !internalPass)
                        {{
                            internalPass = true;
                            Debug.Log("{MARKER_INTERNAL_PUBSUB}");
                        }}
                    }});
                message = new std_msgs.msg.String();
                message.Data = Payload;
                initialized = true;
                Debug.Log("R2FU_EXTERNAL_TOPIC_READY " + TopicName);
            }}

            if (initialized && Time.realtimeSinceStartup >= nextPublishTime)
            {{
                message.Data = Payload;
                publisher.Publish(message);
                nextPublishTime = Time.realtimeSinceStartup + 0.2f;
            }}

            if (Time.realtimeSinceStartup >= quitAt)
            {{
                Application.Quit(lifecyclePass && internalPass ? 0 : 2);
            }}

            if (internalPass && !string.IsNullOrEmpty(doneFile) && File.Exists(doneFile))
            {{
                Application.Quit(0);
            }}
        }}
        catch (Exception e)
        {{
            Debug.LogException(e);
            Application.Quit(3);
        }}
    }}

    private static bool RunSameProcessLifecycleProbe()
    {{
        var first = new ROS2UnityCore();
        if (!first.Ok())
        {{
            first.DestroyNow();
            return false;
        }}
        first.DestroyNow();
        var deadline = Time.realtimeSinceStartup + 5.0f;
        while (Time.realtimeSinceStartup < deadline)
        {{
            var shutdownResult = ROS2UnityCore.LastContextShutdownResult;
            if (shutdownResult == NativeReleaseResult.TerminalFailure)
            {{
                return false;
            }}
            if (shutdownResult == NativeReleaseResult.Succeeded)
            {{
                break;
            }}
            if (shutdownResult != NativeReleaseResult.RetryableFailure)
            {{
                return false;
            }}
            ROS2UnityCore.RetryPendingContextShutdown();
            System.Threading.Thread.Sleep(10);
        }}
        if (ROS2UnityCore.LastContextShutdownResult != NativeReleaseResult.Succeeded)
        {{
            return false;
        }}
        var second = new ROS2UnityCore();
        try
        {{
            return second.Ok();
        }}
        finally
        {{
            second.DestroyNow();
        }}
    }}

    private static string GetArg(string name)
    {{
        var args = Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length - 1; i++)
        {{
            if (args[i] == name)
            {{
                return args[i + 1];
            }}
        }}
        return null;
    }}
}}
""",
        encoding="utf-8",
    )

    (editor_root / "R2FUPlayerSmokeBuilder.cs").write_text(
        f"""using System.IO;
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEngine;
using UnityEngine.SceneManagement;
using UnityEditor.SceneManagement;
using ROS2;

public static class R2FUPlayerSmokeBuilder
{{
    public static void Build()
    {{
        Debug.Log("{MARKER_EDITOR_LOAD}");
        var scenePath = "Assets/R2FUPlayerSmoke/R2FUPlayerSmoke.unity";
        var buildPath = GetArg("-r2fuSmokeBuildPath");
        if (string.IsNullOrEmpty(buildPath))
        {{
            Debug.LogError("Missing -r2fuSmokeBuildPath argument.");
            EditorApplication.Exit(10);
            return;
        }}

        Directory.CreateDirectory(Path.GetDirectoryName(buildPath));
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        var smoke = new GameObject("R2FU Player Smoke");
        smoke.AddComponent<R2FUPlayerSmokeBehaviour>();
        EditorSceneManager.SaveScene(scene, scenePath);

        var targetName = GetArg("-r2fuTarget");
        var target = targetName == "linux" ? BuildTarget.StandaloneLinux64 : BuildTarget.StandaloneWindows64;
        var targetGroup = targetName == "linux" ? BuildTargetGroup.Standalone : BuildTargetGroup.Standalone;
        var options = new BuildPlayerOptions
        {{
            scenes = new[] {{ scenePath }},
            locationPathName = buildPath,
            target = target,
            options = BuildOptions.None
        }};

        var scriptingBackend = GetArg("-r2fuScriptingBackend");
        if (scriptingBackend == "il2cpp")
        {{
            PlayerSettings.SetScriptingBackend(targetGroup, ScriptingImplementation.IL2CPP);
            Debug.Log("R2FU_SCRIPTING_BACKEND_IL2CPP");
        }}

        var report = BuildPipeline.BuildPlayer(options);
        if (report.summary.result != BuildResult.Succeeded)
        {{
            Debug.LogError("Unity Player build failed: " + report.summary.result);
            EditorApplication.Exit(11);
            return;
        }}

        Debug.Log("{MARKER_PLAYER_BUILD}");
        EditorApplication.Exit(0);
    }}

    private static string GetArg(string name)
    {{
        var args = System.Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length - 1; i++)
        {{
            if (args[i] == name)
            {{
                return args[i + 1];
            }}
        }}
        return null;
    }}
}}
""",
        encoding="utf-8",
    )


# Linux IL2CPP from a Windows Editor needs a cross toolchain and a Linux sysroot from UPM.
# These versions match Unity 6000.3; other Editor versions need their matching package versions.
LINUX_IL2CPP_PACKAGES = {
    "com.unity.toolchain.win-x86_64-linux": "1.1.1",
    "com.unity.sdk.linux-x86_64": "1.1.1",
}
# Built-in modules Unity writes into a new project manifest; an explicit manifest must list them too.
DEFAULT_UNITY_MODULES = (
    "accessibility", "adaptiveperformance", "ai", "androidjni", "animation", "assetbundle", "audio", "cloth",
    "director", "imageconversion", "imgui", "jsonserialize", "particlesystem", "physics", "physics2d",
    "screencapture", "terrain", "terrainphysics", "tilemap", "ui", "uielements", "umbra", "unityanalytics",
    "unitywebrequest", "unitywebrequestassetbundle", "unitywebrequestaudio", "unitywebrequesttexture",
    "unitywebrequestwww", "vectorgraphics", "vehicles", "video", "vr", "wind", "xr",
)


def write_linux_il2cpp_manifest(project_root: Path) -> None:
    dependencies = dict(LINUX_IL2CPP_PACKAGES)
    dependencies.update({f"com.unity.modules.{name}": "1.0.0" for name in DEFAULT_UNITY_MODULES})
    (project_root / "Packages" / "manifest.json").write_text(
        json.dumps({"dependencies": dependencies}, indent=2) + "\n", encoding="utf-8"
    )


