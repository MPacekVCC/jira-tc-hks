import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DOWNLOADER = ROOT / "tc-hks"
REFERENCE_FINDER = ROOT / "reference-finder" / "reference-finder.mjs"
EXTRACTOR = ROOT / "jira-tc-extractor" / "jira_tc_extractor.py"


class WrapperError(Exception):
    pass


def load_extractor():
    if not EXTRACTOR.is_file():
        return None
    spec = importlib.util.spec_from_file_location("jira_tc_extractor", EXTRACTOR)
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load the jira-tc-extractor submodule.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


extractor = load_extractor()


def create_metadata(key, documents):
    now = datetime.now(timezone.utc)
    timestamp = now.strftime("%Y%m%d%H%M%S") + f"{now.microsecond // 1000:03d}"
    return {"review_id": re.sub(r"[^A-Za-z0-9]", "", key) + timestamp, "documents": documents}


def normalized_document_name(value):
    if extractor is None:
        raise WrapperError("The jira-tc-extractor submodule is not initialized. Run: git submodule update --init jira-tc-extractor")
    match = extractor.FILENAME.fullmatch(value)
    if match is None:
        return None
    return re.sub(r"[-_]", "-", match.group(0)).casefold()


def run_reference_finder(output):
    metadata_file = output / "metadata.json"
    try:
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise WrapperError("Cannot read metadata.json for reference-finder.") from exc
    if not isinstance(metadata, dict) or not isinstance(metadata.get("documents"), list):
        raise WrapperError("metadata.json has an invalid documents list.")

    targets = []
    seen = set()
    for document in metadata["documents"]:
        if not isinstance(document, dict) or document.get("purpose") != "Target":
            continue
        name = document.get("full_document_name")
        normalized = normalized_document_name(name) if isinstance(name, str) else None
        if normalized is None:
            raise WrapperError("metadata.json contains a Target with an invalid full_document_name.")
        if normalized not in seen:
            seen.add(normalized)
            targets.append((name, normalized))
    if not targets:
        raise WrapperError("metadata.json contains no documents with purpose = Target.")
    if not REFERENCE_FINDER.is_file():
        raise WrapperError(
            "reference-finder is not available at reference-finder\\reference-finder.mjs. "
            "Initialize the reference-finder repository and its Extractor checkout."
        )

    try:
        downloaded_files = [path for path in output.iterdir() if path.is_file() and not path.is_symlink()]
    except OSError as exc:
        raise WrapperError("Cannot inspect the ticket folder for downloaded target files.") from exc

    references = []
    for name, normalized in targets:
        matches = []
        for path in downloaded_files:
            filename_match = extractor.FILENAME.match(path.name)
            if filename_match is not None and normalized_document_name(filename_match.group(0)) == normalized:
                matches.append(path)
        if not matches:
            raise WrapperError(f"No downloaded file matches Target {name} through its revision.")
        if len(matches) > 1:
            raise WrapperError(f"Multiple downloaded files match Target {name} through its revision.")

        print(f"Finding references in {matches[0].name}.", flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix=".reference-finder-", dir=output) as directory:
                reference_output = Path(directory)
                command = [
                    "node", str(REFERENCE_FINDER), str(matches[0]),
                    "--output", str(reference_output),
                ]
                try:
                    result = subprocess.run(command, check=False)
                except FileNotFoundError as exc:
                    raise WrapperError("Node.js was not found. Install Node.js and add it to PATH.") from exc
                if result.returncode != 0:
                    return result.returncode
                try:
                    found = json.loads((reference_output / "references.json").read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise WrapperError(f"Cannot read reference-finder output for Target {name}.") from exc
                if not isinstance(found, list):
                    raise WrapperError(f"reference-finder output for Target {name} is not a JSON array.")
                references.extend(found)
                for path in reference_output.iterdir():
                    if path.name == "references.json":
                        continue
                    if path.is_dir():
                        shutil.copytree(path, output / path.name, dirs_exist_ok=True)
                    else:
                        shutil.copy2(path, output / path.name)
        except OSError as exc:
            raise WrapperError("Cannot process or publish reference-finder output.") from exc
    try:
        (output / "references.json").write_text(json.dumps(references, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise WrapperError("Cannot write combined references.json to the ticket folder.") from exc
    return 0


def run_downloader(document_file, credentials, output):
    command = ["node", str(DOWNLOADER / "tc_hks.cjs"), str(document_file),
               str(credentials.resolve()), "--output", str(output)]
    try:
        return subprocess.run(command, check=False).returncode
    except FileNotFoundError as exc:
        raise WrapperError("Node.js was not found. Install Node.js and add it to PATH.") from exc
    except OSError as exc:
        raise WrapperError("Cannot start the tc-hks downloader.") from exc


def download_references(output, credentials):
    try:
        references = json.loads((output / "references.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise WrapperError("Cannot read references.json for reference downloads.") from exc
    if not isinstance(references, list) or not references:
        raise WrapperError("references.json must contain a non-empty array of references.")

    documents = []
    seen = set()
    for index, reference in enumerate(references, 1):
        if not isinstance(reference, dict) or any(
            not isinstance(reference.get(field), str)
            or not reference[field] or reference[field].strip() != reference[field]
            for field in ("doc_no", "rev", "sheet")
        ) or len(reference["doc_no"]) > 8:
            raise WrapperError(f"Reference {index} has an invalid doc_no, rev or sheet.")
        identity = reference["doc_no"], reference["rev"], reference["sheet"]
        if identity not in seen:
            seen.add(identity)
            documents.append({"doc_no": identity[0], "rev": identity[1], "sheet": identity[2]})

    try:
        with tempfile.TemporaryDirectory(prefix=".reference-download-", dir=output) as directory:
            document_file = Path(directory) / "documents.json"
            document_file.write_text(json.dumps(documents, indent=2) + "\n", encoding="utf-8")
            print(f"Found {len(documents)} unique reference(s); starting tc-hks.", flush=True)
            return run_downloader(document_file, credentials, output / "references")
    except OSError as exc:
        raise WrapperError("Cannot create or clean up the temporary reference download input.") from exc


def git(*args, capture=False):
    try:
        result = subprocess.run(
            ["git", "-C", str(DOWNLOADER), *args],
            check=True, text=True, stdout=subprocess.PIPE if capture else None,
        )
    except FileNotFoundError as exc:
        raise WrapperError("Git was not found. Install Git and add it to PATH.") from exc
    except subprocess.CalledProcessError as exc:
        raise WrapperError(f"Downloader Git command failed: {' '.join(args)}.") from exc
    return result.stdout.strip() if capture else None


def update_downloader():
    if not (DOWNLOADER / ".git").exists():
        raise WrapperError("The tc-hks submodule is not initialized. Run: git submodule update --init tc-hks")
    if git("status", "--porcelain", "--untracked-files=no", capture=True):
        raise WrapperError("The tc-hks submodule has tracked changes; resolve them before updating.")
    branch = git("branch", "--show-current", capture=True)
    if branch and branch != "main":
        raise WrapperError("The tc-hks submodule must be on main or detached at its recorded commit.")
    git("fetch", "origin", "main")
    fetched = git("rev-parse", "FETCH_HEAD", capture=True)
    if not branch:
        git("checkout", "main")
    git("merge", "--ff-only", "FETCH_HEAD")
    if git("rev-parse", "HEAD", capture=True) != fetched:
        raise WrapperError("The tc-hks main branch is ahead of the fetched remote main; resolve it before running.")


def main():
    parser = argparse.ArgumentParser(description="Download Teamcenter documents named in a Jira ticket.")
    parser.add_argument("key", help="Jira issue key, for example PROJECT-123")
    parser.add_argument("--output", type=Path, default=ROOT / "download",
                        help="Parent directory for the ticket folder (default: download beside the script)")
    parser.add_argument("-r", "--references", action="store_true",
                        help="Find references in each downloaded Target after tc-hks completes")
    parser.add_argument("--tc-credentials", type=Path, default=ROOT / "private.tc_cred.json",
                        help="Teamcenter credentials file (default: private.tc_cred.json beside the script)")
    args = parser.parse_args()
    key = args.key.upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[0-9]+", key):
        raise WrapperError("The Jira key must have the form PROJECT-123.")

    if extractor is None:
        raise WrapperError("The jira-tc-extractor submodule is not initialized. Run: git submodule update --init jira-tc-extractor")
    try:
        with tempfile.TemporaryDirectory(prefix="jira-tc-extractor-") as directory:
            try:
                extractor.extract_issue(key, Path(directory), Path("private.jira.json"))
            except extractor.ExtractorError as exc:
                raise WrapperError(str(exc)) from exc
            try:
                result = json.loads((Path(directory) / "document.json").read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise WrapperError("Cannot read jira-tc-extractor document.json.") from exc
    except OSError as exc:
        raise WrapperError("Cannot create or clean up the temporary extractor output.") from exc
    if not isinstance(result, dict):
        raise WrapperError("jira-tc-extractor document.json has an invalid structure.")
    documents = result.get("documents")
    metadata_documents = result.get("metadata_documents")
    if (not isinstance(documents, list) or not documents or not isinstance(metadata_documents, list)
            or any(not isinstance(document, dict) or any(
                not isinstance(document.get(field), str) or not document[field]
                for field in ("doc_no", "rev", "sheet")
            ) for document in documents)
            or any(not isinstance(document, dict) or any(
                not isinstance(document.get(field), str) or not document[field]
                for field in ("doc_no", "rev", "purpose", "full_document_name")
            ) or document["purpose"] not in ("Target", "VR", "CR") for document in metadata_documents)):
        raise WrapperError("jira-tc-extractor document.json has an invalid structure.")
    metadata = create_metadata(key, metadata_documents)
    update_downloader()
    output = args.output.resolve() / key
    try:
        output.mkdir(parents=True, exist_ok=True)
        document_file = output / "document.json"
        document_file.write_text(json.dumps(documents, indent=2) + "\n", encoding="utf-8")
        (output / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise WrapperError("Cannot create the ticket folder or write document.json and metadata.json.") from exc
    print(f"Found {len(documents)} unique document(s); starting tc-hks.", flush=True)
    result = run_downloader(document_file, args.tc_credentials, output)
    if args.references:
        reference_result = run_reference_finder(output)
        if reference_result != 0:
            return reference_result
        reference_result = download_references(output, args.tc_credentials)
        if reference_result != 0:
            return reference_result
    return result


if __name__ == "__main__":
    try:
        sys.exit(main())
    except WrapperError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
