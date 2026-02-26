# Phase 6 Load Probe

Run the latency probe against a running API:

```bash
python tests/load/phase6_latency_probe.py --base-url http://localhost:8000 --api-key dev-api-key --requests 40 --concurrency 10
```

The probe reports p95 for:
- `time_to_ack`
- `time_to_first_event`
- `time_to_first_answer_text`
- `time_to_complete`

These map directly to the latency definitions in `PLAN.md`.
