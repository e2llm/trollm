"""Exercise diagnostics through the command using temporary copies of public fixtures."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
FLOW = "flows/examples/minimal-summary.flow.yaml"
REGISTRY = "flows/tasks/minimal-summary.tasks.yaml"


class ValidateExamplesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("scripts", "flows", "schemas"):
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        schema = "apps/flow-review/flow-review.schema.json"
        (self.root / schema).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / schema, self.root / schema)

    def change(self, name, update):
        path = self.root / name
        value = yaml.safe_load(path.read_text())
        update(value)
        path.write_text(yaml.safe_dump(value))

    def run_validator(self, optimized=False):
        args = [sys.executable]
        if optimized:
            args.append("-O")
        args.append("scripts/validate-examples.py")
        return subprocess.run(args, cwd=self.root, capture_output=True, text=True, check=False)

    def assert_error(self, result, filename, path, cause):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{filename}: {path}:", result.stderr)
        self.assertIn(cause, result.stderr)

    def test_nested_schema_error_names_field(self):
        self.change(FLOW, lambda flow: flow["limits"].update(maxSteps="invalid"))
        self.assert_error(self.run_validator(), FLOW, "/limits/maxSteps", "not of type")

    def test_unknown_transition_names_node_and_field(self):
        self.change(FLOW, lambda flow: flow["nodes"]["summarize"].update(onVerified="absent"))
        self.assert_error(self.run_validator(), FLOW, "/nodes/summarize/onVerified", "unknown transition absent")

    def test_missing_task_names_node_reference(self):
        self.change(FLOW, lambda flow: flow["nodes"]["summarize"].update(taskRef="absent"))
        self.assert_error(self.run_validator(), FLOW, "/nodes/summarize/taskRef", "missing task absent")

    def test_missing_prompt_names_registry_task(self):
        self.change(REGISTRY, lambda registry: registry["tasks"]["summarize-text"].update(prompt="absent.md"))
        self.assert_error(self.run_validator(), REGISTRY, "/tasks/summarize-text/prompt", "missing or escaping prompt")

    def test_invalid_registry_version_fails_even_with_optimization(self):
        self.change(REGISTRY, lambda registry: registry.update(schemaVersion="invalid"))
        for optimized in (False, True):
            with self.subTest(optimized=optimized):
                self.assert_error(self.run_validator(optimized), REGISTRY, "/schemaVersion", "ledger.task-registry.v1")

    def test_fixed_argument_schema_error_names_tool_and_fixed_field(self):
        registry = "flows/tasks/direct-calculation.tasks.yaml"
        self.change(registry, lambda value: value["tasks"]["add-inputs"]["toolArguments"][
            "local.calculate"]["fixed"].update(operation="modulo"))
        self.assert_error(
            self.run_validator(), registry,
            "/tasks/add-inputs/toolArguments/local.calculate/fixed/operation",
            "not one of",
        )

    def test_execution_schema_error_keeps_task_relative_path(self):
        registry = "flows/tasks/direct-calculation.tasks.yaml"
        self.change(registry, lambda value: value["tasks"]["add-inputs"].update(
            execution="invalid"))
        self.assert_error(self.run_validator(), registry,
                          "/tasks/add-inputs/execution", "not one of")

    def test_malformed_optional_mappings_name_the_registry_path(self):
        path = self.root / REGISTRY
        original = path.read_text()
        for update, field in (
            ({"outputContract": None}, "outputContract"),
            ({"outputContract": {"outputs": []}}, "outputContract/outputs"),
            ({"outputContract": {"outputs": {"report": None}}}, "outputContract/outputs/report"),
            ({"toolArguments": None}, "toolArguments"),
            ({"toolArguments": {"local.calculate": None}}, "toolArguments/local.calculate"),
        ):
            with self.subTest(field=field):
                path.write_text(original)
                self.change(REGISTRY, lambda value: value["tasks"]["summarize-text"].update(update))
                self.assert_error(self.run_validator(), REGISTRY,
                                  f"/tasks/summarize-text/{field}", "mapping")

    def test_absent_optional_mappings_remain_optional(self):
        def omit_optional(registry):
            task = registry["tasks"]["summarize-text"]
            task.pop("outputContract")
            task.pop("toolArguments", None)
        self.change(REGISTRY, omit_optional)
        result = self.run_validator()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_current_references_are_valid_and_procurement_is_schema_only(self):
        result = self.run_validator()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("minimal-summary references and prompts OK", result.stdout)
        self.assertIn("procurement: schema-only design skeleton (not an executable bundle)", result.stdout)


if __name__ == "__main__":
    unittest.main()
