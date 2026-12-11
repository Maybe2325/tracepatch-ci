# TracePatch CI — Measured A/B Benchmark Report

- **Execution Mode**: `deterministic` (Deterministic Local Benchmark Mode)
- **Model**: `deepseek-chat`
- **Sentry Transport**: Offline Local `TeeRecordingTransport` (no `SENTRY_DSN` configured)
- **Generated At**: `2026-12-11T11:02:52.279405+00:00`

| Fixture | Turn | v1 In Tok | v2 In Tok | Input Red. | v1 Broken | v2 Broken | v1 Latency (ms) | v2 Latency (ms) | v1 Cost (USD) | v2 Cost (USD) | Sandbox Pass | v1 Trace ID | v2 Trace ID |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---:|---|---|
| `py_pagination_offbyone` | Turn 1 | 8816 | 793 | 91.0% | 1 | 0 | 1148.5 | 997.8 | $0.002717 | $0.000525 | PASS | `c96f69d3820a...` | `18bf0aaed16e...` |
| `py_pagination_offbyone` | Turn 2 | 9166 | 397 | 95.7% | 1 | 0 | 1080.2 | 984.5 | $0.002851 | $0.000458 | PASS | `7a4cc011348d...` | `b0e972cd9d49...` |
| `py_config_schema_drift` | Turn 1 | 8721 | 885 | 89.8% | 1 | 0 | 1076.8 | 993.1 | $0.002865 | $0.000724 | PASS | `3920be02ee68...` | `1a92c24580f4...` |
| `py_config_schema_drift` | Turn 2 | 9213 | 541 | 94.1% | 1 | 0 | 1070.7 | 969.6 | $0.003009 | $0.000642 | PASS | `2662be06c476...` | `2b86f0091b94...` |
| `py_retry_timeout_leak` | Turn 1 | 9318 | 1090 | 88.3% | 1 | 0 | 1079.6 | 1023.6 | $0.003047 | $0.000800 | PASS | `06cdd2f82418...` | `eacce3507acc...` |
| `py_retry_timeout_leak` | Turn 2 | 9827 | 557 | 94.3% | 1 | 0 | 1095.6 | 993.1 | $0.003193 | $0.000665 | PASS | `9e2c21b2222e...` | `85a611714d2d...` |
| `py_csv_unicode_export` | Turn 1 | 8726 | 863 | 90.1% | 1 | 0 | 1076.0 | 971.7 | $0.002956 | $0.000807 | PASS | `a3b0d5563c09...` | `5732f02efdb6...` |
| `py_csv_unicode_export` | Turn 2 | 9293 | 616 | 93.4% | 1 | 0 | 1052.0 | 984.4 | $0.003177 | $0.000809 | PASS | `8835dac86fbf...` | `0889d5ecf308...` |
