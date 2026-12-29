import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from tools.migration import compare, ManifestError, strict_json_object

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def fixture(name="match"):
    return json.loads((EXAMPLES / f"migration-{name}.json").read_text())


class MigrationTests(unittest.TestCase):
    def test_match_keeps_exact_direction_and_no_reverse_grant(self):
        report = compare(fixture())
        self.assertEqual(report["status"], "inventory_match")
        self.assertEqual(len(report["retained_authorized_operations"]), 1)
        self.assertEqual(report["added_authorized_operations_REVIEW_ONLY"], [])
        self.assertEqual(report["removed_authorized_operations"], [])

    def test_role_reply_reverse_send_and_uncertain_block(self):
        report = compare(fixture("blocked"))
        self.assertEqual(report["status"], "blocked")
        self.assertIn("directional_privilege_difference", report["blockers"])
        self.assertIn("reply_policy_difference", report["blockers"])
        self.assertIn("manager_or_coordinator_role_difference", report["blockers"])
        self.assertIn("outstanding_messages_require_manual_reconciliation", report["blockers"])
        self.assertEqual(report["role_changes_REVIEW_ONLY"][0]["removed"], ["coordinator"])
        self.assertEqual(report["reply_differences"]["removed"][0]["operation"], "reply")
        self.assertEqual(report["added_authorized_operations_REVIEW_ONLY"][0]["operation"], "send")
        self.assertTrue(any(row["unknown_endpoint"] for row in report["outstanding_RECONCILE_ONLY"]))

    def test_unknown_mapping(self):
        doc = fixture()
        doc["mapping"][0]["old_ref"] = "missing"
        with self.assertRaisesRegex(ManifestError, "unknown mapping"):
            compare(doc)

    def test_duplicate_mapping(self):
        doc = fixture()
        doc["mapping"].append(copy.deepcopy(doc["mapping"][0]))
        with self.assertRaisesRegex(ManifestError, "ambiguous"):
            compare(doc)

    def test_crossed_native_and_instance(self):
        for field in ("native_id", "instance"):
            with self.subTest(field=field):
                doc = fixture()
                doc["proposed"]["sessions"][0][field] = "other"
                with self.assertRaisesRegex(ManifestError, "identity/instance mismatch"):
                    compare(doc)

    def test_overlapping_native_identity(self):
        doc = fixture()
        row = copy.deepcopy(doc["old"]["sessions"][0])
        row["ref"] = "another-alias"
        doc["old"]["sessions"].append(row)
        with self.assertRaisesRegex(ManifestError, "overlapping"):
            compare(doc)

    def test_unmapped_messages_and_grants(self):
        doc = fixture()
        doc["mapping"].pop()
        doc["outstanding"] = [{"message_ref":"p", "source":"legacy-a", "target":"legacy-b", "state":"in_flight"}]
        report = compare(doc)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(len(report["unmapped_old_authorized_operations"]), 1)
        self.assertIsNone(report["outstanding_RECONCILE_ONLY"][0]["mapped_target"])

    def test_unknown_grant_endpoint_and_duplicate_pair(self):
        doc = fixture()
        doc["old"]["grants"][0]["target"] = "not-a-session"
        with self.assertRaisesRegex(ManifestError, "unknown endpoint"):
            compare(doc)
        doc = fixture()
        doc["old"]["grants"].append(copy.deepcopy(doc["old"]["grants"][0]))
        with self.assertRaisesRegex(ManifestError, "duplicate directional grant"):
            compare(doc)

    def test_no_standalone_new_reply_or_coordinator(self):
        doc = fixture()
        doc["proposed"]["grants"][0]["operations"].append("reply")
        with self.assertRaisesRegex(ManifestError, "standalone reply"):
            compare(doc)
        doc = fixture()
        doc["proposed"]["sessions"][0]["roles"] = ["coordinator"]
        with self.assertRaisesRegex(ManifestError, "no generic"):
            compare(doc)

    def test_bad_uid_and_extra_field(self):
        doc = fixture()
        doc["proposed"]["sessions"][0]["ref"] = "title"
        with self.assertRaisesRegex(ManifestError, "canonical"):
            compare(doc)
        doc = fixture()
        doc["old"]["sessions"][0]["title"] = "do not use"
        with self.assertRaisesRegex(ManifestError, "exactly the fields"):
            compare(doc)

    def test_duplicate_json_key_and_unknown_schema(self):
        with self.assertRaisesRegex(ManifestError, "duplicate JSON object key"):
            json.loads('{"schema_version":1,"schema_version":2}', object_pairs_hook=strict_json_object)
        doc = fixture()
        doc["schema_version"] = True
        with self.assertRaisesRegex(ManifestError, "unsupported normalized schema"):
            compare(doc)

    def test_unknown_role_operation_and_empty_grant(self):
        for field, value in (("roles", ["admin"]), ("roles", ["manager", "manager"])):
            doc = fixture()
            doc["old"]["sessions"][0][field] = value
            with self.assertRaises(ManifestError):
                compare(doc)
        for value in ([], ["*"], ["send", "send"]):
            doc = fixture()
            doc["old"]["grants"][0]["operations"] = value
            with self.assertRaises(ManifestError):
                compare(doc)

    def test_cli_returns_documented_codes(self):
        for sample, expected in (("match", 0), ("blocked", 1), ("absent", 2)):
            with self.subTest(sample=sample):
                path = EXAMPLES / f"migration-{sample}.json"
                result = subprocess.run(
                    [sys.executable, "-B", str(ROOT / "tools/migration.py"), str(path)],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, expected, result.stderr)


if __name__ == "__main__":
    unittest.main()
