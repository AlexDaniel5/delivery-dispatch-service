# Archive: original investigation scripts

Verbatim copies of the throwaway scripts written during the v2 audit
(`v2_investigation/`). They are kept as a record of how the findings in
`PROJECT_IMPROVEMENT_ROADMAP.md` were first produced.

* They target the **original code** (commit `a554fef`) and its schema. Most
  will not run against the current code, and that is expected.
* They contain hard-coded local paths, ports and container names from the
  investigation environment.
* They are excluded from lint and are not run by CI.

The maintained, reproducible versions are the packages next to this directory:

| archived | maintained |
|---|---|
| `races_and_faults/race_core.py`, `http_races.py` | `tools/audit/races` |
| `races_and_faults/faults.py`, `proxy.py`, `ws_*.py`, `hang.py`; `architecture/advlock.py`, `createall_race.py`, `ws_shutdown.py` | `tools/audit/faults` |
| `mutation/mutate.py` | `tools/audit/mutation` |
| `database/seed.sql`, `explain*.sql`, `capture_sql.py`, `load.py`, `spatial*.py`, `metrics.sql` | `tools/audit/bench` |
| `test_hungarian.py` | `tests/test_dispatch_policy.py` |
