#!/usr/bin/env python3
"""Validate and query an evidence-bound literature graph using only stdlib."""

import argparse
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
PREDICATE_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
SOURCE_KEYS = ("source_id", "paper_id", "document_id")
PARAGRAPH_KEYS = ("paragraph_id", "paragraphId", "paragraphID", "jats_paragraph_id", "jats_id", "pid")
TEXT_KEYS = ("text", "paragraph_text", "raw_text", "content", "body", "paragraph", "markdown")
CLAIM_MODES = {"direct", "secondary_report", "hypothesis", "negative"}
EVIDENCE_STRENGTHS = {"direct", "indirect"}
ALIGNMENT_DECISIONS = {"merged", "kept_separate", "undetermined"}
CONFLICT_KINDS = {"contradiction", "condition_difference", "homonym", "unresolved"}
CHANGE_ACTIONS = {"initial_build", "retained", "added", "removed", "merged", "kept_separate", "conflict_recorded"}
QUERY_TYPES = {"search_nodes", "neighbors", "paths", "find_relations"}


class ToolError(Exception):
    pass


def norm(value):
    """Case-folded matching is for query search only, never quote validation."""
    return " ".join(str(value).split()).casefold()


def quote_norm(value):
    """Whitespace-only normalization preserves the original character case."""
    return " ".join(str(value).split())


def load_json(path):
    source = Path(path)
    try:
        with source.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as exc:
        raise ToolError("Input file not found: %s" % source) from exc
    except UnicodeDecodeError as exc:
        raise ToolError("Input is not valid UTF-8: %s" % source) from exc
    except json.JSONDecodeError as exc:
        raise ToolError("Invalid JSON in %s at line %s column %s: %s" % (source, exc.lineno, exc.colno, exc.msg)) from exc
    except OSError as exc:
        raise ToolError("Cannot read input file %s: %s" % (source, exc)) from exc


def write_json(path, data):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def write_text_lf(path, text):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def scalar_string(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value).strip()
        return text or None
    return None


def discover_source(obj, inherited, default_source):
    if not isinstance(obj, dict):
        return inherited or default_source
    for key in SOURCE_KEYS:
        value = scalar_string(obj.get(key))
        if value:
            return value
    if any(key in obj for key in ("paragraphs", "sections", "items", "children")):
        doi = scalar_string(obj.get("doi"))
        if doi:
            return doi
    return inherited or default_source


def collect_paragraphs(obj, default_source, origin, records, inherited=None, parent_key=None):
    if isinstance(obj, list):
        for item in obj:
            collect_paragraphs(item, default_source, origin, records, inherited, parent_key)
        return
    if not isinstance(obj, dict):
        return

    source_id = discover_source(obj, inherited, default_source)
    text = None
    for key in TEXT_KEYS:
        if isinstance(obj.get(key), str) and obj[key].strip():
            text = obj[key]
            break

    paragraph_id = None
    for key in PARAGRAPH_KEYS:
        paragraph_id = scalar_string(obj.get(key))
        if paragraph_id:
            break
    if not paragraph_id and text is not None and parent_key in {"paragraphs", "items", "segments", "children", "body"}:
        paragraph_id = scalar_string(obj.get("id"))

    if text is not None and paragraph_id:
        records.append({
            "source_id": source_id,
            "paragraph_id": paragraph_id,
            "text": text,
            "origin_file": origin,
        })

    for key, value in obj.items():
        if key in TEXT_KEYS and isinstance(value, str):
            continue
        if key in SOURCE_KEYS or key in PARAGRAPH_KEYS:
            continue
        collect_paragraphs(value, default_source, origin, records, source_id, key)


def material_files(input_dir):
    root = Path(input_dir)
    if not root.is_dir():
        raise ToolError("Input directory not found: %s" % root)
    primary = sorted(root.rglob("primary-material.json"))
    secondary = sorted(root.rglob("secondary-material.json"))
    selected = primary[:1] + secondary[:1]
    warnings = []
    if selected:
        if not primary:
            warnings.append("primary-material.json was not found; the indexed corpus may be incomplete.")
        if not secondary:
            warnings.append("secondary-material.json was not found; the indexed corpus may be incomplete.")
        return selected, warnings
    aggregate = sorted(root.rglob("material.json"))
    if aggregate:
        warnings.append("Using material.json because separate primary/secondary files were unavailable; verify independent source IDs.")
        return aggregate[:1], warnings
    raise ToolError("No primary-material.json, secondary-material.json, or material.json found under %s" % root)


def command_index(args):
    files, warnings = material_files(args.input_dir)
    records = []
    materials = []
    failed_materials = []
    for path in files:
        origin = path.name
        before_count = len(records)
        try:
            data = load_json(path)
            default_source = "primary" if path.name.startswith("primary-") else "secondary" if path.name.startswith("secondary-") else "material"
            collect_paragraphs(data, default_source, origin, records)
            materials.append({"file": origin, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
            if len(records) == before_count:
                warnings.append("No indexable paragraphs were recovered from %s; preserve this source as unavailable or partial." % origin)
        except (ToolError, OSError) as exc:
            message = str(exc)
            failed_materials.append({"file": origin, "error": message})
            materials.append({"file": origin, "error": message})
            warnings.append("Could not index %s; other readable papers were retained. Error: %s" % (origin, message))

    paragraphs = []
    seen = set()
    errors = []
    locations = {}
    for record in records:
        key = (record["source_id"], record["paragraph_id"])
        fingerprint = key + (quote_norm(record["text"]),)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        if key in locations and quote_norm(locations[key]["text"]) != quote_norm(record["text"]):
            errors.append("Conflicting text for %s paragraph %s across indexed inputs." % key)
            continue
        locations[key] = record
        paragraphs.append(record)

    if not paragraphs:
        errors.append("No paragraphs with both a paragraph ID and text were recovered; inspect original materials manually.")
    sources = sorted({record["source_id"] for record in paragraphs})
    if len(sources) < 2:
        warnings.append("Fewer than two independent source IDs were recovered; the two-paper task cannot be marked complete without a documented resolution.")

    incomplete = len(files) < 2 or bool(failed_materials) or len(sources) < 2 or not paragraphs
    result = {
        "schema_version": "1.0",
        "paragraphs": paragraphs,
        "materials": materials,
        "source_ids": sources,
        "paragraph_count": len(paragraphs),
        "expected_independent_sources": 2,
        "incomplete": incomplete,
        "failed_materials": failed_materials,
        "warnings": warnings,
        "errors": errors,
    }
    write_json(args.output, result)
    summary = {"output": str(args.output), "paragraph_count": len(paragraphs), "source_ids": sources, "incomplete": incomplete, "warnings": len(warnings), "errors": len(errors)}
    print(json.dumps(summary, ensure_ascii=False))
    return 2 if errors else 0


def md_cell(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    return " ".join(value.split()).replace("|", "\\|")


def evidence_label(items, include_quote=True):
    rendered = []
    for item in items:
        base = "%s:%s" % (item.get("source_id", "?"), item.get("paragraph_id", "?"))
        if include_quote:
            base += " \"%s\"" % item.get("quote", "")
        rendered.append(base)
    return "; ".join(rendered)


def query_subgraph(graph, node_ids, edge_ids):
    node_set = set(node_ids)
    edge_set = set(edge_ids)
    return {
        "nodes": [node for node in graph["nodes"] if node["id"] in node_set],
        "edges": [edge for edge in graph["edges"] if edge["id"] in edge_set],
    }


def edge_has_source(edge, source_id):
    return not source_id or any(item.get("source_id") == source_id for item in edge["evidence"])


def resolve_node(graph, anchor):
    exact = [node for node in graph["nodes"] if node["id"] == anchor]
    if exact:
        return exact, None
    target = norm(anchor)
    exact_surface = [node for node in graph["nodes"] if target in {norm(node["label"])} | {norm(alias) for alias in node["aliases"]}]
    if exact_surface:
        return exact_surface, None
    partial = [node for node in graph["nodes"] if any(target in norm(surface) for surface in [node["label"]] + node["aliases"])]
    return partial, None


def base_query_result(query):
    return {
        "id": query["id"],
        "question": query["question"],
        "type": query["type"],
        "executed": True,
        "status": "no_result",
        "matches": [],
        "subgraph": {"nodes": [], "edges": []},
        "uncertainty": None,
    }


def unresolved_anchor(result, candidates, role):
    if candidates:
        result["status"] = "ambiguous"
        result["matches"] = [node["id"] for node in candidates]
        result["subgraph"] = query_subgraph({"nodes": candidates, "edges": []}, [node["id"] for node in candidates], [])
        result["uncertainty"] = "The %s anchor matches multiple nodes; adjudicate them in source context." % role
    else:
        result["uncertainty"] = "The %s anchor was not found. This is not evidence of scientific absence." % role
    return result


def execute_query(graph, query):
    result = base_query_result(query)
    kind = query["type"]

    if kind == "search_nodes":
        target = norm(query["text"])
        source_id = query.get("source_id")
        node_type = query.get("node_type")
        nodes = []
        for node in graph["nodes"]:
            surfaces = [node["id"], node["label"]] + node["aliases"]
            if not any(target in norm(surface) for surface in surfaces):
                continue
            if node_type and node["type"] != node_type:
                continue
            if source_id and not any(item["source_id"] == source_id for item in node["evidence"]):
                continue
            nodes.append(node)
        result["matches"] = [node["id"] for node in nodes]
        result["subgraph"] = query_subgraph(graph, result["matches"], [])
        if nodes:
            result["status"] = "answered"
        else:
            result["uncertainty"] = "No node matched the requested filters; absence from the graph is not proof of absence from the literature."
        return result

    if kind == "neighbors":
        candidates, _ = resolve_node(graph, query["node"])
        if len(candidates) != 1:
            return unresolved_anchor(result, candidates, "neighbor")
        anchor = candidates[0]["id"]
        direction = query.get("direction", "both")
        predicate = query.get("predicate")
        source_id = query.get("source_id")
        edges = []
        for edge in graph["edges"]:
            direction_ok = ((direction in {"out", "both"} and edge["subject"] == anchor) or
                            (direction in {"in", "both"} and edge["object"] == anchor))
            if not direction_ok:
                continue
            if predicate and edge["predicate"] != predicate:
                continue
            if not edge_has_source(edge, source_id):
                continue
            edges.append(edge)
        node_ids = {anchor}
        for edge in edges:
            node_ids.update((edge["subject"], edge["object"]))
        result["matches"] = [edge["id"] for edge in edges]
        result["subgraph"] = query_subgraph(graph, node_ids, result["matches"])
        if edges:
            result["status"] = "answered"
        else:
            result["uncertainty"] = "No asserted neighbor matched the filters; this is not a negative finding about the papers."
        return result

    if kind == "find_relations":
        predicate = query.get("predicate")
        source_id = query.get("source_id")
        claim_mode = query.get("claim_mode")
        target = norm(query["text"]) if query.get("text") is not None else None
        labels = {node["id"]: node["label"] for node in graph["nodes"]}
        edges = []
        for edge in graph["edges"]:
            if predicate and edge["predicate"] != predicate:
                continue
            if claim_mode and edge["claim_mode"] != claim_mode:
                continue
            if not edge_has_source(edge, source_id):
                continue
            haystack = [edge["id"], edge["subject"], edge["object"], edge["predicate"], edge["conditions"], labels.get(edge["subject"], ""), labels.get(edge["object"], "")]
            if target and not any(target in norm(value) for value in haystack):
                continue
            edges.append(edge)
        node_ids = set()
        for edge in edges:
            node_ids.update((edge["subject"], edge["object"]))
        result["matches"] = [edge["id"] for edge in edges]
        result["subgraph"] = query_subgraph(graph, node_ids, result["matches"])
        if edges:
            result["status"] = "answered"
        else:
            result["uncertainty"] = "No relation matched the requested filters; no scientific absence is inferred."
        return result

    if kind == "paths":
        from_candidates, _ = resolve_node(graph, query["from"])
        if len(from_candidates) != 1:
            return unresolved_anchor(result, from_candidates, "path-start")
        to_candidates, _ = resolve_node(graph, query["to"])
        if len(to_candidates) != 1:
            return unresolved_anchor(result, to_candidates, "path-end")
        start = from_candidates[0]["id"]
        goal = to_candidates[0]["id"]
        max_depth = query.get("max_depth", 3)
        directed = query.get("directed", True)
        adjacency = {node["id"]: [] for node in graph["nodes"]}
        for edge in graph["edges"]:
            adjacency[edge["subject"]].append((edge["object"], edge["id"]))
            if not directed:
                adjacency[edge["object"]].append((edge["subject"], edge["id"]))
        queue = deque([(start, [start], [])])
        paths = []
        while queue:
            current, node_path, edge_path = queue.popleft()
            if current == goal:
                paths.append({"nodes": node_path, "edges": edge_path})
                continue
            if len(edge_path) >= max_depth:
                continue
            for next_node, edge_id in adjacency.get(current, []):
                if next_node not in node_path:
                    queue.append((next_node, node_path + [next_node], edge_path + [edge_id]))
        result["matches"] = paths
        node_ids = {item for path in paths for item in path["nodes"]}
        edge_ids = {item for path in paths for item in path["edges"]}
        result["subgraph"] = query_subgraph(graph, node_ids, edge_ids)
        if paths:
            result["status"] = "answered"
        else:
            result["uncertainty"] = "No %s path met the depth constraint; a missing path is not evidence that no scientific relation exists." % ("directed" if directed else "undirected")
        return result

    raise ToolError("Unsupported query type: %s" % kind)


def write_graphml(graph, path):
    root = ET.Element("graphml", xmlns="http://graphml.graphdrawing.org/xmlns")
    definitions = [
        ("node_label", "node", "label"), ("node_type", "node", "type"),
        ("node_scope", "node", "scope"), ("node_evidence", "node", "evidence_json"),
        ("edge_predicate", "edge", "predicate"), ("edge_conditions", "edge", "conditions"),
        ("edge_claim_mode", "edge", "claim_mode"), ("edge_evidence", "edge", "evidence_json"),
    ]
    for key_id, domain, name in definitions:
        ET.SubElement(root, "key", id=key_id, **{"for": domain}, attr_name=name, attr_type="string")
    graph_element = ET.SubElement(root, "graph", id="literature-evidence-graph", edgedefault="directed")
    for node in graph["nodes"]:
        element = ET.SubElement(graph_element, "node", id=node["id"])
        for key_id, value in (("node_label", node["label"]), ("node_type", node["type"]), ("node_scope", node["scope"]), ("node_evidence", json.dumps(node["evidence"], ensure_ascii=False))):
            ET.SubElement(element, "data", key=key_id).text = value
    for edge in graph["edges"]:
        element = ET.SubElement(graph_element, "edge", id=edge["id"], source=edge["subject"], target=edge["object"])
        for key_id, value in (("edge_predicate", edge["predicate"]), ("edge_conditions", edge["conditions"]), ("edge_claim_mode", edge["claim_mode"]), ("edge_evidence", json.dumps(edge["evidence"], ensure_ascii=False))):
            ET.SubElement(element, "data", key=key_id).text = value
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(str(path), encoding="utf-8", xml_declaration=True)


def graph_markdown(graph):
    lines = ["# Evidence-bound literature graph", "", "- Case ID: `%s`" % graph["case_id"], "- Status: **%s**" % graph["status"], ""]
    lines += ["## Papers", "", "| Source ID | DOI | Title |", "|---|---|---|"]
    for paper in graph["papers"]:
        lines.append("| %s | %s | %s |" % (md_cell(paper["source_id"]), md_cell(paper.get("doi")), md_cell(paper.get("title"))))
    lines += ["", "## Nodes", "", "| ID | Type | Scope | Label | Evidence |", "|---|---|---|---|---|"]
    for node in graph["nodes"]:
        lines.append("| %s | %s | %s | %s | %s |" % (md_cell(node["id"]), md_cell(node["type"]), md_cell(node["scope"]), md_cell(node["label"]), md_cell(evidence_label(node["evidence"]))))
    lines += ["", "## Edges", "", "| ID | Subject | Predicate | Object | Conditions | Claim mode | Evidence |", "|---|---|---|---|---|---|---|"]
    for edge in graph["edges"]:
        lines.append("| %s | %s | %s | %s | %s | %s | %s |" % tuple(md_cell(value) for value in (edge["id"], edge["subject"], edge["predicate"], edge["object"], edge["conditions"], edge["claim_mode"], evidence_label(edge["evidence"]))))
    lines += ["", "## Alignment decisions", ""]
    if graph["alignments"]:
        for item in graph["alignments"]:
            lines.append("- **%s / %s**: %s Surfaces: %s. Nodes: %s. Evidence: %s" % (item["scope"], item["decision"], item["rationale"], ", ".join(item["surfaces"]), ", ".join(item["node_ids"]), evidence_label(item["evidence"])))
    else:
        lines.append("No alignment decisions recorded.")
    lines += ["", "## Conflicts", ""]
    if graph["conflicts"]:
        for item in graph["conflicts"]:
            lines.append("- **%s (%s, %s)**: %s Evidence: %s" % (item["id"], item["kind"], item["status"], item["description"], evidence_label(item["evidence"])))
    else:
        lines.append("No conflicts recorded; this is not evidence that none exist.")
    lines += ["", "## Uncertainties", ""]
    lines += ["- %s: %s" % (item["id"], item["description"]) for item in graph["uncertainties"]] or ["None recorded."]
    lines += ["", "## Changes", ""]
    lines += ["- **%s**: %s Targets: %s" % (item["action"], item["details"], ", ".join(item.get("target_ids", []))) for item in graph["changes"]]
    return "\n".join(lines) + "\n"


def queries_markdown(results):
    lines = ["# Executed graph queries", ""]
    for result in results:
        lines += ["## %s" % result["id"], "", result["question"], "", "- Type: `%s`" % result["type"], "- Executed: `true`", "- Status: **%s**" % result["status"]]
        if result["uncertainty"]:
            lines.append("- Uncertainty: %s" % result["uncertainty"])
        lines += ["", "### Result subgraph", ""]
        if not result["subgraph"]["nodes"] and not result["subgraph"]["edges"]:
            lines.append("No matching nodes or edges.")
        for node in result["subgraph"]["nodes"]:
            lines.append("- Node `%s` — %s (%s). Evidence: %s" % (node["id"], node["label"], node["type"], evidence_label(node["evidence"])))
        for edge in result["subgraph"]["edges"]:
            lines.append("- Edge `%s`: `%s` —%s→ `%s`. Conditions: %s. Evidence: %s" % (edge["id"], edge["subject"], edge["predicate"], edge["object"], edge["conditions"], evidence_label(edge["evidence"])))
        lines.append("")
    return "\n".join(lines)


def validate_candidate(candidate, index):
    errors = list(index.get("errors", []))
    warnings = list(index.get("warnings", []))
    if not isinstance(candidate, dict):
        return ["Candidate root must be a JSON object."], warnings
    for field in ("case_id", "status"):
        if not isinstance(candidate.get(field), str) or not candidate[field].strip():
            errors.append("Top-level %s must be a nonempty string." % field)
    for field in ("papers", "nodes", "edges", "alignments", "conflicts", "uncertainties", "changes", "queries"):
        if not isinstance(candidate.get(field), list):
            errors.append("Top-level %s must be an array." % field)
    if candidate.get("status") == "success" and index.get("incomplete", False):
        errors.append("Candidate status cannot be success while the material index is incomplete; use partial and identify the unavailable source.")
    if errors:
        return errors, warnings

    paragraphs = {}
    duplicates = set()
    for row in index.get("paragraphs", []):
        key = (row["source_id"], row["paragraph_id"])
        if key in paragraphs and quote_norm(paragraphs[key]["text"]) != quote_norm(row["text"]):
            duplicates.add(key)
        else:
            paragraphs[key] = row
    indexed_sources = set(index.get("source_ids", []))
    used_sources = set()

    def check_ids(owner, value):
        if not isinstance(value, str) or not ID_RE.fullmatch(value):
            errors.append("%s has an invalid stable ID: %r" % (owner, value))

    def check_evidence(owner, items):
        if not isinstance(items, list) or not items:
            errors.append("%s requires at least one evidence object." % owner)
            return
        for position, item in enumerate(items):
            label = "%s evidence[%d]" % (owner, position)
            if not isinstance(item, dict):
                errors.append("%s must be an object." % label)
                continue
            source_id = item.get("source_id")
            paragraph_id = item.get("paragraph_id")
            quote = item.get("quote")
            if not isinstance(source_id, str) or not source_id:
                errors.append("%s lacks source_id." % label)
                continue
            if not isinstance(paragraph_id, str) or not paragraph_id:
                errors.append("%s lacks paragraph_id." % label)
                continue
            if not isinstance(quote, str) or not quote.strip():
                errors.append("%s lacks a nonempty original quote." % label)
                continue
            used_sources.add(source_id)
            key = (source_id, paragraph_id)
            if key in duplicates:
                errors.append("%s cites an ambiguous duplicated paragraph: %s." % (label, key))
                continue
            if key not in paragraphs:
                errors.append("%s cites a source/paragraph absent from the material index: %s." % (label, key))
                continue
            if len(quote.strip()) < 8:
                warnings.append("%s has a very short quotation; verify that it identifies the claim unambiguously." % label)
            if len(quote) > 500:
                warnings.append("%s exceeds 500 characters; retain only the shortest sufficient contiguous passage." % label)
            if quote_norm(quote) not in quote_norm(paragraphs[key]["text"]):
                errors.append("%s quote is not a contiguous substring of %s paragraph %s." % (label, source_id, paragraph_id))

    paper_ids = set()
    paper_dois = {}
    for position, paper in enumerate(candidate["papers"]):
        if not isinstance(paper, dict):
            errors.append("papers[%d] must be an object." % position)
            continue
        source_id = paper.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            errors.append("papers[%d] requires a nonempty source_id; DOI strings are allowed." % position)
        if source_id in paper_ids:
            errors.append("Duplicate paper source_id: %s" % source_id)
        paper_ids.add(source_id)
        availability = paper.get("availability", "available")
        if availability not in {"available", "partial", "missing", "unreadable"}:
            errors.append("Paper %s has invalid availability %r." % (source_id, availability))
        if availability != "available" and candidate.get("status") == "success":
            errors.append("Paper %s is %s; candidate status must be partial rather than success." % (source_id, availability))
        if source_id not in indexed_sources and availability == "available":
            errors.append("Available paper %s has no paragraphs in the material index." % source_id)
        doi = paper.get("doi")
        if doi:
            paper_dois.setdefault(norm(doi), []).append(source_id)
    for doi, sources in paper_dois.items():
        if len(sources) > 1:
            errors.append("Multiple source IDs share DOI %s; verify that two formats were not treated as two papers." % doi)
    for source_id in sorted(indexed_sources - paper_ids):
        errors.append("Indexed source %s is missing from papers metadata." % source_id)

    nodes = {}
    for position, node in enumerate(candidate["nodes"]):
        owner = "nodes[%d]" % position
        if not isinstance(node, dict):
            errors.append("%s must be an object." % owner)
            continue
        owner = "node %s" % node.get("id", position)
        check_ids(owner, node.get("id"))
        if node.get("id") in nodes:
            errors.append("Duplicate node ID: %s" % node.get("id"))
        nodes[node.get("id")] = node
        for field in ("label", "type", "scope"):
            if not isinstance(node.get(field), str) or not node[field].strip():
                errors.append("%s requires nonempty %s." % (owner, field))
        if node.get("scope") not in {"concept", "study_specific"}:
            errors.append("%s scope must be concept or study_specific." % owner)
        if not isinstance(node.get("aliases"), list) or not all(isinstance(value, str) for value in node.get("aliases", [])):
            errors.append("%s aliases must be an array of strings." % owner)
        check_evidence(owner, node.get("evidence"))

    edges = {}
    for position, edge in enumerate(candidate["edges"]):
        owner = "edges[%d]" % position
        if not isinstance(edge, dict):
            errors.append("%s must be an object." % owner)
            continue
        owner = "edge %s" % edge.get("id", position)
        check_ids(owner, edge.get("id"))
        if edge.get("id") in edges:
            errors.append("Duplicate edge ID: %s" % edge.get("id"))
        edges[edge.get("id")] = edge
        for field in ("subject", "object"):
            if edge.get(field) not in nodes:
                errors.append("%s %s references missing node %r." % (owner, field, edge.get(field)))
        if not isinstance(edge.get("predicate"), str) or not PREDICATE_RE.fullmatch(edge.get("predicate", "")):
            errors.append("%s predicate must be lowercase snake_case." % owner)
        if edge.get("claim_mode") not in CLAIM_MODES:
            errors.append("%s claim_mode must be one of %s." % (owner, sorted(CLAIM_MODES)))
        if edge.get("evidence_strength") not in EVIDENCE_STRENGTHS:
            errors.append("%s evidence_strength must be direct or indirect." % owner)
        if not isinstance(edge.get("conditions"), str):
            errors.append("%s conditions must be a string with source scope or an explicit not-reported statement." % owner)
        elif not edge["conditions"].strip():
            warnings.append("%s has empty conditions; distinguish truly unspecified conditions from an omitted review." % owner)
        check_evidence(owner, edge.get("evidence"))

    for position, item in enumerate(candidate["alignments"]):
        owner = "alignments[%d]" % position
        if not isinstance(item, dict):
            errors.append("%s must be an object." % owner)
            continue
        if item.get("scope") not in {"cross_paper", "within_paper"}:
            errors.append("%s has invalid scope." % owner)
        if item.get("decision") not in ALIGNMENT_DECISIONS:
            errors.append("%s has invalid decision." % owner)
        if not isinstance(item.get("surfaces"), list) or len(item["surfaces"]) < 2 or not all(isinstance(value, str) and value for value in item["surfaces"]):
            errors.append("%s requires at least two surface forms." % owner)
        if not isinstance(item.get("node_ids"), list) or not item["node_ids"]:
            errors.append("%s requires related node_ids." % owner)
        else:
            for node_id in item["node_ids"]:
                if node_id not in nodes:
                    errors.append("%s references missing node %s." % (owner, node_id))
        if not isinstance(item.get("rationale"), str) or not item["rationale"].strip():
            errors.append("%s requires an evidence-based rationale." % owner)
        evidence_items = item.get("evidence") if isinstance(item.get("evidence"), list) else []
        alignment_sources = {
            evidence.get("source_id") for evidence in evidence_items
            if isinstance(evidence, dict) and isinstance(evidence.get("source_id"), str)
        }
        if item.get("scope") == "cross_paper" and len(alignment_sources) < 2:
            errors.append("%s cross_paper decision requires evidence from at least two independent source_ids." % owner)
        if item.get("decision") == "merged":
            if len(item.get("node_ids", [])) != 1:
                errors.append("%s merged decision must identify exactly one surviving canonical node." % owner)
            elif item["node_ids"][0] in nodes:
                surviving = nodes[item["node_ids"][0]]
                surviving_sources = {
                    evidence.get("source_id") for evidence in surviving.get("evidence", [])
                    if isinstance(evidence, dict) and isinstance(evidence.get("source_id"), str)
                }
                if not alignment_sources.issubset(surviving_sources):
                    errors.append("%s surviving node must retain evidence from every source used for the merge." % owner)
                if surviving.get("scope") == "study_specific" and item.get("scope") == "cross_paper":
                    warnings.append("%s merges a study_specific node across papers; confirm explicit same-instance identity rather than shared terminology." % owner)
        if item.get("decision") == "kept_separate" and len(item.get("node_ids", [])) < 2:
            errors.append("%s kept_separate decision must name at least two retained candidate nodes." % owner)
        check_evidence(owner, item.get("evidence"))
    cross = [item for item in candidate["alignments"] if isinstance(item, dict) and item.get("scope") == "cross_paper"]
    if not cross:
        warnings.append("No cross-paper alignment candidate was recorded; confirm that no plausible alias or same-name candidate exists.")
    if not any(item.get("decision") == "merged" for item in cross):
        warnings.append("No cross-paper merge decision was recorded; retain only if no merge is evidence-supported.")
    if not any(item.get("decision") in {"kept_separate", "undetermined"} for item in cross):
        warnings.append("No cross-paper kept_separate/undetermined decision was recorded; explicitly examine different objects and study-specific scope.")

    for position, item in enumerate(candidate["conflicts"]):
        owner = "conflicts[%d]" % position
        if not isinstance(item, dict):
            errors.append("%s must be an object." % owner)
            continue
        check_ids(owner + ".id", item.get("id"))
        if item.get("kind") not in CONFLICT_KINDS:
            errors.append("%s has invalid kind." % owner)
        if item.get("status") not in {"unresolved", "resolved_by_source_scope"}:
            errors.append("%s has invalid status." % owner)
        if not isinstance(item.get("description"), str) or not item["description"].strip():
            errors.append("%s requires description." % owner)
        for field, registry in (("node_ids", nodes), ("edge_ids", edges)):
            values = item.get(field, [])
            if not isinstance(values, list):
                errors.append("%s %s must be an array." % (owner, field))
            else:
                for value in values:
                    if value not in registry:
                        errors.append("%s references missing %s %s." % (owner, field, value))
        check_evidence(owner, item.get("evidence"))
    if not candidate["conflicts"]:
        warnings.append("No conflicts were recorded; confirm this after checking same-name objects, conditions, and source-internal contradictions.")

    uncertainty_ids = set()
    for position, item in enumerate(candidate["uncertainties"]):
        owner = "uncertainties[%d]" % position
        if not isinstance(item, dict) or not isinstance(item.get("description"), str) or not item["description"].strip():
            errors.append("%s requires a concrete description." % owner)
            continue
        check_ids(owner + ".id", item.get("id"))
        if item.get("id") in uncertainty_ids:
            errors.append("Duplicate uncertainty ID: %s" % item.get("id"))
        uncertainty_ids.add(item.get("id"))

    if not candidate["changes"]:
        errors.append("changes must record at least the actual initial build or update actions.")
    for position, item in enumerate(candidate["changes"]):
        owner = "changes[%d]" % position
        if not isinstance(item, dict) or item.get("action") not in CHANGE_ACTIONS:
            errors.append("%s has invalid action." % owner)
            continue
        if not isinstance(item.get("details"), str) or not item["details"].strip():
            errors.append("%s requires actual-change details." % owner)
        if not isinstance(item.get("target_ids", []), list):
            errors.append("%s target_ids must be an array." % owner)

    query_ids = set()
    if len(candidate["queries"]) < 3:
        errors.append("At least three actual query specifications are required.")
    for position, query in enumerate(candidate["queries"]):
        owner = "queries[%d]" % position
        if not isinstance(query, dict):
            errors.append("%s must be an object." % owner)
            continue
        check_ids(owner + ".id", query.get("id"))
        if query.get("id") in query_ids:
            errors.append("Duplicate query ID: %s" % query.get("id"))
        query_ids.add(query.get("id"))
        if not isinstance(query.get("question"), str) or not query["question"].strip():
            errors.append("%s requires a natural-language question." % owner)
        kind = query.get("type")
        if kind not in QUERY_TYPES:
            errors.append("%s has unsupported type %r." % (owner, kind))
            continue
        required = {"search_nodes": ("text",), "neighbors": ("node",), "paths": ("from", "to"), "find_relations": ()}[kind]
        for field in required:
            if not isinstance(query.get(field), str) or not query[field].strip():
                errors.append("%s requires nonempty %s." % (owner, field))
        if kind == "neighbors" and query.get("direction", "both") not in {"in", "out", "both"}:
            errors.append("%s has invalid direction." % owner)
        if kind == "paths" and (not isinstance(query.get("max_depth", 3), int) or isinstance(query.get("max_depth", 3), bool) or not 1 <= query.get("max_depth", 3) <= 8):
            errors.append("%s max_depth must be an integer from 1 to 8." % owner)
        if kind == "paths" and not isinstance(query.get("directed", True), bool):
            errors.append("%s directed must be boolean." % owner)
        if kind == "find_relations" and not any(field in query for field in ("predicate", "text", "source_id", "claim_mode")):
            errors.append("%s requires at least one relation filter." % owner)

    substantive_sources = {
        item["source_id"]
        for owner in candidate["nodes"] + candidate["edges"]
        if isinstance(owner, dict) and isinstance(owner.get("evidence"), list)
        for item in owner["evidence"]
        if isinstance(item, dict) and isinstance(item.get("source_id"), str)
    }
    for source_id in sorted(indexed_sources - substantive_sources):
        errors.append("No substantive node/edge evidence represents indexed source %s." % source_id)
    return errors, warnings


def command_build(args):
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    validation_path = output_dir / "validation.json"
    try:
        candidate = load_json(args.candidate)
        index = load_json(args.index)
        errors, warnings = validate_candidate(candidate, index)
        if errors:
            validation = {"valid": False, "errors": errors, "warnings": warnings, "executed_queries": 0}
            write_json(validation_path, validation)
            print(json.dumps({"valid": False, "errors": len(errors), "validation": str(validation_path)}, ensure_ascii=False), file=sys.stderr)
            return 2

        graph = {key: value for key, value in candidate.items() if key != "queries"}
        graph["schema_version"] = "1.0"
        results = [execute_query(candidate, query) for query in candidate["queries"]]
        change_summary = None
        if args.previous_graph:
            previous = load_json(args.previous_graph)
            old_nodes = {item.get("id") for item in previous.get("nodes", []) if isinstance(item, dict)}
            old_edges = {item.get("id") for item in previous.get("edges", []) if isinstance(item, dict)}
            new_nodes = {item["id"] for item in candidate["nodes"]}
            new_edges = {item["id"] for item in candidate["edges"]}
            change_summary = {
                "retained_node_ids": sorted(old_nodes & new_nodes), "added_node_ids": sorted(new_nodes - old_nodes), "removed_node_ids": sorted(old_nodes - new_nodes),
                "retained_edge_ids": sorted(old_edges & new_edges), "added_edge_ids": sorted(new_edges - old_edges), "removed_edge_ids": sorted(old_edges - new_edges),
            }

        validation = {
            "valid": True,
            "errors": [],
            "warnings": warnings,
            "counts": {
                "papers": len(candidate["papers"]), "nodes": len(candidate["nodes"]), "edges": len(candidate["edges"]),
                "alignments": len(candidate["alignments"]), "conflicts": len(candidate["conflicts"]),
                "uncertainties": len(candidate["uncertainties"]), "changes": len(candidate["changes"]), "queries": len(results),
            },
            "source_ids_with_evidence": sorted({item["source_id"] for owner in candidate["nodes"] + candidate["edges"] for item in owner["evidence"]}),
            "executed_queries": len(results),
            "query_statuses": {result["id"]: result["status"] for result in results},
        }
        if change_summary is not None:
            validation["change_summary"] = change_summary

        write_json(output_dir / "graph.json", graph)
        write_json(output_dir / "query-results.json", {"case_id": candidate["case_id"], "queries": results})
        write_json(validation_path, validation)
        write_text_lf(output_dir / "graph.md", graph_markdown(graph))
        write_text_lf(output_dir / "query-results.md", queries_markdown(results))
        write_graphml(graph, output_dir / "graph.graphml")
        print(json.dumps({"valid": True, "output_dir": str(output_dir), "counts": validation["counts"], "warnings": len(warnings)}, ensure_ascii=False))
        return 0
    except ToolError as exc:
        write_json(validation_path, {"valid": False, "errors": [str(exc)], "warnings": [], "executed_queries": 0})
        print("Error: %s" % exc, file=sys.stderr)
        return 2
    except (KeyError, TypeError, AttributeError) as exc:
        message = "Candidate structure could not be processed: %s: %s" % (type(exc).__name__, exc)
        write_json(validation_path, {"valid": False, "errors": [message], "warnings": [], "executed_queries": 0})
        print("Error: %s" % message, file=sys.stderr)
        return 2


def json_value_matches_type(value, expected):
    if expected is None:
        return True
    if isinstance(expected, list):
        return any(json_value_matches_type(value, option) for option in expected)
    aliases = {"str": "string", "bool": "boolean", "dict": "object", "list": "array", "int": "integer", "float": "number"}
    expected = aliases.get(expected, expected)
    checks = {
        "string": lambda item: isinstance(item, str),
        "object": lambda item: isinstance(item, dict),
        "array": lambda item: isinstance(item, list),
        "boolean": lambda item: isinstance(item, bool),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "null": lambda item: item is None,
    }
    return checks.get(expected, lambda item: True)(value)


def original_contract_fields(case):
    raw = case.get("output_contract")
    if raw is None:
        raise ToolError("case.json has no output_contract; original-field compliance cannot be verified.")
    field_container = raw
    metadata_keys = {"$schema", "title", "description", "version"}
    if isinstance(raw, dict) and isinstance(raw.get("properties"), dict):
        field_container = raw["properties"]
        metadata_keys = set()
    elif isinstance(raw, dict) and "fields" in raw:
        field_container = raw["fields"]
        metadata_keys = set()
    fields = {}
    if isinstance(field_container, dict):
        for name, specification in field_container.items():
            if name in metadata_keys:
                continue
            fields[name] = specification
    elif isinstance(field_container, list):
        for position, specification in enumerate(field_container):
            if isinstance(specification, str):
                fields[specification] = {}
            elif isinstance(specification, dict):
                name = specification.get("name", specification.get("field", specification.get("key")))
                if not isinstance(name, str) or not name:
                    raise ToolError("output_contract field %d lacks a name/field/key." % position)
                fields[name] = specification
            else:
                raise ToolError("output_contract field %d has an unsupported specification." % position)
    else:
        raise ToolError("Unsupported output_contract shape; expected properties, fields, a mapping, or a field list.")
    if not fields:
        raise ToolError("No fields were recovered from output_contract.")
    return fields


def command_check_result(args):
    report_path = Path(args.output)
    try:
        case = load_json(args.case)
        result = load_json(args.result)
        graph = load_json(args.graph)
        query_document = load_json(args.queries)
        validation = load_json(args.validation)
        errors = []
        warnings = []
        if not isinstance(result, dict):
            raise ToolError("result.json root must be an object.")
        expected_case_id = case.get("case_id")
        if not isinstance(expected_case_id, str) or not expected_case_id:
            errors.append("case.json lacks a nonempty case_id.")
        if result.get("case_id") != expected_case_id:
            errors.append("result.json case_id does not exactly match case.json.")
        if graph.get("case_id") != expected_case_id or query_document.get("case_id") != expected_case_id:
            errors.append("graph.json or query-results.json case_id differs from case.json.")

        fields = original_contract_fields(case)
        checked_types = {}
        for name, specification in fields.items():
            if name not in result:
                errors.append("result.json is missing original output_contract field %s." % name)
                continue
            expected_type = specification if isinstance(specification, str) else specification.get("type") if isinstance(specification, dict) else None
            if expected_type is not None:
                checked_types[name] = expected_type
                if not json_value_matches_type(result[name], expected_type):
                    errors.append("result.json field %s does not match declared type %s." % (name, expected_type))

        if validation.get("valid") is not True:
            errors.append("Graph validation is not valid; final result cannot be certified complete.")
        query_rows = query_document.get("queries") if isinstance(query_document, dict) else None
        if not isinstance(query_rows, list) or len(query_rows) < 3:
            errors.append("query-results.json must contain at least three executed queries.")
            query_rows = []
        elif not all(isinstance(row, dict) and row.get("executed") is True for row in query_rows):
            errors.append("Every query row must record executed=true.")
        serialized_result = json.dumps(result, ensure_ascii=False)
        for row in query_rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                errors.append("An executed query lacks a stable string ID.")
            elif '"%s"' % row["id"] not in serialized_result:
                errors.append("result.json does not expose executed query ID %s or its returned result." % row["id"])

        status_values = [result.get(key) for key in ("status", "run_status", "state") if key in result]
        if not status_values or not any(isinstance(value, str) and value.strip() for value in status_values):
            errors.append("result.json must expose a nonempty run status in status, run_status, or state.")
        if graph.get("status") != "success":
            successful_words = {"success", "complete", "completed", "成功"}
            if any(isinstance(value, str) and value.strip().casefold() in successful_words for value in status_values):
                errors.append("A partial/failed graph cannot be paired with a successful final run status.")
        if graph.get("uncertainties") and not any(key in result for key in ("uncertainty", "uncertainties", "limitations", "known_limits", "graph", "result")):
            errors.append("Nonempty graph uncertainties are not exposed through result.json or an embedded graph/result object.")
        if graph.get("changes") and not any(key in result for key in ("changes", "change_record", "change_records", "change_log", "history", "graph", "result")):
            errors.append("Graph changes are not exposed through result.json or an embedded graph/result object.")
        if validation.get("warnings"):
            warnings.append("Graph validation contains warnings; verify they were considered rather than silently ignored.")

        report = {
            "valid": not errors, "case_id": expected_case_id, "checked_original_fields": sorted(fields),
            "checked_typed_fields": checked_types, "executed_queries": len(query_rows), "errors": errors, "warnings": warnings,
        }
        write_json(report_path, report)
        print(json.dumps({"valid": not errors, "output": str(report_path), "errors": len(errors)}, ensure_ascii=False))
        return 0 if not errors else 2
    except ToolError as exc:
        write_json(report_path, {"valid": False, "errors": [str(exc)], "warnings": []})
        print("Error: %s" % exc, file=sys.stderr)
        return 2


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    index_parser = subparsers.add_parser("index", help="Index source paragraphs and exact JATS locators.")
    index_parser.add_argument("--input-dir", required=True)
    index_parser.add_argument("--output", required=True)
    index_parser.set_defaults(handler=command_index)
    build_parser_ = subparsers.add_parser("build", help="Validate, export, and query a candidate graph.")
    build_parser_.add_argument("--candidate", required=True)
    build_parser_.add_argument("--index", required=True)
    build_parser_.add_argument("--output-dir", required=True)
    build_parser_.add_argument("--previous-graph")
    build_parser_.set_defaults(handler=command_build)
    result_parser = subparsers.add_parser("check-result", help="Check result.json against the original case output contract.")
    result_parser.add_argument("--case", required=True)
    result_parser.add_argument("--result", required=True)
    result_parser.add_argument("--graph", required=True)
    result_parser.add_argument("--queries", required=True)
    result_parser.add_argument("--validation", required=True)
    result_parser.add_argument("--output", required=True)
    result_parser.set_defaults(handler=command_check_result)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except ToolError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
