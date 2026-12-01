# Minimal synthetic invocation

This is an **explicitly synthetic interface example**, not an official case, a real paper, or a prepared scientific answer.

## Input and call

Use `assets/synthetic-primary-material.json` as `primary-material.json` and `assets/synthetic-secondary-material.json` as `secondary-material.json` in a temporary input directory. Their two paragraph-bearing `source_id` values are `primary` and `secondary`. `assets/synthetic-candidate.json` is the corresponding candidate graph.

```bash
export SKILL_DIR=/skills/weekly-skill  # replace with the actual loaded directory elsewhere
mkdir -p /tmp/graph-example/input /tmp/graph-example/work /tmp/graph-example/output
cp "$SKILL_DIR/assets/synthetic-primary-material.json" /tmp/graph-example/input/primary-material.json
cp "$SKILL_DIR/assets/synthetic-secondary-material.json" /tmp/graph-example/input/secondary-material.json
python3 "$SKILL_DIR/scripts/graph_tool.py" index --input-dir /tmp/graph-example/input --output /tmp/graph-example/work/material-index.json
python3 "$SKILL_DIR/scripts/graph_tool.py" build --candidate "$SKILL_DIR/assets/synthetic-candidate.json" --index /tmp/graph-example/work/material-index.json --output-dir /tmp/graph-example/output
```

For a real case, the Agent must read the actual sources and create a new candidate; copying this candidate is prohibited.

## Illustrative output shape

The successful synthetic build has two papers, five nodes, four edges, two alignment decisions, one conflict/scope record, and five executed queries. The following excerpt shows the expected status shape, not benchmark output:

```json
{
  "id": "q-measurements",
  "question": "What study-specific measurements are supported for Raman spectroscopy?",
  "type": "neighbors",
  "executed": true,
  "status": "answered",
  "matches": ["edge-measure-primary", "edge-measure-secondary"],
  "subgraph": {
    "nodes": ["full node objects with evidence"],
    "edges": ["full edge objects with source_id, paragraph_id, and original quote"]
  },
  "uncertainty": null
}
```

The synthetic `q-unreported` query returns `no_result` with an explicit warning that no graph match is not proof of scientific absence. A real `result.json` must additionally preserve the case's original `output_contract` fields and exact `case_id`.
