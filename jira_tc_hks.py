import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parent
DOWNLOADER = ROOT / "tc-hks"
REFERENCE_FINDER = ROOT / "reference-finder" / "reference-finder.mjs"
FILENAME = re.compile(
    r"(?<![A-Za-z0-9_])NOTE[-_](?P<type>[A-Za-z]{3,4})[-_]"
    r"(?P<number>[0-9]+)[-_](?P<sheet>[0-9]+)[-_](?P<revision>[0-9]+)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
BLOCKS = {"paragraph", "heading", "codeBlock", "blockquote", "listItem", "tableCell", "tableHeader"}


class WrapperError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def description_text(value):
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        raise WrapperError("Jira returned a missing or unsupported description.")

    def render(node):
        if not isinstance(node, dict):
            raise WrapperError("Jira returned an invalid description node.")
        node_type = node.get("type")
        if node_type == "text":
            text = node.get("text")
            if not isinstance(text, str):
                raise WrapperError("Jira returned an invalid description text node.")
            return text
        if node_type == "hardBreak":
            return "\n"
        content = node.get("content", [])
        if not isinstance(content, list):
            raise WrapperError("Jira returned invalid description content.")
        result = "".join(render(child) for child in content)
        return result + "\n" if node_type in BLOCKS else result

    return render(value)


def document_matches(description):
    matches = []
    for match in FILENAME.finditer(description_text(description)):
        number, revision = match.group("number", "revision")
        if len(number) > 8 or len(revision) > 3:
            raise WrapperError("A NOTE filename has a document number longer than eight digits or a revision longer than three digits.")
        matches.append((match, number, revision.zfill(3)))
    if not matches:
        raise WrapperError("No matching NOTE filenames were found in the Jira description.")
    return matches


def documents_from_matches(matches):
    documents = []
    seen = set()
    for match, number, revision in matches:
        identity = (number, revision, match.group("sheet"))
        if identity not in seen:
            seen.add(identity)
            documents.append({"doc_no": number, "rev": revision, "sheet": identity[2]})
    return documents


def extract_documents(description):
    return documents_from_matches(document_matches(description))


def create_metadata(key, matches):
    documents = []
    seen = set()
    for match, number, revision in matches:
        if match.group("type").upper() == "WPRR":
            text = match.string
            start = text.rfind("\n", 0, match.start()) + 1
            end = text.find("\n", match.end())
            line = text[start:end if end != -1 else len(text)].upper()
            purposes = [purpose for purpose in ("VR", "CR") if purpose in line]
        else:
            purposes = ["Target"]
        for purpose in purposes:
            name = match.group(0)
            identity = (name, purpose)
            if identity not in seen:
                seen.add(identity)
                documents.append({
                    "doc_no": number,
                    "rev": revision,
                    "purpose": purpose,
                    "full_document_name": name,
                })
    now = datetime.now(timezone.utc)
    timestamp = now.strftime("%Y%m%d%H%M%S") + f"{now.microsecond // 1000:03d}"
    return {"review_id": re.sub(r"[^A-Za-z0-9]", "", key) + timestamp, "documents": documents}


def normalized_document_name(value):
    match = FILENAME.fullmatch(value)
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
            filename_match = FILENAME.match(path.name)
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


def fetch_description(key):
    try:
        credentials = json.loads((ROOT / "private.jira.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise WrapperError("Cannot read private.jira.json. Check the file and its JSON syntax.") from exc
    if not isinstance(credentials, dict) or any(
        not isinstance(credentials.get(field), str) or not credentials[field].strip()
        for field in ("jira_url", "email", "api_key")
    ):
        raise WrapperError("Jira credentials require jira_url, email and api_key.")
    url = urlsplit(credentials["jira_url"].strip())
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.path not in ("", "/") or url.query or url.fragment):
        raise WrapperError("jira_url must be an HTTPS Jira Cloud site URL without a path or embedded credentials.")
    secret = f'{credentials["email"].strip()}:{credentials["api_key"].strip()}'
    authorization = base64.b64encode(secret.encode("utf-8")).decode("ascii")
    request = Request(
        credentials["jira_url"].strip().rstrip("/") + "/rest/api/3/issue/"
        + quote(key, safe="") + "?fields=description",
        headers={"Authorization": "Basic " + authorization, "Accept": "application/json"},
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=60) as response:
            issue = json.load(response)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        raise WrapperError(f"Jira returned HTTP {status}; check the ticket key, credentials and access.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise WrapperError("Cannot reach Jira securely; check your network and trusted certificates.") from exc
    except (ValueError, UnicodeError) as exc:
        raise WrapperError("Jira returned an invalid JSON response.") from exc
    if not isinstance(issue, dict) or not isinstance(issue.get("fields"), dict):
        raise WrapperError("Jira returned an invalid issue response.")
    return issue["fields"].get("description")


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

    description = fetch_description(key)
    matches = document_matches(description)
    documents = documents_from_matches(matches)
    metadata = create_metadata(key, matches)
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
