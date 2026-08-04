# validate extraction JSON against the graphify schema before graph assembly
from __future__ import annotations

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
