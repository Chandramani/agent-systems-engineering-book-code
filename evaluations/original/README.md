# Included historical evidence and execution source

The current meeting review assistant is implemented in src/review_assistant. This
archive is inert reference material for the book's historical studies. It is not
installed as a second runtime and inspection never imports its application code.
No other repository, credentials, model account or network access is required.

Run from the companion source root:

```sh
python scripts/check_evidence_bundle.py --list
python scripts/check_meeting_study.py
python scripts/check_brief_quality.py
python -m zipfile -l evaluations/original/source/injection-and-provider-reference.zip
```

records/ contains the complete original operational and quality reports, manifests,
ledgers and checksum files, including all 240 operational and 50 quality episodes.
The quality task inventory and rubric are also included. Existing chapter extracts
are checked against these records without rewriting either. Original application
names, immutable links, source revisions, scorer identities, costs, failures,
unknown semantic verdicts and held-out limitations remain unchanged.

source/ contains nine exact recorded execution revisions. Every code-artifact hash
in the corresponding original manifest matches the included source. Each ZIP also
contains that revision's source modules, evaluation code/fixtures, project metadata
and original README. These preserve original names and dependency declarations.
They are historical source, not the book package's installation requirements.
Inspect a ZIP with Python's standard-library zipfile module; no checkout is needed.
Extraction does not authorize installing dependencies or running paid commands.

The additional injection-and-provider-reference ZIP records its actual Git revision
and per-file hashes in manifest.json. It supports reading the injection registry,
reader isolation, budget guard and Google action adapter implementations. It is
NOT asserted to be the execution revision of the older injection runs: those
records do not pin every executing file. The first pilot's original metadata pins
selected file hashes; the later records have narrower provenance. Preserve that
limitation. Their unchanged reports and traces are under evaluations/prompt-injection.

The manifest records where files originated and validates local byte consistency.
It is not a signature, independent authentication, fresh semantic scoring or a
model replay. Repeating live runs requires a new explicit protocol, available
providers, dependencies and approved spending; historical commands inside archived
source are not steps in the book tutorial. All required book commands stay offline.

The accompanying LICENSE is the unchanged MIT notice from each included source
revision. It applies to that archived application source; it does not change the
book manuscript's rights or grant a new license for the current teaching package.
