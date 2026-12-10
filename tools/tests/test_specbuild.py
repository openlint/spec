"""Unit tests for the build tooling. Run with: python3 -m unittest discover -s tools/tests"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import conformance
import release
from specbuild.checks import (
    VERSIONED_SCHEMAS,
    check_discussion_links,
    check_issues_index,
    check_schema_id,
    check_underscore_emphasis,
    compare_drafts,
    with_id,
)
from specbuild.config import SpecError
from specbuild.fixtures import fixture_path
from specbuild.fixtures import load_tests as read_tests
from specbuild.model import Requirement, Test, Version
from specbuild.registry import check_registry, inlined, registry, unsupported, validate
from specbuild.render import quote_markup, source_text
from specbuild.scan import parse_attrs
from specbuild.schema_tables import schema_table, type_cell
from specbuild.versions import parse_version

SRC = Path("src")
TEST_SCHEMA = Path(__file__).resolve().parents[2] / "v1/conformance/test.schema.json"


def conformance_dir(root: Path) -> Path:
    conf = root / "conformance"
    conf.mkdir(parents=True, exist_ok=True)
    shutil.copy(TEST_SCHEMA, conf / "test.schema.json")
    return conf


def requirement(rid: str, body: str, status: str = "", kind: str = "req", klass: str = "linter-core", line: int = 1) -> Requirement:
    return Requirement(id=rid, kind=kind, klass=klass, target="linter", since="", removed="", status=status,
                       section_id="s", section_title="S", line=line, text=body, body=body)


def version(name: str, reqs: list[Requirement], tests: list[Test] | None = None) -> Version:
    return Version(name=name, source_dir=SRC / name, metadata={}, classes=[], requirements=reqs, tests=tests or [], expanded="")


class Attributes(unittest.TestCase):
    def test_every_quoting(self):
        attrs = parse_attrs(' id="/req/a/b" data-class=linter-core data-status=\'proposed\'')
        self.assertEqual(attrs, {"id": "/req/a/b", "data-class": "linter-core", "data-status": "proposed"})


class Fixtures(unittest.TestCase):
    def test_subpath_is_allowed_and_escapes_are_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.assertEqual(fixture_path(d, "legacy/doc.yaml"), d / "legacy/doc.yaml")
            for bad in ("../x.yaml", "/etc/hosts", "a/../../x", ""):
                with self.assertRaises(ValueError, msg=bad):
                    fixture_path(d, bad)

    def test_load_tests_reads_ids_and_reports_problems(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conformance_dir(root)
            good = root / "conformance/given/present"
            good.mkdir(parents=True)
            (good / "ruleset.yaml").write_text("rules: {}\n")
            (good / "test.json").write_text(json.dumps({"for": ["/req/given/evaluate"], "class": "linter-core", "purpose": "Runs.", "expect": {"ruleset": "valid"}}))
            bad = root / "conformance/given/broken"
            bad.mkdir()
            (bad / "test.json").write_text(json.dumps({"for": ["/req/x/y"], "class": "linter-core", "purpose": "Runs.", "ruleset": "../../x.yaml", "expect": {"ruleset": "valid"}}))
            tests, errors = read_tests(root)
            self.assertEqual([t.id for t in tests], ["/conf/given/broken", "/conf/given/present"])
            self.assertEqual(tests[1].covers, ["/req/given/evaluate"])
            joined = "\n".join(errors)
            self.assertIn("relative path inside the test directory", joined)
            self.assertEqual(tests[1].klass, "linter-core")

    def test_the_schema_rejects_a_missing_class_and_unknown_keys(self):
        valid = {"for": ["/req/given/evaluate"], "class": "linter-core", "purpose": "Runs.", "expect": {"ruleset": "valid"}}
        cases = {
            "missing 'class'": {k: v for k, v in valid.items() if k != "class"},
            "unexpected property 'extra'": {**valid, "extra": 1},
            "unexpected property 'nope'": {**valid, "expect": {"nope": 1}},
            "expected array": {**valid, "for": "/req/given/evaluate"},
            "expected True": {**valid, "expect": {"rejected": 1}},
            "expected integer, got bool": {**valid, "expect": {"results": [{"severity": True}]}},
            "$.for: expected at least 1 items, got 0": {**valid, "for": []},
            "$.purpose: ' ' does not match": {**valid, "purpose": " "},
            "$.expect: matches none of the 3 alternatives in oneOf": {**valid, "expect": {}},
            "$.expect: unexpected property 'results'": {**valid, "expect": {"ruleset": "valid", "results": []}},
            "$.expect: unexpected property 'rejected'": {**valid, "expect": {"rejected": True, "results": []}},
            "$.expect: missing 'results'": {**valid, "expect": {"ordered": True}},
            "$.expect.ordered: expected boolean, got int": {**valid, "expect": {"results": [], "ordered": 1}},
            "$.expect.results[2]: unexpected property 'nope'": {**valid, "expect": {"results": [{"severity": True}, {"severity": True}, {"nope": 1}]}},
        }
        forms = [{**valid, "expect": e} for e in ({"ruleset": "invalid"}, {"rejected": True}, {"results": []}, {"results": [{"code": "r"}], "ordered": True},
                                                        {"results": [], "ordered": False})]
        for expected, data in [*(("", form) for form in forms), *cases.items()]:
            with tempfile.TemporaryDirectory() as tmp:
                d = conformance_dir(Path(tmp)) / "given/one"
                d.mkdir(parents=True)
                (d / "ruleset.yaml").write_text("rules: {}\n")
                (d / "test.json").write_text(json.dumps(data))
                tests, errors = read_tests(Path(tmp))
                if expected:
                    self.assertIn(expected, "\n".join(errors))
                    self.assertEqual(tests, [])
                else:
                    self.assertEqual(errors, [])
                    self.assertEqual(len(tests), 1)


class Validator(unittest.TestCase):
    def test_one_of_takes_exactly_one_alternative(self):
        schema = {"oneOf": [{"type": "integer"}, {"type": "number"}, {"type": "string", "pattern": "^a"}]}
        self.assertEqual(validate(schema, 1.5), [])
        self.assertEqual(validate(schema, "ab"), [])
        self.assertEqual(validate(schema, 1), ["$: matches 2 of the alternatives in oneOf; it has to match exactly one"])
        none = "$: matches none of the {} alternatives in oneOf. The closest report:"
        self.assertEqual(validate(schema, "b"), [none.format(3), "$: expected integer, got str", "$: expected number, got str", "$: 'b' does not match ^a"])
        self.assertEqual(validate({"oneOf": [{"required": ["a", "b"]}, {"required": ["c"]}]}, {}), [none.format(2), "$: missing 'c'"])
        deep = {"oneOf": [{"required": ["a"]}, {"properties": {"b": {"type": "array", "items": {"type": "integer"}}}}]}
        self.assertEqual(validate(deep, {"b": ["x", "y"]}), [none.format(2), "$.b[0]: expected integer, got str", "$.b[1]: expected integer, got str"])

    def test_a_ref_names_a_file_and_a_place_in_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "other.json").write_text(json.dumps({"properties": {"a": {"type": "integer"}}}))
            schema = {"properties": {"x": {"$ref": "other.json#/properties/a"}}}
            self.assertEqual(validate(schema, {"x": 1}, base=Path(tmp)), [])
            self.assertEqual(validate(schema, {"x": "1"}, base=Path(tmp)), ["$.x: expected integer, got str"])
            self.assertEqual(inlined({"description": "X.", "properties": {"x": {"$ref": "other.json#/properties/a", "title": "T"}}}, Path(tmp)),
                             {"description": "X.", "properties": {"x": {"type": "integer", "title": "T"}}})
            (Path(tmp) / "loose.json").write_text(json.dumps({"properties": {"a": {"minLength": 3}, "b": {"$ref": "other.json"}}, "title": "T"}))
            for ref, expected in (("missing.json#/properties/a", "does not resolve"), ("other.json#/properties/b", "does not resolve"),
                                  ("loose.json#/properties/a", "the build's validator does not know 'minLength'"),
                                  ("loose.json#/properties/b", "follows a '$ref' only from the registry schema"),
                                  ("loose.json#/title", "takes only an object as a schema")):
                with self.assertRaises(SpecError) as caught:
                    validate({"$ref": ref}, 1, base=Path(tmp))
                self.assertIn(f"the $ref {ref!r}", str(caught.exception))
                self.assertIn(expected, str(caught.exception))
        self.assertEqual(unsupported({"$ref": "other.json#/properties/a"}), ["#: the build's validator follows a '$ref' only from the registry schema"])
        self.assertEqual(unsupported({"$ref": "other.json#/properties/a"}, refs=True), [])
        for ref in ("#/properties/a", "other.json#anchor", 1):
            self.assertEqual(unsupported({"$ref": ref}, refs=True), ["#: the build's validator takes only a '$ref' that names another file, with or without a JSON Pointer"])

    def test_a_schema_the_validator_cannot_check_is_refused(self):
        self.assertEqual(unsupported(json.loads(TEST_SCHEMA.read_text(encoding="utf-8"))), [])
        self.assertEqual(unsupported(json.loads((TEST_SCHEMA.parents[2] / "schema/registry.schema.json").read_text(encoding="utf-8")), refs=True), [])
        schema = {"type": ["object", "date"], "minProperties": 1, "additionalProperties": {"type": "string"},
                  "properties": {"a": {"type": "array", "uniqueItems": True, "items": {"minLength": 1}}},
                  "oneOf": [{"description": "Fine."}, True]}
        know = "the build's validator does not know"
        self.assertEqual(unsupported(schema), [
            f"#: {know} 'minProperties'",
            f"#: {know} the type 'date'",
            "#: the build's validator takes only true or false for 'additionalProperties'",
            f"#/properties/a: {know} 'uniqueItems'",
            f"#/properties/a/items: {know} 'minLength'",
            "#/oneOf/1: the build's validator takes only an object as a schema",
        ])


class Escaping(unittest.TestCase):
    def test_source_text_escapes_outside_code_spans(self):
        self.assertEqual(source_text("a <b> `x<y>` c"), "a &lt;b&gt; `x<y>` c")

    def test_quote_markup_strips_links_and_keeps_code(self):
        self.assertEqual(quote_markup("A [=linter=] MUST see `$ref` [[!RFC8259]]"), "A linter MUST see <code>$ref</code> RFC8259")


SCHEMA = {
    "$defs": {
        "Severity": {"title": "Severity", "enum": ["error", "warn"]},
        "Thing": {"type": "object", "properties": {
            "severity": {"$ref": "#/$defs/Severity", "description": "How bad it is."},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "Labels."},
            "secret": {"type": "string"},
            "loud": {"type": "string", "description": "A linter MUST shout."},
        }, "required": ["severity"]},
    }
}


class SchemaTables(unittest.TestCase):
    def test_type_cell_links_defined_values_and_describes_the_rest(self):
        self.assertEqual(type_cell(SCHEMA, {"$ref": "#/$defs/Severity"}), "string, see [[#rule-severity|Severity]]")
        self.assertEqual(type_cell(SCHEMA, {"type": "array", "items": {"type": "string"}}), "array of strings")

    def test_table_reports_missing_descriptions_and_keywords(self):
        html, problems = schema_table(SCHEMA, "Thing")
        self.assertIn("<code>severity</code></td><td>string, see [[#rule-severity|Severity]]</td><td>yes</td>", html)
        self.assertIn("'secret' has no description", "\n".join(problems))
        self.assertIn("'loud' uses a BCP 14 keyword", "\n".join(problems))


class LineChecks(unittest.TestCase):
    def test_discussion_mentions_need_their_link(self):
        ok = 'See <a href="https://github.com/orgs/openlint/discussions/13">discussion #13</a>.'
        self.assertEqual(check_discussion_links(SRC, ok), [])
        self.assertEqual(len(check_discussion_links(SRC, "See discussion #13.")), 1)
        self.assertEqual(len(check_discussion_links(SRC, ok.replace("/13", "/12"))), 1)

    def test_underscore_emphasis_is_caught_outside_code(self):
        self.assertEqual(check_underscore_emphasis(SRC, "x `_a_` y"), [])
        self.assertEqual(len(check_underscore_emphasis(SRC, "_This is informative._")), 1)

    def test_issues_index_link_needs_an_issue(self):
        self.assertEqual(check_issues_index(SRC, "Issue: open.\n\nSee [[#issues-index]]."), [])
        self.assertEqual(len(check_issues_index(SRC, "See [[#issues-index]].")), 1)


class AcrossDrafts(unittest.TestCase):
    def test_a_later_draft_lists_the_same_requirements(self):
        a = requirement("/req/a/b", "A linter MUST x.")
        notices: list[str] = []
        self.assertEqual(compare_drafts(version("v1", [a]), version("v2", [a]), notices), [])
        missing = compare_drafts(version("v1", [a]), version("v2", []), notices)
        self.assertIn("is missing from the v2 draft", missing[0])
        changed = compare_drafts(version("v1", [a]), version("v2", [requirement("/req/a/b", "A linter MUST y.")]), notices)
        self.assertIn("differs between the v1 and v2 drafts", changed[0])
        removed_later = compare_drafts(version("v1", [a]), version("v2", [requirement("/req/a/b", "A linter MUST x.", status="removed")]), notices)
        self.assertEqual(removed_later, [])
        current_again = compare_drafts(version("v1", [requirement("/req/a/b", "x", status="removed")]), version("v2", [a]), notices)
        self.assertIn("stays removed", current_again[0])


class Runner(unittest.TestCase):
    def test_results_match_on_named_fields_and_order_when_asked(self):
        doc = Path("/tmp/doc.yaml")
        actual = [{"code": "b", "path": ["x"], "severity": 1, "source": "/tmp/doc.yaml"}, {"code": "a", "path": [], "severity": 0}]
        self.assertIsNone(conformance.compare([{"code": "a"}, {"code": "b", "has": ["severity"], "source": "${document}"}], actual, doc))
        self.assertIn("result 0 does not match", conformance.compare([{"code": "a"}, {"code": "b"}], actual, doc, ordered=True))
        self.assertIn("expected 1 results", conformance.compare([{"code": "a"}], actual, doc))

    def test_a_linter_that_breaks_the_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "r.yaml").write_text("rules: {}\n")
            (d / "d.yaml").write_text("{}\n")
            quiet = conformance.run_linter([sys.executable, "-c", "print('nope')"], d / "r.yaml", d / "d.yaml", d)
            self.assertEqual(quiet[0], "broken")
            rejected = conformance.run_linter([sys.executable, "-c", "import sys; sys.exit(2)"], d / "r.yaml", d / "d.yaml", d)
            self.assertEqual(rejected[0], "rejected")
            fine = conformance.run_linter([sys.executable, "-c", "print('[{\"code\": \"r\"}]')"], d / "r.yaml", d / "d.yaml", d)
            self.assertEqual(fine[:2], ("results", [{"code": "r"}]))


class Release(unittest.TestCase):
    def test_stamping_and_metadata(self):
        src = ('<div class=req id="/req/a/b" data-class=x>\n</div>\n<div class=req id="/req/a/c" data-class=x data-status="proposed">\n</div>\n'
               '<div class=req id="/req/a/d" data-class=x data-since="0.9.0">\n</div>\n')
        out, stamped = release.stamp_since(src, "1.0.0")
        self.assertEqual(stamped, {"/req/a/b"})
        self.assertIn('data-class=x data-since="1.0.0">', out)
        meta = "<pre class='metadata'>\nTitle: T\nWarning: custom\n</pre>\nbody\n"
        edited = release.edit_metadata(meta, {"Date": "2026-01-01", "Title": "U"}, {"Warning"})
        self.assertEqual(edited, "<pre class='metadata'>\nTitle: U\nDate: 2026-01-01\n</pre>\nbody\n")


    def test_a_release_gives_each_schema_its_own_id(self):
        for path in VERSIONED_SCHEMAS:
            text = (TEST_SCHEMA.parents[1] / path).read_text(encoding="utf-8")
            url = f"https://spec.openlint.org/1.0.0/{path}"
            self.assertEqual(json.loads(with_id(text, url)), {**json.loads(text), "$id": url}, path)


MINIMAL_BS = """<pre class='metadata'>
Title: Tiny
Text Macro: VERSIONLABEL Working Draft 1.x
</pre>

# Conformance # {#conformance}

<div class=class id="/conf/linter-core" data-target=linter>
Everything.
</div>

<div class=class id="/conf/linter-extra" data-target=linter>
More.
</div>

# Linting # {#linting}

## Given ## {#given}

<div class=req id="/req/given/evaluate" data-class=linter-core>
A linter MUST evaluate `given`.
</div>

<div class=req id="/req/given/quiet" data-class=linter-core>
A linter SHOULD not.
</div>
"""


class Parsing(unittest.TestCase):
    def test_a_tiny_specification_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v1"
            root.mkdir()
            (root / "index.bs").write_text(MINIMAL_BS)
            (root / "formats.json").write_text("{}")
            (root / "ruleset.schema.json").write_text(json.dumps({"$id": "https://spec.openlint.org/v1/draft/ruleset.schema.json",
                                                                 "$defs": {"Format": {"enum": []}}}))
            t = conformance_dir(root) / "given/evaluate"
            t.mkdir(parents=True)
            (t / "ruleset.yaml").write_text("rules: {}\n")
            (t / "document.yaml").write_text("{}\n")
            (t / "test.json").write_text(json.dumps({"for": ["/req/given/evaluate"], "class": "linter-core", "purpose": "Runs.", "document": "document.yaml",
                                                     "expect": {"results": [{"code": "r"}]}}))
            with self.assertRaises(SpecError) as caught:
                parse_version("v1", root)
            message = str(caught.exception)
            self.assertIn("/req/given/quiet uses SHOULD", message)
            self.assertIn("/req/given/quiet has no conformance test", message)
            (root / "index.bs").write_text(MINIMAL_BS.replace("A linter SHOULD not.", "A linter MUST not.")
                                           .replace('id="/req/given/quiet" data-class=linter-core', 'id="/req/given/quiet" data-class=linter-core data-status=removed data-removed="1.1.0"'))
            v = parse_version("v1", root)
            self.assertEqual([r.id for r in v.requirements], ["/req/given/evaluate", "/req/given/quiet"])
            self.assertEqual(v.tests[0].klass, "linter-core")
            self.assertIn('<em class="rfc2119">MUST</em>', v.expanded)
            test_json = json.loads((t / "test.json").read_text())
            for ordered, carried in ((False, {}), (True, {"ordered": True})):
                (t / "test.json").write_text(json.dumps({**test_json, "expect": {**test_json["expect"], "ordered": ordered}}))
                reg = registry(parse_version("v1", root))
                self.assertEqual(reg["tests"][0]["expect"], {**test_json["expect"], **carried})
                check_registry(reg, "v1", root)
            reg["tests"][0].update({"expect": {"ruleset": "valid", "results": []}, "for": [], "class": "/conf/linter-core", "purpose": " ", "ruleset": 1, "files": [1]})
            with self.assertRaises(SpecError) as caught:
                check_registry(reg, "v1", root)
            for expected in ("$.tests[0].expect: matches none of the 3 alternatives in oneOf", "$.tests[0].for: expected at least 1 items", "$.tests[0].class: '/conf/linter-core' does not match",
                             "$.tests[0].purpose: ' ' does not match", "$.tests[0].ruleset: expected string, got int", "$.tests[0].files[0]: expected string, got int"):
                self.assertIn(expected, str(caught.exception))
            for wrong, expected in (("linter-extra", "class is 'linter-extra', but its requirements belong to 'linter-core'"),
                                    ("no-such-class", "class 'no-such-class' is not a declared class")):
                (t / "test.json").write_text(json.dumps({**test_json, "class": wrong}))
                with self.assertRaises(SpecError) as caught:
                    parse_version("v1", root)
                self.assertIn(expected, str(caught.exception))
            (root / "index.bs").write_text(MINIMAL_BS.replace('id="/req/given/evaluate" data-class=linter-core', 'id="/req/given/evaluate" data-class=undeclared'))
            (t / "test.json").write_text(json.dumps({**test_json, "class": "undeclared"}))
            with self.assertRaises(SpecError) as caught:
                parse_version("v1", root)
            self.assertIn("class 'undeclared' is not a declared class", str(caught.exception))

    def test_each_schema_id_is_the_url_it_is_published_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in VERSIONED_SCHEMAS:
                (root / path).parent.mkdir(exist_ok=True)
                (root / path).write_text(json.dumps({"$id": f"https://spec.openlint.org/v1/draft/{path}"}))
            self.assertEqual(check_schema_id("v1", root), [])
            self.assertEqual(len(check_schema_id("1.0.0", root)), 2)
            (root / "conformance/test.schema.json").write_text("{}")
            self.assertEqual(len(check_schema_id("v1", root)), 1)
            self.assertIn("conformance/test.schema.json: $id is None; it has to be 'https://spec.openlint.org/v1/draft/conformance/test.schema.json'", check_schema_id("v1", root)[0])

    def test_the_test_schema_lives_with_the_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "conformance").mkdir()
            _, errors = read_tests(Path(tmp))
            self.assertIn("conformance/test.schema.json: file missing", "\n".join(errors))
            for broken, expected in (("{", r"conformance/test\.schema\.json: .*line 1 column 2"), ("[]", r"conformance/test\.schema\.json: #: the build's validator takes only an object as a schema"),
                                     ('{"properties": {"expect": {"minProperties": 1}}}', r"conformance/test\.schema\.json: #/properties/expect: the build's validator does not know 'minProperties'")):
                (Path(tmp) / "conformance/test.schema.json").write_text(broken)
                tests, errors = read_tests(Path(tmp))
                self.assertEqual(tests, [])
                self.assertRegex("\n".join(errors), expected)
            (Path(tmp) / "conformance/test.schema.json").write_text("{")
            self.assertEqual(check_schema_id("v1", Path(tmp)), [])


if __name__ == "__main__":
    unittest.main()
