# Candidate graph format and method

## Interface

`graph_tool.py` requires Python 3.9 or later and only the standard library. It performs no network access. Resolve all paths explicitly; it does not depend on the process working directory.

```bash
python3 scripts/graph_tool.py index --input-dir /input --output /app/work/material-index.json
python3 scripts/graph_tool.py build --candidate /app/work/candidate.json --index /app/work/material-index.json --output-dir /app/output
# Optional, only for a genuinely supplied prior version:
python3 scripts/graph_tool.py build --candidate /app/work/candidate.json --index /app/work/material-index.json --previous-graph /input/prior-graph.json --output-dir /app/output
python3 scripts/graph_tool.py check-result --case /input/case.json --result /app/output/result.json --graph /app/output/graph.json --queries /app/output/query-results.json --validation /app/output/validation.json --output /app/output/final-validation.json
```

The indexer prefers `primary-material.json` and `secondary-material.json`; it uses `material.json` as a fallback so aggregate duplicates are not counted as extra papers. Paragraph IDs are locators, not PDF pages. A malformed/unreadable file is recorded per file while paragraphs from the other paper remain usable; the resulting index has `incomplete: true`. In that situation the candidate must be `partial`, affected paper metadata must carry `availability: missing` or `availability: unreadable`, and only readable sources may supply evidence. An unavailable source cannot be marked `available` without indexed paragraphs. Consult `secondary-publisher.xml` when a linearized formula is ambiguous, but cite the supplied paragraph ID and quote only text actually present in the indexed paragraph.

## Top-level candidate fields

| Field | Type | Meaning |
|---|---|---|
| `case_id` | string | Exact identifier from `case.json`. |
| `status` | string | Candidate run status; the final result must follow the original contract. |
| `papers` | array | One metadata record per independent `source_id`: DOI/title/authors/hash/license when actually supplied. `availability` is `available` by default; partial runs may use `partial`, `missing`, or `unreadable`. |
| `nodes` | array | Evidence-bearing scientific entities. |
| `edges` | array | Directed, evidence-bearing assertions. |
| `alignments` | array | Cross-paper or within-paper merge/separation decisions and their basis. |
| `conflicts` | array | Contradictions, condition differences, homonyms, or unresolved conflicts. |
| `uncertainties` | array | Specific missing, unreadable, unreported, or ambiguous items. |
| `changes` | array | Actual initial-build, retained, added, merged, separated, or conflict actions. |
| `queries` | array | At least three query specifications to execute, not three intended questions. |

Unknown top-level fields are retained in `graph.json`; runtime-specific explanatory fields can therefore be carried without weakening the common schema. Do not use this flexibility to omit original `case.json` output fields in `result.json`.

## Nodes

Required fields:

```json
{
  "id": "method-raman",
  "label": "Raman spectroscopy",
  "type": "method",
  "scope": "concept",
  "aliases": ["Raman"],
  "evidence": [
    {"source_id": "primary", "paragraph_id": "p001", "quote": "Raman spectroscopy"}
  ]
}
```

IDs must start with an ASCII letter or digit and contain only letters, digits, `.`, `_`, `:`, or `-`. Reuse a supplied prior ID when the entity is unchanged. Suggested types include `researcher`, `material`, `method`, `task`, `metric`, `finding`, `sample`, `condition`, `dataset`, and `other`; task-specified types take precedence. Use `scope: concept` for a genuinely shared concept and `scope: study_specific` for a sample, model instance, dataset, condition, result, or experiment tied to one paper. Every evidence quotation must occur contiguously in the cited paragraph after whitespace normalization.

## Edges

```json
{
  "id": "edge-raman-strain-primary",
  "subject": "method-raman",
  "predicate": "measures",
  "object": "metric-strain-primary",
  "conditions": "synthesized primary-paper sample; no further condition reported in the cited paragraph",
  "claim_mode": "direct",
  "evidence_strength": "direct",
  "evidence": [
    {"source_id": "primary", "paragraph_id": "p001", "quote": "used Raman spectroscopy to measure their strain"}
  ]
}
```

Common predicates are `uses`, `applied_to`, `evaluates`, `measures`, `compares_with`, `outperforms`, `supports`, and `contradicts`. Another lowercase `snake_case` predicate is allowed when the source wording requires it. Direction must follow the textual assertion. `claim_mode` is one of `direct`, `secondary_report`, `hypothesis`, or `negative`; `evidence_strength` is `direct` or `indirect`. Indirect or secondary assertions must remain qualified in final answers. `conditions` is a source-scoped textual qualification; use an explicit not-reported statement rather than inventing experimental details.

## Alignment, conflict, uncertainty, and changes

Alignment record:

```json
{
  "scope": "cross_paper",
  "decision": "merged",
  "surfaces": ["Raman spectroscopy", "Raman"],
  "node_ids": ["method-raman"],
  "rationale": "The secondary paragraph itself links the abbreviation to the same named method.",
  "evidence": [
    {"source_id": "primary", "paragraph_id": "p001", "quote": "Raman spectroscopy"},
    {"source_id": "secondary", "paragraph_id": "p101", "quote": "Raman spectroscopy"}
  ]
}
```

`decision` is `merged`, `kept_separate`, or `undetermined`; `scope` is `cross_paper` or `within_paper`. Every `cross_paper` record needs quotations from at least two distinct source IDs. A `merged` record identifies one canonical node, which itself retains evidence from every merge source. A `kept_separate` decision names at least two retained candidate nodes. A generic term occurring in both papers is not enough for a cross-paper merge of study-specific objects. An alignment record is not proof of a conflict.

Conflict records use `id`, `kind`, `description`, `status`, optional `node_ids`/`edge_ids`, and `evidence`. Supported kinds are `contradiction`, `condition_difference`, `homonym`, and `unresolved`; status is `unresolved` or `resolved_by_source_scope`. Preserve both assertions and their original edges. Uncertainty records use `id`, `description`, and optional `related_ids`. Change records use `action`, `details`, and optional `target_ids`; supported actions are `initial_build`, `retained`, `added`, `removed`, `merged`, `kept_separate`, and `conflict_recorded`.

## Executable query specifications

Every query needs a unique `id`, a natural-language `question`, and one of these types:

- `search_nodes`: `text`; optional `node_type`, `source_id`.
- `neighbors`: `node` (ID, exact alias, or unambiguous text); optional `direction` (`out`, `in`, `both`), `predicate`, `source_id`.
- `paths`: `from`, `to`; optional `max_depth` (1–8), `directed` (default `true`).
- `find_relations`: at least one of `predicate`, `text`, `source_id`, `claim_mode`; text searches IDs, labels, predicates, and conditions.

The builder executes every query against the validated final graph and includes matched objects plus a full evidence-bearing subgraph. `no_result` does not imply a negative scientific finding. `ambiguous` includes candidate anchors and requires Agent adjudication using the cited context.

## Final contract check

After writing `result.json`, run `check-result` with the actual case, result, graph, query results, and graph validation. It recovers fields from an `output_contract` expressed as JSON-Schema-style `properties`, a `fields` mapping/list, a direct mapping, or a list of named field objects. It checks exact `case_id`, every original field's presence and declared primitive JSON type, at least three `executed: true` query rows, exposure of each executed query ID in the result, and consistency between partial graph status and final run status. It writes `final-validation.json` and exits nonzero on failure. These checks do not establish scientific correctness.

## Self-check and maintenance

Maintain this format when changing the tool: test a two-paper positive case, a malformed/unreadable secondary with a reduced primary-only partial graph, an insufficient-information query, a case-altered or noncontiguous quotation, a same-name/different-object decision, an invalid cross-paper merge, original-contract success/failure paths, and a prior-graph update. Do not weaken quote validation to make a candidate pass. The skill's scope ends at evidence-bound literature graphs; maintenance should preserve deterministic behavior, stable IDs, and readable nonzero failures.
