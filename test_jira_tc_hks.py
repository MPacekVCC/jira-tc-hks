import json
import tempfile
import unittest
from pathlib import Path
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
                self.assertEqual(run.call_args.args[0][-2:], ["--output", str(document_file.parent)])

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
