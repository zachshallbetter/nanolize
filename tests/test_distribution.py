# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Distribution boundaries; full installed protocol acceptance runs in CI."""

import importlib.util
import json
import os
import re
import stat
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch


def script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = script("build_distribution")
verifier = script("verify_distribution")
probe = script("distribution_probe")


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nanolize-distribution-tests-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "source"
        self.root.mkdir()
        files = {".antigravity-plugin/plugin.json": '{"version":"1.0.0"}',
                 "mcp_config.json": '{"mcpServers":{}}',
                 "package.json": '{"version":"1.0.0"}',
                 ".pi/extensions/nanolize.ts": "// the Pi extension\n",
                 ".codex-plugin/plugin.json": '{"version":"1.0.0"}',
                 ".codex-plugin/mcp.json": '{"mcpServers":{}}',
                 ".claude-plugin/plugin.json": '{"version":"1.0.0"}',
                 "skills/simplify-code/SKILL.md": "# Public skill\n",
                 "scripts/plugin_mcp_launcher.py": "# matching launcher\n",
                 "LICENSE": "MIT\n", "README.md": "# Public installation\n",
                 "docs/reliable-workflows.md": "# Public workflow reference\n",
                 "docs/private-log.json": "Do not package arbitrary documentation state\n",
                 "examples/capability_project/capabilities.json": "{}\n",
                 ".nanolize/private.json": "Do not package local state\n",
                 "src/private.py": "Do not package development tree\n"}
        for name, data in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)

    def plugin(self):
        return builder.build_plugin(self.root, self.base / "plugin.zip", "1.0.0")

    def test_plugin_packages_hidden_metadata_skills_and_launcher_without_local_state(self):
        archive = self.plugin()
        names = verifier.extract_plugin(archive, self.base / "unpacked")
        self.assertIn(".antigravity-plugin/plugin.json", names)
        self.assertIn("mcp_config.json", names)
        self.assertIn("package.json", names)
        self.assertIn(".pi/extensions/nanolize.ts", names)
        self.assertIn(".codex-plugin/plugin.json", names)
        self.assertIn(".claude-plugin/plugin.json", names)
        self.assertIn("skills/simplify-code/SKILL.md", names)
        self.assertIn("scripts/plugin_mcp_launcher.py", names)
        self.assertIn("docs/reliable-workflows.md", names)
        self.assertIn("examples/capability_project/capabilities.json", names)
        self.assertNotIn("docs/private-log.json", names)
        self.assertNotIn(".nanolize/private.json", names)
        self.assertNotIn("src/private.py", names)
        self.assertEqual((self.base / "unpacked/LICENSE").read_text(), "MIT\n")

    def test_missing_metadata_mismatched_version_and_linked_inputs_fail(self):
        (self.root / ".codex-plugin/plugin.json").write_text('{"version":"0.0.0"}')
        with self.assertRaisesRegex(ValueError, "version"):
            self.plugin()
        (self.root / ".codex-plugin/plugin.json").write_text('{"version":"1.0.0"}')
        (self.root / ".antigravity-plugin/plugin.json").write_text('{"version":"0.0.0"}')
        with self.assertRaisesRegex(ValueError, "version"):
            self.plugin()
        (self.root / ".antigravity-plugin/plugin.json").write_text('{"version":"1.0.0"}')
        (self.root / "package.json").write_text('{"version":"0.0.0"}')  # the Pi package's own version
        with self.assertRaisesRegex(ValueError, "version"):
            self.plugin()
        (self.root / "package.json").write_text('{"version":"1.0.0"}')
        (self.root / ".pi/extensions/nanolize.ts").unlink()  # a Pi package without its extension
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.plugin()
        (self.root / ".pi/extensions/nanolize.ts").write_text("// the Pi extension\n")
        (self.root / "package.json").unlink()  # the extension without the file that declares the Pi package
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.plugin()
        (self.root / "package.json").write_text('{"version":"1.0.0"}')
        (self.root / "LICENSE").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.plugin()
        outside = self.base / "outside"
        outside.write_text("private source")
        (self.root / "LICENSE").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "symbolic"):
            self.plugin()

    def test_archive_traversal_symlinks_and_duplicate_members_are_rejected_before_extract(self):
        valid = self.plugin().read_bytes()
        for index, name in enumerate(("../escape", "/absolute", "C:/drive", "nested\\file",
                                      "./LICENSE", "nested//file", "link", "LICENSE")):
            with self.subTest(name=name):
                path = self.base / (str(index) + ".zip")
                path.write_bytes(valid)
                with zipfile.ZipFile(path, "a") as archive:
                    info = zipfile.ZipInfo(name)
                    if name == "link":
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        archive.writestr(info, "unsafe")
                destination = self.base / ("extracted-" + str(index))
                with self.assertRaisesRegex(ValueError, "unsafe|duplicate"):
                    verifier.extract_plugin(path, destination)
                self.assertFalse(destination.exists())

    def test_an_archive_without_an_agents_own_files_is_refused_before_extract(self):
        valid = self.plugin()
        for index, name in enumerate(("package.json", ".pi/extensions/nanolize.ts", "mcp_config.json",
                                      ".antigravity-plugin/plugin.json", ".codex-plugin/plugin.json",
                                      ".claude-plugin/plugin.json")):
            with self.subTest(name=name):
                path = self.base / ("without-" + str(index) + ".zip")
                with zipfile.ZipFile(valid) as source, zipfile.ZipFile(path, "x") as archive:
                    for info in source.infolist():
                        if info.filename != name:
                            archive.writestr(info, source.read(info))
                destination = self.base / ("extracted-without-" + str(index))
                with self.assertRaisesRegex(ValueError, "missing required"):
                    verifier.extract_plugin(path, destination)
                self.assertFalse(destination.exists())

    def test_failed_acceptance_records_original_artifact_hashes_without_building(self):
        wheel, plugin, receipt = self.base / "existing.whl", self.base / "bad.zip", self.base / "receipt.json"
        wheel.write_bytes(b"an existing artifact")
        with zipfile.ZipFile(plugin, "w") as archive:
            archive.writestr("README.md", "Incomplete plugin")
        before = (wheel.read_bytes(), plugin.read_bytes())
        with patch.object(verifier.subprocess, "run", side_effect=AssertionError("must not build")):
            with self.assertRaisesRegex(ValueError, "missing required"):
                verifier.verify(wheel, plugin, receipt)
        recorded = json.loads(receipt.read_text())
        self.assertEqual(recorded["status"], "failed")
        self.assertEqual(recorded["artifacts"]["wheel"]["sha256"], verifier.digest(wheel))
        self.assertEqual(recorded["artifacts"]["plugin"]["sha256"], verifier.digest(plugin))
        self.assertEqual(before, (wheel.read_bytes(), plugin.read_bytes()))
        self.assertNotIn(str(self.base), receipt.read_text())

    def test_environment_drops_checkout_import_injection_and_expected_catalog_is_independent(self):
        with patch.dict(os.environ, {"PYTHONPATH": "/checkout/src", "PYTHONHOME": "/other",
                                     "PYTHONUSERBASE": "/another"}):
            environment = verifier.clean_environment(self.base / "venv/bin/python")
        for field in ("PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE"):
            self.assertNotIn(field, environment)
        self.assertEqual(environment["PYTHONNOUSERSITE"], "1")
        # 47 until the structure index: its installer, its build and the bind took the place of two tools; one
        # more for the finder of a project's performance claims, and one for the tool that opens an input branch
        # for what nanolize commits before a job (open_input_branch).
        self.assertEqual(len(probe.EXPECTED_TOOLS), 51)
        self.assertIn("open_input_branch", probe.EXPECTED_TOOLS)
        self.assertLessEqual({"prepare_codegraph", "build_code_index", "bind_understanding"}, probe.EXPECTED_TOOLS)
        self.assertFalse({"prepare_graphify", "import_understanding"} & probe.EXPECTED_TOOLS)
        self.assertIn("verify_verification_bundle", probe.EXPECTED_TOOLS)
        self.assertIn("workflow.json", probe.EXPECTED_ASSETS)
        from nanolize.mcp_server import server
        self.assertEqual({tool.name for tool in server._tool_manager.list_tools()}, probe.EXPECTED_TOOLS)
        assets = Path(__file__).resolve().parents[1] / "src" / "nanolize" / "assets"
        packaged = {path.name for path in assets.iterdir() if path.is_file()}
        self.assertEqual(packaged, probe.EXPECTED_ASSETS, "every shipped page asset is checked in the built wheel")

    def test_every_named_plugin_file_is_a_file_of_the_repository(self):
        # build_plugin leaves out a named file that is not there, so a renamed guide or script would go
        # missing from the plugin without a word: every name is a file of the repository.
        root = Path(__file__).resolve().parents[1]
        missing = [name for name in builder.PLUGIN_FILES if not (root / name).is_file()]
        self.assertEqual(missing, [])
        # What the installed plugin is probed for is in it.
        references = re.findall(r'"((?:docs|scripts|examples|skills)/[^"]+)"',
                                (root / "scripts" / "distribution_probe.py").read_text())
        self.assertIn("docs/structure-index.md", references)
        for name in references:
            self.assertTrue(name in builder.PLUGIN_FILES or name.startswith("skills/"), name)
            self.assertTrue((root / name).is_file(), name)

    def test_every_file_a_skill_links_to_is_in_the_plugin(self):
        # Before: the nanolize-run skill linked docs/node-projects.md and docs/other-languages.md, which the
        # plugin left out, so an agent that followed the link in an installed plugin found no file.
        root = Path(__file__).resolve().parents[1]
        packaged = set(builder.PLUGIN_FILES)
        missing = []
        for skill in sorted((root / "skills").rglob("*.md")):
            for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", skill.read_text()):
                if "://" in target or target.startswith("mailto:"):
                    continue
                name = os.path.normpath(os.path.join(skill.parent.relative_to(root), target)).replace(os.sep, "/")
                if not (name in packaged or name.split("/")[0] in builder.PLUGIN_DIRECTORIES):
                    missing.append(skill.relative_to(root).as_posix() + " -> " + name)
        self.assertEqual(missing, [])
        self.assertIn(".agents", builder.PLUGIN_DIRECTORIES)  # the Codex marketplace file

    def test_the_plugin_names_the_structure_index_and_holds_the_sample_project_whole(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(len(set(builder.PLUGIN_FILES)), len(builder.PLUGIN_FILES))
        for name in ("scripts/verify_codegraph_integration.py", "docs/structure-index.md"):
            self.assertIn(name, builder.PLUGIN_FILES)
        for name in builder.PLUGIN_FILES:
            self.assertNotIn("graphify", name)
            self.assertNotIn("understanding_graphs", name)
        # The two understanding demos copy the sample project and load its recorded index, its manifest
        # and its delivery checks: the plugin holds every one of those files, and nothing a run left there.
        sample = root / "examples" / "structure_index"
        files = {path.relative_to(root).as_posix() for path in sample.rglob("*")
                 if path.is_file() and "__pycache__" not in path.parts}
        self.assertEqual({name for name in builder.PLUGIN_FILES if name.startswith("examples/structure_index/")}, files)
        for demo in ("examples/run_understanding_demo.py", "examples/run_understanding_delivery_demo.py"):
            self.assertIn(demo, builder.PLUGIN_FILES)
        # A source distribution takes the examples by suffix: the sample project's other languages too.
        [examples] = [line.split()[2:] for line in (root / "MANIFEST.in").read_text().splitlines()
                      if line.startswith("recursive-include examples ")]
        self.assertEqual([name for name in sorted(files) if "*" + Path(name).suffix not in examples], [])

    def test_the_built_wheel_is_checked_for_the_tokenizer_vocabulary_by_an_independent_digest(self):
        import hashlib
        import subprocess
        import sys
        from nanolize.code_size import TOKENIZER
        tokenizer = Path(__file__).resolve().parents[1] / "src" / "nanolize" / "tokenizer"
        shipped = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in tokenizer.iterdir() if path.suffix == ".tiktoken"}
        self.assertEqual(shipped, probe.EXPECTED_VOCABULARY, "every shipped rank file is checked in the built wheel")
        self.assertEqual(list(probe.EXPECTED_VOCABULARY.values()), [TOKENIZER["ranks_sha256"]])
        # The probe's own offline count, here over this interpreter's nanolize: two words, no connection, no cache.
        cache = self.base / "cache"
        cache.mkdir()
        counted = subprocess.run([sys.executable, "-P", "-c", probe.OFFLINE_COUNT], capture_output=True, text=True,
                                 timeout=120, env={**os.environ, "TIKTOKEN_CACHE_DIR": str(cache)})
        self.assertEqual((counted.returncode, counted.stdout.strip(), list(cache.iterdir())), (0, "[15339, 1917]", []),
                         counted.stderr)


if __name__ == "__main__":
    unittest.main()
