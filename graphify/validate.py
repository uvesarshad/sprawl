# validate extraction JSON against the graphify schema before graph assembly
from __future__ import annotations

import re

VALID_FILE_TYPES = {"code", "document", "paper", "image", "rationale", "concept"}
VALID_CONFIDENCES = {"EXTRACTED", "INFERRED", "AMBIGUOUS"}
REQUIRED_NODE_FIELDS = {"id", "label", "file_type", "source_file"}
REQUIRED_EDGE_FIELDS = {"source", "target", "relation", "confidence", "source_file"}
# Precomputed layout coordinates (graphify/layout.py). Optional and additive:
# a node without them is valid, but a node that carries them must carry both as
# finite numbers — half a position is not a position, and NaN/Infinity are not
# JSON a browser can parse.
OPTIONAL_POSITION_FIELDS = ("x", "y")
# Deterministic excavation attrs (graphify/excavate.py, PRD M2.2 pre-pass).
# Optional and additive exactly like x/y, but — unlike x/y — mutually
# independent: a node may carry a `summary` derived from the file alone with no
# git history behind it, or churn/scar for a file that has since been deleted
# and can no longer be summarised. So each is validated on its own, and none
# implies another.
#   churn_score - float in [0, 1], commit frequency x recency decay
#   scar_count  - non-negative int, fix/revert/hotfix-classified commits
#   summary     - non-empty single-line string
OPTIONAL_EXCAVATION_FIELDS = ("churn_score", "scar_count", "summary")
MAX_SUMMARY_LEN = 256

# LLM-distilled intent attrs (graphify/distill.py, PRD M2.2 IntentRecord).
# Optional, additive and mutually independent for the same reason the
# excavation fields are: a node may carry `generated_by`/`summary_version`
# provenance from a deterministic pass with no `why` behind it, and a node with
# a `why` may have produced no scars at all. Each is validated on its own.
#   why                 - non-empty single-line string, <= MAX_INTENT_TEXT_LEN
#   scars               - list of {desc, commit, pr?, date?, confidence?}
#   gotchas             - list of non-empty strings
#   deprecated          - {"is": bool, "replacement": str|None, "since": str|None}
#   generated_by        - one of VALID_GENERATED_BY
#   summary_version     - positive int
#   source_confidence   - EXTRACTED | INFERRED
#   excavated_at_commit - lowercase hex sha, 7-40 chars
OPTIONAL_INTENT_FIELDS = (
    "why",
    "scars",
    "gotchas",
    "deprecated",
    "generated_by",
    "summary_version",
    "source_confidence",
    "excavated_at_commit",
)
# Same 256-char ceiling security.sanitize_label enforces. Every intent string is
# bounded below it by distill.py's own semantic caps; validating against the
# sanitiser's ceiling keeps this file independent of those tuning constants.
MAX_INTENT_TEXT_LEN = 256
MAX_SCARS_LEN = 8
MAX_GOTCHAS_LEN = 6

# Drift-analysis attr (graphify/drift.py, PRD M4). One optional object, same
# additive contract as everything above it: a graph on which drift analysis has
# never run carries no 'drift' key at all.
#   drift.status              - one of VALID_DRIFT_STATUS
#   drift.reason              - optional bounded single-line string
#   drift.changed_lines       - optional non-negative int
#   drift.excavated_at_commit - optional lowercase hex sha (the anchor it drifted from)
#   drift.checked_at_commit   - optional lowercase hex sha (what it was compared against)
#   drift.replacement_missing - optional, only ever True
OPTIONAL_DRIFT_FIELDS = ("drift",)
# Kept in sync with drift.VALID_DRIFT_STATUS. Spelt out rather than imported for
# the same reason VALID_GENERATED_BY is: validate.py must stay dependency-free.
VALID_DRIFT_STATUS = {"possible", "stale", "replacement-missing"}
# Kept in sync with distill.VALID_GENERATED_BY / VALID_SOURCE_CONFIDENCE. Spelt
# out rather than imported so validate.py stays dependency-free — it is imported
# by the extraction path, which must not pull in the LLM-facing module.
VALID_GENERATED_BY = {
    "excavation-llm",
    "excavation-deterministic",
    "hand-doc",
    "captured",
}
VALID_SOURCE_CONFIDENCE = {"EXTRACTED", "INFERRED"}
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _intent_text_errors(i: int, node_id, field_name: str, value: object) -> list[str]:
    """Shared shape check for a single-line, bounded, model-authored string."""
    if not isinstance(value, str):
        return [f"Node {i} (id={node_id!r}) has non-string '{field_name}' {value!r}"]
    if not value.strip():
        return [
            f"Node {i} (id={node_id!r}) has an empty '{field_name}' - omit the "
            f"field instead of writing a blank one"
        ]
    if len(value) > MAX_INTENT_TEXT_LEN:
        return [
            f"Node {i} (id={node_id!r}) has an over-long '{field_name}' "
            f"({len(value)} chars, max {MAX_INTENT_TEXT_LEN})"
        ]
    return []


def _intent_errors(i: int, node: dict) -> list[str]:
    """Validate the optional LLM-distilled intent attrs on one node.

    Absent is always valid. Present but malformed is an error, for the same
    reason the excavation fields are checked: these travel into the WebGL
    exporter's embedded JSON and its info panel, so a wrong *shape* here (a
    scar that is a bare string, a `deprecated` that is a list) becomes a
    TypeError in a browser rather than a caught exception in Python.

    Note this is a schema check, not a truth check: whether a `scars[].commit`
    is a sha that exists in the repository is enforced upstream by
    ``distill._apply_citation_filter``, which drops uncited claims outright.
    What is checked here is that the sha is *shaped* like one, so a node cannot
    carry ``"commit": "the third one"`` into a citation UI.
    """
    errors: list[str] = []
    node_id = node.get("id", "?")

    if "why" in node:
        errors.extend(_intent_text_errors(i, node_id, "why", node["why"]))

    if "scars" in node:
        value = node["scars"]
        if not isinstance(value, list):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-list 'scars' {value!r} - must be a list"
            )
        elif len(value) > MAX_SCARS_LEN:
            errors.append(
                f"Node {i} (id={node_id!r}) has {len(value)} 'scars' (max {MAX_SCARS_LEN})"
            )
        else:
            for j, scar in enumerate(value):
                if not isinstance(scar, dict):
                    errors.append(f"Node {i} (id={node_id!r}) scar {j} must be an object")
                    continue
                if "desc" not in scar:
                    errors.append(f"Node {i} (id={node_id!r}) scar {j} missing required 'desc'")
                else:
                    errors.extend(_intent_text_errors(i, node_id, f"scars[{j}].desc", scar["desc"]))
                sha = scar.get("commit")
                if not isinstance(sha, str) or not _SHA_RE.match(sha):
                    errors.append(
                        f"Node {i} (id={node_id!r}) scar {j} has invalid 'commit' {sha!r} "
                        f"- must be a lowercase hex sha (7-40 chars)"
                    )
                pr = scar.get("pr")
                if pr is not None and (isinstance(pr, bool) or not isinstance(pr, int) or pr <= 0):
                    errors.append(
                        f"Node {i} (id={node_id!r}) scar {j} has invalid 'pr' {pr!r} "
                        f"- must be a positive integer or null"
                    )
                date = scar.get("date")
                if date is not None and not isinstance(date, str):
                    errors.append(
                        f"Node {i} (id={node_id!r}) scar {j} has non-string 'date' {date!r}"
                    )
                confidence = scar.get("confidence")
                if confidence is not None and confidence not in VALID_SOURCE_CONFIDENCE:
                    errors.append(
                        f"Node {i} (id={node_id!r}) scar {j} has invalid 'confidence' "
                        f"{confidence!r} - must be one of {sorted(VALID_SOURCE_CONFIDENCE)}"
                    )

    if "gotchas" in node:
        value = node["gotchas"]
        if not isinstance(value, list):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-list 'gotchas' {value!r} - must be a list"
            )
        elif len(value) > MAX_GOTCHAS_LEN:
            errors.append(
                f"Node {i} (id={node_id!r}) has {len(value)} 'gotchas' (max {MAX_GOTCHAS_LEN})"
            )
        else:
            for j, gotcha in enumerate(value):
                errors.extend(_intent_text_errors(i, node_id, f"gotchas[{j}]", gotcha))

    if "deprecated" in node:
        value = node["deprecated"]
        if not isinstance(value, dict):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-object 'deprecated' {value!r}"
            )
        else:
            flag = value.get("is")
            if not isinstance(flag, bool):
                errors.append(
                    f"Node {i} (id={node_id!r}) has 'deprecated.is' {flag!r} - must be a boolean"
                )
            for key, cap in (("replacement", MAX_INTENT_TEXT_LEN), ("since", MAX_INTENT_TEXT_LEN)):
                sub = value.get(key)
                if sub is None:
                    continue
                if not isinstance(sub, str):
                    errors.append(
                        f"Node {i} (id={node_id!r}) has non-string 'deprecated.{key}' {sub!r}"
                    )
                elif len(sub) > cap:
                    errors.append(
                        f"Node {i} (id={node_id!r}) has an over-long 'deprecated.{key}' "
                        f"({len(sub)} chars, max {cap})"
                    )

    if "generated_by" in node:
        value = node["generated_by"]
        if value not in VALID_GENERATED_BY:
            errors.append(
                f"Node {i} (id={node_id!r}) has invalid 'generated_by' {value!r} "
                f"- must be one of {sorted(VALID_GENERATED_BY)}"
            )

    if "summary_version" in node:
        value = node["summary_version"]
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-integer 'summary_version' {value!r}"
            )
        elif value < 1:
            errors.append(
                f"Node {i} (id={node_id!r}) has non-positive 'summary_version' {value!r}"
            )

    if "source_confidence" in node:
        value = node["source_confidence"]
        if value not in VALID_SOURCE_CONFIDENCE:
            errors.append(
                f"Node {i} (id={node_id!r}) has invalid 'source_confidence' {value!r} "
                f"- must be one of {sorted(VALID_SOURCE_CONFIDENCE)}"
            )

    if "excavated_at_commit" in node:
        value = node["excavated_at_commit"]
        if not isinstance(value, str) or not _SHA_RE.match(value):
            errors.append(
                f"Node {i} (id={node_id!r}) has invalid 'excavated_at_commit' {value!r} "
                f"- must be a lowercase hex sha (7-40 chars)"
            )

    return errors


def _drift_errors(i: int, node: dict) -> list[str]:
    """Validate the optional drift-analysis attr on one node.

    Absent is always valid. Present but malformed is an error for the same
    reason the intent fields are checked: ``drift`` reaches ``GRAPH_REPORT.md``
    and the WebGL exporter's embedded JSON, and a wrong shape there is a
    browser TypeError rather than a caught Python exception.
    """
    if "drift" not in node:
        return []
    errors: list[str] = []
    node_id = node.get("id", "?")
    value = node["drift"]
    if not isinstance(value, dict):
        return [f"Node {i} (id={node_id!r}) has non-object 'drift' {value!r}"]

    status = value.get("status")
    if status not in VALID_DRIFT_STATUS:
        errors.append(
            f"Node {i} (id={node_id!r}) has invalid 'drift.status' {status!r} "
            f"- must be one of {sorted(VALID_DRIFT_STATUS)}"
        )

    reason = value.get("reason")
    if reason is not None:
        errors.extend(_intent_text_errors(i, node_id, "drift.reason", reason))

    changed = value.get("changed_lines")
    if changed is not None:
        if isinstance(changed, bool) or not isinstance(changed, int):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-integer 'drift.changed_lines' {changed!r}"
            )
        elif changed < 0:
            errors.append(
                f"Node {i} (id={node_id!r}) has negative 'drift.changed_lines' {changed!r}"
            )

    for key in ("excavated_at_commit", "checked_at_commit"):
        sha = value.get(key)
        if sha is None:
            continue
        if not isinstance(sha, str) or not _SHA_RE.match(sha):
            errors.append(
                f"Node {i} (id={node_id!r}) has invalid 'drift.{key}' {sha!r} "
                f"- must be a lowercase hex sha (7-40 chars)"
            )

    missing = value.get("replacement_missing")
    if missing is not None and not isinstance(missing, bool):
        errors.append(
            f"Node {i} (id={node_id!r}) has non-boolean 'drift.replacement_missing' {missing!r}"
        )

    return errors


def _excavation_errors(i: int, node: dict) -> list[str]:
    """Validate the optional excavation attrs on one node.

    Absent is always valid — that is the whole additive contract. Present but
    unusable is an error rather than a silent drop, because these fields reach
    the WebGL exporter's heat overlay (a NaN churn_score would serialise as bare
    `NaN` and break every JSON parser in a browser) and the node info panel.
    """
    errors: list[str] = []
    node_id = node.get("id", "?")

    if "churn_score" in node:
        value = node["churn_score"]
        # bool is an int subclass; True is not a score.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-numeric 'churn_score' "
                f"{value!r} - must be a number in [0, 1]"
            )
        elif value != value or value in (float("inf"), float("-inf")):
            errors.append(f"Node {i} (id={node_id!r}) has non-finite 'churn_score' {value!r}")
        elif not (0.0 <= float(value) <= 1.0):
            errors.append(
                f"Node {i} (id={node_id!r}) has out-of-range 'churn_score' "
                f"{value!r} - must be in [0, 1]"
            )

    if "scar_count" in node:
        value = node["scar_count"]
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-integer 'scar_count' "
                f"{value!r} - must be a non-negative integer"
            )
        elif value < 0:
            errors.append(
                f"Node {i} (id={node_id!r}) has negative 'scar_count' {value!r}"
            )

    if "summary" in node:
        value = node["summary"]
        if not isinstance(value, str):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-string 'summary' {value!r}"
            )
        elif not value.strip():
            errors.append(
                f"Node {i} (id={node_id!r}) has an empty 'summary' - omit the "
                f"field instead of writing a blank one"
            )
        elif len(value) > MAX_SUMMARY_LEN:
            errors.append(
                f"Node {i} (id={node_id!r}) has an over-long 'summary' "
                f"({len(value)} chars, max {MAX_SUMMARY_LEN})"
            )
    return errors


def _position_errors(i: int, node: dict) -> list[str]:
    """Validate the optional x/y layout coordinates on one node."""
    present = [f for f in OPTIONAL_POSITION_FIELDS if f in node]
    if not present:
        return []
    node_id = node.get("id", "?")
    if len(present) != len(OPTIONAL_POSITION_FIELDS):
        missing = [f for f in OPTIONAL_POSITION_FIELDS if f not in node]
        return [
            f"Node {i} (id={node_id!r}) has layout field(s) {present} without "
            f"{missing} - x and y must be given together"
        ]
    errors: list[str] = []
    for field in OPTIONAL_POSITION_FIELDS:
        value = node[field]
        # bool is an int subclass; True is not a coordinate.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-numeric '{field}' "
                f"{value!r} - layout coordinates must be numbers"
            )
        elif value != value or value in (float("inf"), float("-inf")):
            errors.append(
                f"Node {i} (id={node_id!r}) has non-finite '{field}' {value!r}"
            )
    return errors


def validate_extraction(data: dict) -> list[str]:
    """
    Validate an extraction JSON dict against the graphify schema.
    Returns a list of error strings - empty list means valid.
    """
    if not isinstance(data, dict):
        return ["Extraction must be a JSON object"]

    errors: list[str] = []

    # Collected during the node pass so the edge pass can reuse it. Only
    # hashable ids land here; a non-hashable id (e.g. a list emitted by a
    # malformed LLM extraction) is reported as an error rather than crashing
    # the validator on set construction.
    node_ids: set = set()

    # Nodes
    if "nodes" not in data:
        errors.append("Missing required key 'nodes'")
    elif not isinstance(data["nodes"], list):
        errors.append("'nodes' must be a list")
    else:
        for i, node in enumerate(data["nodes"]):
            if not isinstance(node, dict):
                errors.append(f"Node {i} must be an object")
                continue
            for field in REQUIRED_NODE_FIELDS:
                if field not in node:
                    errors.append(f"Node {i} (id={node.get('id', '?')!r}) missing required field '{field}'")
            if "id" in node:
                try:
                    hash(node["id"])
                except TypeError:
                    errors.append(
                        f"Node {i} has non-hashable id {node['id']!r} - id must be a string"
                    )
                else:
                    node_ids.add(node["id"])
            if "file_type" in node and node["file_type"] not in VALID_FILE_TYPES:
                errors.append(
                    f"Node {i} (id={node.get('id', '?')!r}) has invalid file_type "
                    f"'{node['file_type']}' - must be one of {sorted(VALID_FILE_TYPES)}"
                )
            errors.extend(_position_errors(i, node))
            errors.extend(_excavation_errors(i, node))
            errors.extend(_intent_errors(i, node))
            errors.extend(_drift_errors(i, node))

    # Edges - accept "links" (NetworkX <= 3.1) as fallback for "edges"
    edge_list = data.get("edges") if "edges" in data else data.get("links")
    if edge_list is None:
        errors.append("Missing required key 'edges'")
    elif not isinstance(edge_list, list):
        errors.append("'edges' must be a list")
    else:
        for i, edge in enumerate(edge_list):
            if not isinstance(edge, dict):
                errors.append(f"Edge {i} must be an object")
                continue
            for field in REQUIRED_EDGE_FIELDS:
                if field not in edge:
                    errors.append(f"Edge {i} missing required field '{field}'")
            if "confidence" in edge and edge["confidence"] not in VALID_CONFIDENCES:
                errors.append(
                    f"Edge {i} has invalid confidence '{edge['confidence']}' "
                    f"- must be one of {sorted(VALID_CONFIDENCES)}"
                )
            for endpoint in ("source", "target"):
                if endpoint not in edge:
                    continue
                val = edge[endpoint]
                try:
                    unmatched = bool(node_ids) and val not in node_ids
                except TypeError:
                    errors.append(
                        f"Edge {i} {endpoint} {val!r} is non-hashable - must be a string"
                    )
                    continue
                if unmatched:
                    errors.append(f"Edge {i} {endpoint} '{val}' does not match any node id")

    return errors


def assert_valid(data: dict) -> None:
    """Raise ValueError with all errors if extraction is invalid."""
    errors = validate_extraction(data)
    if errors:
        msg = f"Extraction JSON has {len(errors)} error(s):\n" + "\n".join(f"  • {e}" for e in errors)
        raise ValueError(msg)
