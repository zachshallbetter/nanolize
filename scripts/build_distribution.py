#!/usr/bin/env python3
# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Build each release artifact once, then accept those exact bytes in isolation."""

from __future__ import annotations

import argparse
import json
import stat
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# .agents holds the Codex marketplace file: without it the unpacked plugin cannot be added as a marketplace.
PLUGIN_DIRECTORIES = (".agents", ".antigravity-plugin", ".codex-plugin", ".claude-plugin", ".pi", "skills")
PLUGIN_FILES = (
    "mcp_config.json", "package.json",
    "scripts/plugin_mcp_launcher.py", "LICENSE", "README.md", "docs/manual.md", "docs/manual.zh-CN.md",
    "scripts/verify_codegraph_integration.py",
    "docs/reliable-workflows.md", "docs/capability-planner.png",
    "docs/structure-index.md", "docs/graph-rewrite.md", "docs/post-nanolize-reports.md",
    "docs/run-page.md", "docs/run-page-demo.html",  # the manuals link the run page and its demo
    "docs/node-projects.md", "docs/other-languages.md",  # the nanolize-run skill sends its reader to both
    "docs/agent-knowledge.md", "examples/knowledge-demo/README.md",
    "examples/knowledge-demo/enrichment.json",
    "examples/run_understanding_demo.py",
    "examples/run_understanding_delivery_demo.py", "examples/run_graph_rewrite_demo.py",
    "examples/understanding_delivery/build_wheel.py",  # the graph rewrite demo's wheel and its check
    "examples/understanding_delivery/smoke_installed.py",
    # The sample project of the two understanding demos, its recorded structure index, its reviewed
    # manifest and its delivery checks: every file, since a demo copies the whole project.
    "examples/structure_index/sample.py", "examples/structure_index/index.jsonl",
    "examples/structure_index/capabilities.json",
    "examples/structure_index/delivery/build_wheel.py",
    "examples/structure_index/delivery/snapshot.py",
    "examples/structure_index/delivery/smoke_installed.py",
    "examples/structure_index/project/README.md",
    "examples/structure_index/project/scripts/build.sh",
    "examples/structure_index/project/shapes/__init__.py",
    "examples/structure_index/project/shapes/base.py",
    "examples/structure_index/project/shapes/circle.py",
    "examples/structure_index/project/shapes/config/default.yaml",
    "examples/structure_index/project/shapes/draw.py",
    "examples/structure_index/project/shapes/native/area.cpp",
    "examples/structure_index/project/shapes/native/area.h",
    "examples/structure_index/project/shapes/plugins/__init__.py",
    "examples/structure_index/project/shapes/plugins/builtin.py",
    "examples/structure_index/project/shapes/registry.py",
    "examples/structure_index/project/shapes/render.py",
    "examples/structure_index/project/shapes/square.py",
    "examples/structure_index/project/shapes/units.py",
    "examples/structure_index/project/tests/test_shapes.py",
    "examples/structure_index/project/tools/report.py",
    "examples/execution_portal/README.md", "examples/execution_portal/worker.mjs",
    "examples/capability_project/capabilities.json",
    "examples/capability_project/core.py", "examples/capability_project/shared.py",
    "examples/capability_project/report.py",
    "examples/capability_project/tests/check_core.py",
    "examples/capability_project/tests/check_shared.py",
    "examples/capability_project/tests/check_report.py",
)


def build_plugin(root, output, version):
    """Package only public plugin inputs, including dot directories explicitly."""
    root, output = Path(root), Path(output)
    files = [p for name in PLUGIN_DIRECTORIES for p in (root / name).rglob("*") if p.is_file()]
    files.extend(root / name for name in PLUGIN_FILES if (root / name).is_file())
    required = {".antigravity-plugin/plugin.json", "mcp_config.json",
                "package.json", ".pi/extensions/nanolize.ts",
                ".codex-plugin/plugin.json", ".codex-plugin/mcp.json",
                ".claude-plugin/plugin.json", "skills/simplify-code/SKILL.md",
                "scripts/plugin_mcp_launcher.py", "LICENSE"}
    if not required <= {p.relative_to(root).as_posix() for p in files}:
        raise ValueError("Plugin inputs are incomplete")
    for name in (".antigravity-plugin/plugin.json", ".codex-plugin/plugin.json", ".claude-plugin/plugin.json",
                 "package.json"):
        if json.loads((root / name).read_text())["version"] != version:
            raise ValueError("Plugin version does not match the wheel version")
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for source in sorted(set(files)):
            relative = source.relative_to(root)
            if any((root / Path(*relative.parts[:end])).is_symlink()
                   for end in range(1, len(relative.parts) + 1)):
                raise ValueError("Plugin inputs cannot follow symbolic links")
            info = zipfile.ZipInfo(relative.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            mode = 0o755 if source.name == "plugin_mcp_launcher.py" else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, source.read_bytes())
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args(argv)
    output = Path(args.output_dir).expanduser().resolve()
    if output.exists() and any(output.iterdir()):
        parser.error("output directory must be new or empty; previous artifacts are not overwritten")
    output.mkdir(parents=True, exist_ok=True)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir",
                    str(output), str(ROOT)], check=True)
    wheels = list(output.glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError("Expected exactly one built wheel")
    plugin = build_plugin(ROOT, output / ("nanolize-plugin-" + version + ".zip"), version)
    subprocess.run([sys.executable, str(ROOT / "scripts/verify_distribution.py"),
                    "--wheel", str(wheels[0]), "--plugin", str(plugin),
                    "--receipt", str(output / "receipt.json")], check=True)
    print(json.dumps({"status": "accepted", "artifacts": str(output),
                      "receipt": str(output / "receipt.json")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
