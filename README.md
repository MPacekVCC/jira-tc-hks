# Jira Teamcenter downloader

The wrapper uses jira-tc-extractor to read a Jira ticket description and sends
its NOTE document numbers and revisions to tc-hks. It requires Windows, Python,
Git, Node.js, Microsoft Edge, Jira access, and Teamcenter access.

## Setup

1. Initialize the extractor and downloader:
   `git submodule update --init jira-tc-extractor tc-hks`.
2. Install Playwright in the `tc-hks` directory as described in its README.
3. To use optional reference processing, place the
   `MPacekVCC/reference-finder` checkout in `reference-finder` beside the
   wrapper, at commit `84cf08c` or newer with sheet support, with its Extractor
   checkout at `reference-finder\Extractor`.
   reference-finder requires Node.js 22.18 or newer. Its current repository
   does not include an Extractor gitlink, so initialize that checkout
   separately, then install its pinned dependencies from that directory:

   ```powershell
   Push-Location .\reference-finder\Extractor
   npm ci --omit=optional --ignore-scripts --no-audit --no-fund --cache ".\.npm-cache"
   Pop-Location
   ```
4. Place the Jira Cloud credentials in `private.jira.json` in the current
   working directory. Use `jira-tc-extractor\credentials.example.json` as a
   template. The file contains a plaintext token and must be kept private.
   The copy in the wrapper repository root is ignored by Git; protect and
   exclude copies stored elsewhere.
5. Place the separate Teamcenter credentials in `private.tc_cred.json` beside
   the wrapper, using the format described in the tc-hks README. The file
   contains a plaintext password, is ignored by Git, and must be kept private.

## Run

```powershell
python .\jira_tc_hks.py PROJECT-123 --output "C:\My Downloads"
```

`--output` is optional and defaults to `download` beside the wrapper. The
ticket key becomes the output folder name. If the output folder is inside this
repository, ensure Git ignores it. The folder contains `document.json`,
`metadata.json`, the downloaded files, and the tc-hks download summary. The
wrapper replaces both JSON files on each run; tc-hks does not overwrite existing
downloads. The extractor first writes a combined `document.json` in a temporary
directory; the wrapper adds the review ID and writes the two files in the ticket
folder before starting tc-hks.

Add `-r` or `--references` to find and download references after tc-hks completes:

```powershell
python .\jira_tc_hks.py PROJECT-123 --references
```

The wrapper finds every `Target` entry in `metadata.json` and matches it to a
downloaded filename through the revision; any later filename suffix is ignored.
Reference-finder outputs are written directly in the ticket folder. For multiple
targets, `references.json` contains their references in target order, including
duplicates. Each successful run replaces the previous `references.json` and
overwrites colliding generated files. A missing or ambiguous file match is
reported as an error. The option requires the local reference-finder and
Extractor checkouts described above.

After extraction, tc-hks downloads each unique reference document, revision and sheet
to the ticket folder's `references` subfolder, using the same credentials.
The wrapper removes the temporary download list afterward; `references.json`
remains unchanged. The reference download has its own summary, does not
overwrite existing downloads, and reports failures with a nonzero exit code.

To supply a different Teamcenter credentials file, add
`--tc-credentials "C:\secure\credentials.json"`. Complete any additional login
prompts in Edge and keep its window active during downloads.

Before each download, the wrapper fetches tc-hks `main` and fast-forwards its
checkout. It stops if tracked changes exist, another branch is checked out,
the network update fails, or the branch cannot be fast-forwarded exactly to
the fetched commit. This runs
the latest available code from the configured submodule remote; updates require
network access. Git records a specific submodule commit in this repository,
even though runs update the checkout.

Filenames must have the form `NOTE-TYPE-DOCUMENT-SHEET-REVISION` using `-` or
`_` separators. TYPE is three or four letters; document number, sheet and
revision are digits. The document number can have at most eight digits, and the
revision at most three; shorter revisions are padded with leading zeros.
Optional suffixes are ignored. Sheet values retain their leading zeros. Duplicate
document, revision and sheet combinations are downloaded once; different sheets
are downloaded separately. The wrapper writes these fields to `document.json`
and the temporary reference download list. Reference-finder must provide a
nonempty `sheet` field for each reference. At least one matching filename is
required.

`metadata.json` contains a `review_id` made from the ticket key without
non-alphanumeric characters followed by the UTC timestamp in
`YYYYMMDDHHMMSSmmm` format, and a `documents` array. Review IDs can collide
when runs occur in the same millisecond or sanitized ticket keys coincide.
Each entry contains `doc_no`,
`rev`, `purpose` and `full_document_name`. The full name retains the original
case and separators through the revision, without optional suffixes.
Non-WPRR documents have purpose `Target`; WPRR documents have purpose `VR`
and/or `CR` when the corresponding text appears on the same line, ignoring
case. Unlabeled WPRR documents are downloaded but omitted from metadata.
Missing categories are allowed. Repeated occurrences of the same name and
purpose produce one metadata entry.

Run the focused tests with `python -m unittest test_jira_tc_hks`.
