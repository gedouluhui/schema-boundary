# Validation — v0.1.1

Recorded 2026-11-28 on Windows x64 / Python 3.12.3. These are local results, not a claim that hosted CI has run.

## Source gate

```text
PYTHONPATH=src PYTHONUTF8=1 python -B -m unittest discover -s tests -v
Ran 51 tests in 10.834s
OK

python scripts/check_docs.py
docs: OK (8 files, 12 local links)

python -m compileall -q src tests tools scripts
```

The suite includes total-deadline, self-describing UNSAT replay, SMT-injection rejection, schema-position-only annotation stripping, malformed-domain, witness round-trip and CLI-boundary regressions. D4 is not a SchemaBoundary concept; no unrelated font claim is made.

## Installed wheel gate

`python tools/verify_install.py` built a clean virtual environment, installed `schema_boundary-0.1.1-py3-none-any.whl` with its declared dependencies, removed `PYTHONPATH`, and ran with `python -I` outside the source tree.

- Wheel SHA-256: `ce3fc4b3fdb53ff418e0330d0165a305cceaf1600f26b4796b5e0b8a76340c4a`.
- Installed dependencies: Z3 `4.16.0.0`, jsonschema `4.26.0`.
- Installed counterexample: exit 1, status `counterexample`.
- Installed bounded-compatible: exit 3; with `--accept-bounded`, exit 0.
- Installed unsupported schema: exit 2, status `unknown`.
- Installed empty source: exit 4, status `empty-source`.
- Written witness exactly matched `witness_json`; independent jsonschema validation accepted it for the source and rejected it for the target.
- Existing output was rejected, and every packaged Python module byte-matched the reviewed source.

## Boundaries

The compare deadline covers the `compare()` pipeline. CLI file reading and initial JSON parsing occur before `compare()` and are outside that deadline. Snapshot isolation, hosted CI, external reproductions and broad real-world schema corpora are not claimed by this local record.
