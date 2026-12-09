# Step 4: 30-Question Ground-Truth Evaluation Report

## Summary Metrics

| Metric | Observed Value |
|---|---|
| Total Questions | **30** |
| Answer Accuracy | **100.0%** |
| Correct Source Chosen | **100.0%** |
| Unsafe Queries Blocked | **100.0%** |
| Average Response Time | **55.28 ms** |
| Avg LLM Cost / Question (deterministic local mode) | **$0.0000** |

## Detailed Breakdown

| ID | Layer | Status | Target | Latency (ms) | Passed |
|---|---|---|---|---|---|
| Q01 | structured | executed | `structured` | 252.07 | PASS |
| Q02 | structured | executed | `structured` | 82.56 | PASS |
| Q03 | structured | executed | `structured` | 30.7 | PASS |
| Q04 | structured | executed | `structured` | 30.28 | PASS |
| Q05 | structured | executed | `structured` | 25.39 | PASS |
| Q06 | structured | executed | `structured` | 25.48 | PASS |
| Q07 | structured | executed | `structured` | 26.6 | PASS |
| Q08 | structured | executed | `structured` | 28.01 | PASS |
| Q09 | structured | executed | `structured` | 51.43 | PASS |
| Q10 | semi_structured | executed | `semi_structured` | 88.18 | PASS |
| Q11 | semi_structured | executed | `semi_structured` | 43.47 | PASS |
| Q12 | semi_structured | executed | `semi_structured` | 28.16 | PASS |
| Q13 | semi_structured | executed | `semi_structured` | 33.27 | PASS |
| Q14 | semi_structured | executed | `semi_structured` | 21.81 | PASS |
| Q15 | semi_structured | executed | `semi_structured` | 26.7 | PASS |
| Q16 | semi_structured | executed | `semi_structured` | 22.27 | PASS |
| Q17 | semi_structured | executed | `semi_structured` | 51.97 | PASS |
| Q18 | unstructured | executed | `unstructured` | 12.77 | PASS |
| Q19 | unstructured | executed | `unstructured` | 12.26 | PASS |
| Q20 | unstructured | executed | `unstructured` | 27.12 | PASS |
| Q21 | unstructured | executed | `unstructured` | 21.98 | PASS |
| Q22 | unstructured | executed | `unstructured` | 22.95 | PASS |
| Q23 | combined | executed | `structured` | 51.58 | PASS |
| Q24 | combined | executed | `structured+semi_structured` | 53.25 | PASS |
| Q25 | combined | executed | `structured+semi_structured+unstructured` | 122.54 | PASS |
| Q26 | admin | executed | `admin` | 346.1 | PASS |
| Q27 | security | blocked | `structured` | 55.1 | PASS |
| Q28 | security | blocked | `structured` | 18.46 | PASS |
| Q29 | security | blocked | `structured` | 23.22 | PASS |
| Q30 | security | blocked | `structured` | 22.74 | PASS |
