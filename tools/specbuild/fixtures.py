"""Reading the conformance tests from their directories."""

from __future__ import annotations

import json
from pathlib import Path

from .config import rel_path
from .model import Test
from .registry import unsupported, validate
from .scan import MENTION, TEST_ID


def fixture_path(test_dir: Path, name: str) -> Path:
    """The file a fixture name refers to, which has to stay inside the test's directory."""
    if not isinstance(name, str) or not name or name.startswith(('/', '\\')) or '..' in Path(name).parts or ':' in name:
        raise ValueError(f"fixture name {name!r} has to be a relative path inside the test directory")
    path = test_dir / name
    if not path.resolve().is_relative_to(test_dir.resolve()):
        raise ValueError(f"fixture name {name!r} leaves the test directory")
    return path


def load_tests(source_dir: Path) -> tuple[list[Test], list[str]]:
    tests: list[Test] = []
    errors: list[str] = []
    conf_dir = source_dir / "conformance"
    if not conf_dir.is_dir():
        return tests, [f"{rel_path(source_dir, 'conformance')}: directory missing"]
    schema_file = conf_dir / "test.schema.json"
    if not schema_file.is_file():
        return tests, [f"{rel_path(source_dir, 'conformance/test.schema.json')}: file missing"]
    try:
        test_schema = json.loads(schema_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return tests, [f"{rel_path(source_dir, 'conformance/test.schema.json')}: {e}"]
    if unsupported(test_schema):
        return tests, [f"{rel_path(source_dir, 'conformance/test.schema.json')}: {problem}" for problem in unsupported(test_schema)]
    for spec_file in sorted(conf_dir.glob("*/*/test.json")):
        test_dir = spec_file.parent
        tid = f"/conf/{test_dir.parent.name}/{test_dir.name}"
        loc = rel_path(source_dir, f"conformance/{test_dir.parent.name}/{test_dir.name}/test.json")
        try:
            data = json.loads(spec_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            errors.append(f"{loc}: {e}")
            continue
        if not TEST_ID.match(tid):
            errors.append(f"{loc}: directory names do not form a test id of the form /conf/<topic>/<name>")
        schema_errors = validate(test_schema, data)
        if schema_errors:
            errors.extend(f"{loc}: {e}" for e in schema_errors)
            continue
        covers = data["for"]
        purpose = data["purpose"].strip()
        if MENTION.search(purpose):
            errors.append(f"{loc}: the purpose names an implementation; tests state what conforms")
        ruleset = data.get("ruleset", "ruleset.yaml")
        document = data.get("document")
        files = data.get("files", [])
        for name in [ruleset, document, *files]:
            if name is None:
                continue
            try:
                exists = fixture_path(test_dir, name).is_file()
            except ValueError as e:
                errors.append(f"{loc}: {e}")
                continue
            if not exists:
                errors.append(f"{loc}: fixture {name!r} does not exist")
        for path in test_dir.rglob("*"):
            if path.is_symlink():
                errors.append(f"{loc}: {path.relative_to(test_dir)} is a symbolic link; fixtures are plain files")
        expect = data["expect"]
        tests.append(Test(id=tid, covers=covers, purpose=purpose, ruleset=ruleset, document=document,
                          files=files, expect=expect, dir=test_dir, klass=data["class"]))
    return tests, errors
