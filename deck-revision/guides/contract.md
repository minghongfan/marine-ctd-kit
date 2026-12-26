# Delivery and recovery

Use separate, ordinary directories for input, work and output. The default paths are `/input`, `/app/work` and `/app/output`. Keep the originals in place for independent checks and replay. Avoid symlinks, parent traversal and shared output directories.

## Bind the requested fields

A presentation correction may declare `{"case_id":"Ni-17","output_contract":{"deck":"file","rate":{"type":"number"},"conditions":{"type":"object"}}}`. In `sequence.json` use `"bind":{"deck":"presentation.pptx"}`. For the remaining fields record values computed from the case evidence, such as `{"rate":1.27,"conditions":{"temperature_K":320}}`, in `contract_values.json` under work. The units and rounding must follow the case.

```sh
python3 -B scripts/slides.py --finalize-values /app/work/contract_values.json
python3 -B scripts/slides.py verify
```

The first command requires a matching case, plan and on-disk release from a previous run. It accepts declared top-level values of the specified types, including arrays. The application owns `case_id`, `status`, `warnings`, `provenance`, `all_present`, `uncertainty` and `needs_agent_mapping`. A missing value remains named in `needs_agent_mapping`. A Boolean cannot represent a measured number. File references must resolve to real, nonempty release files.

## Retain evidence

By default the output includes `presentation.pptx`, `content_map.json`, `evidence_map.json`, `reproduce.py`, `sequence.json`, `versions/` and `change_log.md`, plus the audit, report, replay and result. An explicit `allowed_files` list limits public artifacts. Keep `work/private-evidence` beside the plan for later readback. An unsatisfied `required_files` list needs a rebuilt release.

Check the final status after every change. A corrected sequence can rerun in the same delivery directory. On a blocked repeat the earlier deck may remain available for comparison. The latest `result.json` determines whether the new request passed. A preview warning calls for manual inspection.

## Replay from the same evidence

Run the generated program from a full release with the original inputs and a separate destination.

```sh
python3 -B /app/output/reproduce.py -i /input -o /app/replayed
```

The program embeds the local implementation and archived specifications. It verifies source hashes and runs the scientific checks again. When values were supplied separately after generation, add `--finalize-values /app/work/contract_values.json` to the replay command. The replay validates each required binding again.

## Rendered files

An isolated LibreOffice profile produces presentation.pdf by default with a default timeout of 90 seconds. A single path in required_files can select another PDF filename. PyMuPDF creates color PNGs in previews/ at 145 dpi. A real page export requires both tools. With optional rendering, review warnings and check the editable deck manually. Rerun the draft command after installing a missing renderer.
