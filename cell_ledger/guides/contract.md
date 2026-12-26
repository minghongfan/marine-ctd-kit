# Release and fallback

Supply case.json and task.md beside one table. Use identity, measures and bind in /app/work/recipe.json. For SQLite specify relation and deliver a committed snapshot. Keep source files separate from work and output.

`{"output_contract":{"samples":"file","count":"integer"}}` pairs with `{"bind":{"samples":"clean.csv","count":"$coordinates"}}`. The dollar prefix reads a computed summary field. Field types and file contents are checked from disk. To restrict delivery add `"allowed_files":["result.json","clean.csv"]` inside output_contract. The excluded audit files stay in /app/work/evidence for reconciliation.

Check the selected_record value for each cell. Exact compares unrounded measurements separately by field. Most complete selects the whole record with the most measured fields, then compares normalized and raw text to break ties. Authority follows the declared order. Unranked or contradictory top-ranked repeats stay in conflict. Hold quarantines all repeated keys. Singletons remain eligible.

Run `python3 -B reproduce.py -i raw -o replayed` from the release directory. The standalone script contains the program and recipe. Provide the original input tree and a separate destination. Reconciliation verifies every generated table and checks conversions in reverse. A failed rebuild can restore the prior verified files. Inspect partial status before using any restored data.

## Check the release record

Use JSON Schema properties and required keys, per-field type and value descriptors, or required_fields and
required_files. An absent or empty allowed_files list keeps the delivery open. Read contract_valid and
output_contract_check.needs_agent_mapping in result.json. The missing_fields list names outstanding values.
The sources array records input-relative paths and SHA-256 hashes. The artifacts array describes delivered files.
The change_record identifies the operation and any supplied fields. A rerun replaces ordinary files atomically,
keeps unrelated files intact and rejects linked paths and parent traversal. Keep the work record for verification.
