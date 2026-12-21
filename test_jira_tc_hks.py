import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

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
        self.assertEqual(wrapper.extractor.documents_from_matches(wrapper.extractor.document_matches(description)), [
            {"doc_no": "34552040", "rev": "002", "sheet": "01"},
            {"doc_no": "34214674", "rev": "007", "sheet": "01"},
            {"doc_no": "34409523", "rev": "009", "sheet": "01"},
        ])

    def test_extract_documents_keeps_distinct_sheets_and_leading_zeros(self):
        self.assertEqual(wrapper.extractor.documents_from_matches(wrapper.extractor.document_matches(
            "NOTE-ABC-123-01-2 NOTE-ABC-123-002-2 NOTE_ABC_123_01_002"
        )), [
            {"doc_no": "123", "rev": "002", "sheet": "01"},
            {"doc_no": "123", "rev": "002", "sheet": "002"},
        ])

    def test_invalid_or_missing_documents_fail(self):
        for description in ("nothing here", "NOTE-SACA-123456789-01-2", "NOTE-SACA-12345678-01-1234"):
            with self.subTest(description=description), self.assertRaises(wrapper.extractor.ExtractorError):
                wrapper.extractor.document_matches(description)

    def test_three_letter_document_type_is_accepted(self):
        self.assertEqual(
            wrapper.extractor.documents_from_matches(wrapper.extractor.document_matches("NOTE-ABC-123456-01-2")),
            [{"doc_no": "123456", "rev": "002", "sheet": "01"}],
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
        matches = wrapper.extractor.document_matches(description)
        metadata = wrapper.create_metadata("TEST-123", wrapper.extractor.metadata_documents_from_matches(matches))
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
        matches = wrapper.extractor.document_matches("NOTE-WPRR-34214677-01-1")
        documents = wrapper.extractor.metadata_documents_from_matches(matches)
        with patch.object(wrapper, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 16, 10, 15, 30, 123987, tzinfo=timezone.utc)
            first = wrapper.create_metadata("TEST_A-123", documents)
            second = wrapper.create_metadata("TEST_A-123", documents)
        clock.now.assert_called_with(timezone.utc)
        self.assertEqual(first["documents"], [])
        self.assertEqual(first["review_id"], "TESTA12320261216101530123")
        self.assertEqual(first["review_id"], second["review_id"])

    def test_one_document_runs_with_ticket_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory]
            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper.extractor, "fetch_description", return_value="NOTE-QDFM-34496124-002-2"), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertEqual(wrapper.main(), 0)
                document_file = Path(directory) / "TEST-123" / "document.json"
                self.assertEqual(json.loads(document_file.read_text(encoding="utf-8")),
                                 [{"doc_no": "34496124", "rev": "002", "sheet": "002"}])
                metadata = json.loads((document_file.parent / "metadata.json").read_text(encoding="utf-8"))
                self.assertEqual(metadata["documents"], [
                    {"doc_no": "34496124", "rev": "002", "purpose": "Target",
                     "full_document_name": "NOTE-QDFM-34496124-002-2"},
                ])
                self.assertRegex(metadata["review_id"], r"^TEST123[0-9]{17}$")
                self.assertEqual(run.call_args.args[0][-2:], ["--output", str(document_file.parent)])

    def test_rerun_replaces_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory]
            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper.extractor, "fetch_description", side_effect=[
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
                    patch.object(wrapper.extractor, "fetch_description", return_value="NOTE-QDFM-34496124-01-2"), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertEqual(wrapper.main(), 0)
                output = root / "download" / "TEST-123"
                self.assertTrue((output / "document.json").is_file())
                self.assertEqual(run.call_args.args[0][-3:],
                                 [str(root / "private.tc_cred.json"), "--output", str(output)])

    def test_missing_extractor_reports_initialization_requirement(self):
        with patch.object(wrapper.sys, "argv", ["jira_tc_hks.py", "TEST-123"]), \
                patch.object(wrapper, "extractor", None):
            with self.assertRaisesRegex(wrapper.WrapperError, "submodule is not initialized"):
                wrapper.main()

    def test_jira_error_is_reported_before_downloader_update(self):
        error = wrapper.extractor.ExtractorError("Cannot read Jira credentials.")
        with patch.object(wrapper.sys, "argv", ["jira_tc_hks.py", "TEST-123"]), \
                patch.object(wrapper.extractor, "fetch_description", side_effect=error), \
                patch.object(wrapper, "update_downloader") as update:
            with self.assertRaisesRegex(wrapper.WrapperError, "Cannot read Jira credentials"):
                wrapper.main()
            update.assert_not_called()

    def test_jira_credentials_come_from_current_working_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fallback = root / "extractor-private.json"
            fallback.write_text(json.dumps({
                "jira_url": "https://example.invalid", "email": "other", "api_key": "token",
            }), encoding="utf-8")
            original = Path.cwd()
            try:
                os.chdir(root)
                with patch.object(wrapper.sys, "argv", ["jira_tc_hks.py", "TEST-123"]), \
                        patch.object(wrapper.extractor, "DEFAULT_CREDENTIALS", fallback), \
                        patch.object(wrapper.extractor, "build_opener") as opener:
                    with self.assertRaisesRegex(wrapper.WrapperError, "Cannot read Jira credentials"):
                        wrapper.main()
                    opener.assert_not_called()
                    (root / "private.jira.json").write_text(json.dumps({
                        "jira_url": "https://example.invalid", "email": "working", "api_key": "token",
                    }), encoding="utf-8")
                    opener.return_value.open.side_effect = HTTPError(
                        "https://example.invalid", 403, "Forbidden", {}, None,
                    )
                    with self.assertRaisesRegex(wrapper.WrapperError, "HTTP 403"):
                        wrapper.main()
                    request = opener.return_value.open.call_args.args[0]
                    self.assertEqual(request.get_header("Authorization"), "Basic d29ya2luZzp0b2tlbg==")
            finally:
                os.chdir(original)

    def test_invalid_extractor_output_does_not_start_downloader(self):
        with tempfile.TemporaryDirectory() as directory:
            def extract(key, output, credentials_file):
                output.mkdir(parents=True, exist_ok=True)
                (output / "document.json").write_text('{"documents": []}', encoding="utf-8")

            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory]
            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper.extractor, "extract_issue", side_effect=extract):
                with self.assertRaisesRegex(wrapper.WrapperError, "invalid structure"):
                    wrapper.main()

    def test_references_run_after_download_for_each_target_in_ticket_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference_finder = root / "reference-finder.mjs"
            reference_finder.write_text("", encoding="utf-8")
            credentials = root / "custom-credentials.json"
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory, "-r",
                         "--tc-credentials", str(credentials)]
            filenames = [
                "NOTE_TESC_34409523_01_9_1797412740013.pdf",
                "NOTE-ABCD-12345-01-2_extra.docm",
            ]
            found = [
                [{"doc_no": "111", "rev": "001", "sheet": "01", "index": "1", "description": "First"},
                 {"doc_no": "222", "rev": "002", "sheet": "002", "index": "2", "description": "Second"}],
                [{"doc_no": "222", "rev": "002", "sheet": "002", "index": "3", "description": "Duplicate"},
                 {"doc_no": "222", "rev": "002", "sheet": "02", "index": None, "description": "Other sheet"},
                 {"doc_no": "333", "rev": "003", "sheet": "01", "index": None, "description": "Third"}],
            ]
            reference_inputs = []
            temporary_inputs = []

            def run(command, check=False):
                if command[1] == str(wrapper.DOWNLOADER / "tc_hks.cjs"):
                    output = Path(command[-1])
                    if output.name == "references":
                        temporary_input = Path(command[2])
                        temporary_inputs.append(temporary_input)
                        reference_inputs.append(json.loads(temporary_input.read_text(encoding="utf-8")))
                        return SimpleNamespace(returncode=0 if len(reference_inputs) == 1 else 4)
                    else:
                        for filename in filenames:
                            (output / filename).write_bytes(b"document")
                else:
                    index = filenames.index(Path(command[2]).name)
                    output = Path(command[-1])
                    (output / "references.json").write_text(json.dumps(found[index]), encoding="utf-8")
                    (output / f"target-{index}.json").write_text("extracted", encoding="utf-8")
                    images = output / "images"
                    images.mkdir()
                    (images / "shared.png").write_text(str(index), encoding="utf-8")
                return SimpleNamespace(returncode=0)

            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper.extractor, "fetch_description", return_value=(
                        "NOTE-TESC-34409523-01-9\nNOTE-ABCD-12345-01-2"
                    )), \
                    patch.object(wrapper, "update_downloader"), \
                    patch.object(wrapper, "REFERENCE_FINDER", reference_finder), \
                    patch.object(wrapper.subprocess, "run", side_effect=run) as subprocess_run:
                self.assertEqual(wrapper.main(), 0)
                ticket_folder = root / "TEST-123"
                references_file = ticket_folder / "references.json"
                self.assertEqual(json.loads(references_file.read_text(encoding="utf-8")), found[0] + found[1])
                self.assertEqual((ticket_folder / "images" / "shared.png").read_text(encoding="utf-8"), "1")
                self.assertTrue((ticket_folder / "target-0.json").is_file())
                self.assertTrue((ticket_folder / "target-1.json").is_file())
                references_file.write_text('[{"old": true}]', encoding="utf-8")
                self.assertEqual(wrapper.main(), 4)
                self.assertEqual(json.loads(references_file.read_text(encoding="utf-8")), found[0] + found[1])

            calls = [call.args[0] for call in subprocess_run.call_args_list]
            self.assertEqual(len(calls), 8)
            self.assertEqual(calls[0][1], str(wrapper.DOWNLOADER / "tc_hks.cjs"))
            self.assertEqual(calls[1][1], str(reference_finder))
            self.assertEqual(calls[1][2], str(ticket_folder / filenames[0]))
            self.assertEqual(Path(calls[1][-1]).parent, ticket_folder)
            self.assertEqual(calls[2][1], str(reference_finder))
            self.assertEqual(calls[2][2], str(ticket_folder / filenames[1]))
            self.assertEqual(Path(calls[2][-1]).parent, ticket_folder)
            self.assertEqual(calls[3][1], str(wrapper.DOWNLOADER / "tc_hks.cjs"))
            self.assertEqual(calls[3][3:], [str(credentials), "--output", str(ticket_folder / "references")])
            expected = [{"doc_no": "111", "rev": "001", "sheet": "01"},
                        {"doc_no": "222", "rev": "002", "sheet": "002"},
                        {"doc_no": "222", "rev": "002", "sheet": "02"},
                        {"doc_no": "333", "rev": "003", "sheet": "01"}]
            self.assertEqual(reference_inputs, [expected, expected])
            self.assertTrue(all(not path.exists() for path in temporary_inputs))
            self.assertFalse(any(path.name.startswith(".reference-finder-") for path in ticket_folder.iterdir()))

    def test_reference_download_failure_is_reported_and_input_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "references.json").write_text(json.dumps([
                {"doc_no": "123", "rev": "001", "sheet": "01", "index": 1, "description": "Example"},
            ]), encoding="utf-8")
            temporary_inputs = []

            def run(command, check=False):
                temporary_inputs.append(Path(command[2]))
                self.assertTrue(temporary_inputs[-1].is_file())
                return SimpleNamespace(returncode=4)

            with patch.object(wrapper.subprocess, "run", side_effect=run):
                self.assertEqual(wrapper.download_references(output, output / "credentials.json"), 4)
            self.assertFalse(temporary_inputs[0].exists())

    def test_invalid_reference_download_input_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            for value in ([], [{"doc_no": "123"}],
                          [{"doc_no": "123456789", "rev": "001", "sheet": "01"}],
                          [{"doc_no": "123", "rev": "001"}],
                          [{"doc_no": "123", "rev": "001", "sheet": " 02"}]):
                with self.subTest(value=value):
                    (output / "references.json").write_text(json.dumps(value), encoding="utf-8")
                    with self.assertRaises(wrapper.WrapperError):
                        wrapper.download_references(output, output / "credentials.json")

    def test_invalid_reference_output_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            reference_finder = output / "reference-finder.mjs"
            reference_finder.write_text("", encoding="utf-8")
            (output / "metadata.json").write_text(json.dumps({"documents": [{
                "purpose": "Target", "full_document_name": "NOTE-QDFM-34496124-01-2",
            }]}), encoding="utf-8")
            (output / "NOTE_QDFM_34496124_01_2.pdf").write_bytes(b"document")

            def run(command, check=False):
                (Path(command[-1]) / "references.json").write_text("{}", encoding="utf-8")
                return SimpleNamespace(returncode=0)

            with patch.object(wrapper, "REFERENCE_FINDER", reference_finder), \
                    patch.object(wrapper.subprocess, "run", side_effect=run):
                with self.assertRaisesRegex(wrapper.WrapperError, "not a JSON array"):
                    wrapper.run_reference_finder(output)

    def test_references_fail_when_target_download_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            reference_finder = Path(directory) / "reference-finder.mjs"
            reference_finder.write_text("", encoding="utf-8")
            arguments = ["jira_tc_hks.py", "TEST-123", "--output", directory, "--references"]
            with patch.object(wrapper.sys, "argv", arguments), \
                    patch.object(wrapper.extractor, "fetch_description", return_value="NOTE-QDFM-34496124-01-2"), \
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
                    patch.object(wrapper.extractor, "fetch_description", return_value="NOTE-QDFM-34496124-01-2"), \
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
