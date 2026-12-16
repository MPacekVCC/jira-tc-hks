import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jira_tc_hks as wrapper


class ExtractionTests(unittest.TestCase):
    def test_rich_text_filenames_and_revisions(self):
        description = {
            "type": "doc",
            "content": [
                {"type": "paragraph", "content": [
                    {"type": "text", "text": "NOTE-SACA-3455"},
                    {"type": "text", "text": "2040-01-2_optional-3"},
                ]},
                {"type": "paragraph", "content": [
                    {"type": "text", "text": "NOTE_WPRR_34214674_01_007"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "NOTE-TESC-34409523-01-9"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "NOTE-SACA-34552040-01-002"},
                ]},
            ],
        }
        self.assertEqual(wrapper.extract_documents(description), [
            {"doc_no": "34552040", "rev": "002"},
            {"doc_no": "34214674", "rev": "007"},
            {"doc_no": "34409523", "rev": "009"},
        ])

    def test_invalid_or_missing_documents_fail(self):
        for description in ("nothing here", "NOTE-SACA-123456789-01-2", "NOTE-SACA-12345678-01-1234"):
            with self.subTest(description=description), self.assertRaises(wrapper.WrapperError):
                wrapper.extract_documents(description)

    def test_three_letter_document_type_is_accepted(self):
        self.assertEqual(
            wrapper.extract_documents("NOTE-ABC-123456-01-2"),
            [{"doc_no": "123456", "rev": "002"}],
        )

    def test_metadata_classifies_documents_by_type_and_line(self):
        description = (
            "NOTE-TESC-34409523-01-9_extra.pdf\n"
            "VR NOTE-WPRR-34214674-01-7\n"
            "CR NOTE_WPRR_34214675_01_8\n"
            "VR CR NOTE-WPRR-34214676-01-9\n"
            "NOTE-WPRR-34214677-01-1\n"
            "NOTE-TESC-34409523-01-9\n"
        )
        metadata = wrapper.create_metadata("TEST-123", wrapper.document_matches(description))
        self.assertEqual(metadata["documents"], [
            {"doc_no": "34409523", "rev": "009", "purpose": "Target",
             "full_document_name": "NOTE-TESC-34409523-01-9"},
            {"doc_no": "34214674", "rev": "007", "purpose": "VR",
             "full_document_name": "NOTE-WPRR-34214674-01-7"},
            {"doc_no": "34214675", "rev": "008", "purpose": "CR",
             "full_document_name": "NOTE_WPRR_34214675_01_8"},
            {"doc_no": "34214676", "rev": "009", "purpose": "VR",
             "full_document_name": "NOTE-WPRR-34214676-01-9"},
            {"doc_no": "34214676", "rev": "009", "purpose": "CR",
             "full_document_name": "NOTE-WPRR-34214676-01-9"},
        ])

    def test_metadata_allows_missing_categories_and_formats_review_id(self):
        matches = wrapper.document_matches("NOTE-WPRR-34214677-01-1")
        with patch.object(wrapper, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 16, 10, 15, 30, 123987, tzinfo=timezone.utc)
            first = wrapper.create_metadata("TEST_A-123", matches)
            second = wrapper.create_metadata("TEST_A-123", matches)
        clock.now.assert_called_with(timezone.utc)
        self.assertEqual(first["documents"], [])
        self.assertEqual(first["review_id"], "TESTA12320261216101530123")
        self.assertEqual(first["review_id"], second["review_id"])

    def test_one_document_runs_with_ticket_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory]
            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper, "fetch_description", return_value="NOTE-QDFM-34496124-01-2"), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertEqual(wrapper.main(), 0)
                document_file = Path(directory) / "TEST-123" / "document.json"
                self.assertEqual(json.loads(document_file.read_text(encoding="utf-8")),
                                 [{"doc_no": "34496124", "rev": "002"}])
                metadata = json.loads((document_file.parent / "metadata.json").read_text(encoding="utf-8"))
                self.assertEqual(metadata["documents"], [
                    {"doc_no": "34496124", "rev": "002", "purpose": "Target",
                     "full_document_name": "NOTE-QDFM-34496124-01-2"},
                ])
                self.assertRegex(metadata["review_id"], r"^TEST123[0-9]{17}$")
                self.assertEqual(run.call_args.args[0][-2:], ["--output", str(document_file.parent)])

    def test_rerun_replaces_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory]
            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper, "fetch_description", side_effect=[
                        "NOTE-QDFM-34496124-01-2", "VR NOTE-WPRR-34214674-01-7",
                    ]), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper.subprocess, "run") as run:
                run.return_value.returncode = 0
                metadata_file = Path(directory) / "TEST-123" / "metadata.json"
                self.assertEqual(wrapper.main(), 0)
                first = json.loads(metadata_file.read_text(encoding="utf-8"))
                self.assertEqual(wrapper.main(), 0)
                second = json.loads(metadata_file.read_text(encoding="utf-8"))
                self.assertEqual([document["purpose"] for document in first["documents"]], ["Target"])
                self.assertRegex(second["review_id"], r"^TEST123[0-9]{17}$")
                self.assertEqual([document["purpose"] for document in second["documents"]], ["VR"])

    def test_default_paths_are_beside_wrapper(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(wrapper, "ROOT", root), \
                    patch.object(wrapper.sys, "argv", ["jira_tc_hks.py", "TEST-123"]), \
                    patch.object(wrapper, "fetch_description", return_value="NOTE-QDFM-34496124-01-2"), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertEqual(wrapper.main(), 0)
                output = root / "download" / "TEST-123"
                self.assertTrue((output / "document.json").is_file())
                self.assertEqual(run.call_args.args[0][-3:],
                                 [str(root / "private.tc_cred.json"), "--output", str(output)])

    def test_references_run_after_download_for_each_target_in_ticket_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference_finder = root / "reference-finder.mjs"
            reference_finder.write_text("", encoding="utf-8")
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory, "--references"]
            filenames = [
                "NOTE_TESC_34409523_01_9_1797412740013.pdf",
                "NOTE-ABCD-12345-01-2_extra.docm",
            ]

            def run(command, check=False):
                if command[1] == str(wrapper.DOWNLOADER / "tc_hks.cjs"):
                    output = Path(command[-1])
                    for filename in filenames:
                        (output / filename).write_bytes(b"document")
                return SimpleNamespace(returncode=0)

            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper, "fetch_description", return_value=(
                        "NOTE-TESC-34409523-01-9\nNOTE-ABCD-12345-01-2"
                    )), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper, "REFERENCE_FINDER", reference_finder), \
                    patch.object(wrapper.subprocess, "run", side_effect=run) as subprocess_run:
                self.assertEqual(wrapper.main(), 0)

            calls = [call.args[0] for call in subprocess_run.call_args_list]
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[0][1], str(wrapper.DOWNLOADER / "tc_hks.cjs"))
            ticket_folder = root / "TEST-123"
            self.assertEqual(calls[1][1], str(reference_finder))
            self.assertEqual(calls[1][2], str(ticket_folder / filenames[0]))
            self.assertEqual(calls[1][-2:], [
                "--output", str(ticket_folder / "references" / "NOTE-TESC-34409523-01-9"),
            ])
            self.assertEqual(calls[2][1], str(reference_finder))
            self.assertEqual(calls[2][2], str(ticket_folder / filenames[1]))
            self.assertEqual(calls[2][-2:], [
                "--output", str(ticket_folder / "references" / "NOTE-ABCD-12345-01-2"),
            ])

    def test_references_fail_when_target_download_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            reference_finder = Path(directory) / "reference-finder.mjs"
            reference_finder.write_text("", encoding="utf-8")
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory, "--references"]
            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper, "fetch_description", return_value="NOTE-QDFM-34496124-01-2"), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper, "REFERENCE_FINDER", reference_finder), \
                    patch.object(wrapper.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
                with self.assertRaisesRegex(wrapper.WrapperError, "No downloaded file matches Target"):
                    wrapper.main()

    def test_references_return_finder_failure_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference_finder = root / "reference-finder.mjs"
            reference_finder.write_text("", encoding="utf-8")
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory, "--references"]

            def run(command, check=False):
                if command[1] == str(wrapper.DOWNLOADER / "tc_hks.cjs"):
                    (Path(command[-1]) / "NOTE_QDFM_34496124_01_2.pdf").write_bytes(b"document")
                    return SimpleNamespace(returncode=0)
                return SimpleNamespace(returncode=4)

            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper, "fetch_description", return_value="NOTE-QDFM-34496124-01-2"), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper, "REFERENCE_FINDER", reference_finder), \
                    patch.object(wrapper.subprocess, "run", side_effect=run):
                self.assertEqual(wrapper.main(), 4)

    def test_downloader_rejects_local_main_ahead_of_remote(self):
        def fake_git(*args, capture=False):
            return {
                ("status", "--porcelain", "--untracked-files=no"): "",
                ("branch", "--show-current"): "main",
                ("rev-parse", "FETCH_HEAD"): "remote",
                ("rev-parse", "HEAD"): "local",
            }.get(args)

        with patch.object(wrapper, "git", side_effect=fake_git):
            with self.assertRaisesRegex(wrapper.WrapperError, "ahead"):
                wrapper.update_downloader()


if __name__ == "__main__":
    unittest.main()
