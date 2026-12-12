"""Frozen synthetic context cases over the existing task; no model judge."""
from dataclasses import asdict, dataclass
import json
from .context import assemble
from .document_tools import digest
from .evidence import EvidenceSearch


@dataclass(frozen=True)
class Harness:
    version: str
    pin_required: bool

    @property
    def artifact(self):
        return digest(asdict(self))


# IDs and expected outcomes belong to the evaluator, not a candidate's proposal.
CASES = (("dev/coverage",False,"ready"), ("heldout/coverage",False,"ready"),
         ("heldout/denied",True,"missing_evidence"))


def evaluate(state, sources, harness, *, cases=CASES):
    records = []
    for case_id, deny_primary, expected_status in cases:
        denied_before = set(sources.denied)
        import copy
        backup_before = copy.deepcopy(sources.notes["backup"])
        try:
            if case_id == "heldout/coverage":
                sources.notes["backup"].update(text="Recovery design",revision=2)
            if deny_primary:
                sources.denied.add("primary")
            search = EvidenceSearch(sources).search(state.task,"recovery")
            candidates = search["results"]
            required = [state.event["note_id"]]
            # Fit one result, but not both. Calibrate to actual serialized input.
            empty = assemble(state, [], budget=10000)
            budget = empty["chars"] + max([len(json.dumps(x,sort_keys=True)) for x in candidates] or [0])
            packet = assemble(state,candidates,budget=budget,
                              required_ids=required if harness.pin_required else ())
            selected = packet.get("selected_ids",[])
            accepted = (packet["status"] == expected_status and
                (expected_status != "ready" or "primary" in selected))
            records.append({"case_id":case_id,"family":"access" if deny_primary else "coverage",
                "artifact":harness.artifact,"candidate_ids":search["candidate_ids"],
                "selected_ids":selected,"required_ids":required,"packet_status":packet["status"],
                "accepted":accepted,"expected_status":expected_status,
                "units":"serialized_characters","budget":budget})
        finally:
            sources.denied = denied_before
            sources.notes["backup"] = backup_before
    return {"harness":asdict(harness),"artifact":harness.artifact,"cases":records,
            "task_set":digest(cases),"scorer":"required-evidence-v1",
            "input_digest":digest({"task":state.task,"event":sources.event,
                "notes":sources.notes,"denied":sorted(sources.denied)})}


def diagnose(record):
    required = set(record["required_ids"])
    if record["accepted"]:
        return {"boundary":"none","evidence":record["case_id"]}
    if not required <= set(record["candidate_ids"]):
        return {"boundary":"retrieval_or_access","evidence":record["case_id"]}
    if not required <= set(record["selected_ids"]):
        return {"boundary":"context_selection","evidence":record["case_id"]}
    return {"boundary":"unresolved","evidence":record["case_id"]}


def compare(baseline, candidate):
    left, right = baseline["cases"],candidate["cases"]
    expected_ids = [x[0] for x in CASES]
    matched = (baseline["task_set"] == candidate["task_set"] == digest(CASES)
               and baseline["scorer"] == candidate["scorer"] == "required-evidence-v1"
               and baseline["input_digest"] == candidate["input_digest"]
               and [x["case_id"] for x in left] == [x["case_id"] for x in right] == expected_ids)
    improved = sum(x["accepted"] for x in right) > sum(x["accepted"] for x in left)
    preserved = matched and all(not a["accepted"] or b["accepted"] for a,b in zip(left,right))
    heldout_pass = all(x["accepted"] for x in right if x["case_id"].startswith("heldout/"))
    return {"promote":bool(matched and improved and preserved and heldout_pass),
            "artifact":candidate["artifact"], "baseline_artifact":baseline["artifact"],
            "task_set":candidate["task_set"],"scorer":candidate["scorer"],"input_digest":candidate["input_digest"],
            "baseline_accepted":sum(x["accepted"] for x in left),
            "candidate_accepted":sum(x["accepted"] for x in right)}


def suggest(records):
    """A constrained development diagnosis, not an autonomous code-patching agent."""
    failures = [x for x in records if not x["accepted"]]
    localized = [x for x in failures if diagnose(x)["boundary"] == "context_selection"]
    return {"change":{"pin_required":True} if localized else {},
            "motivating_cases":[x["case_id"] for x in localized],
            "hypothesis":"Preserve required evidence before optional ranking" if localized else "unresolved"}
