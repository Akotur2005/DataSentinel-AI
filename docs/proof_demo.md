# Step 5: Plug-and-Play Proof Demos

- **Domain:** Healthcare Clinic & Pharmacy (0 code changes)
- **Connected Source IDs:** `sql-1, semi-2, vec-3`

## Demo 1: Simple Single-Source Query

- **Question:** `Show total billing fee by department in Clinical SQL`
- **Target Routed:** `structured` (1 source)
- **Agent Trace:**
  - 1. Supervisor: plan_route
  - 2. Database: prepare_structured_sql
  - 3. Security: validate_sql
  - 4. Database: run_structured
  - 5. Analytics: compute_kpis_and_patterns
  - 6. Supervisor: verify_completeness
  - 7. Visualization: create_plotly_chart

## Demo 2: Multi-Source Agentic Check-and-Loop Query

- **Question:** `How is the Clinical department performing?`
- **Final Target:** `structured+semi_structured+unstructured` (3 sources queried via completeness loop)
- **Pattern Judgments Detected:** 8
- **Agent Trace:**
  - 1. Supervisor: plan_route ([Deterministic] Route='data', included=1 source(s) [Clinic SQL (Clinical)]. Matched source name or department.)
  - 2. Database: prepare_structured_sql ([Clinic SQL (Clinical)] Prepared SQL via schema_aware_fallback.)
  - 3. Security: validate_sql ([Clinic SQL (Clinical)] Approved read-only SELECT query.)
  - 4. Database: run_structured ([Clinic SQL (Clinical)] Returned 4 record(s).)
  - 5. Analytics: compute_kpis_and_patterns (Analyzed 1 source(s); detected 6 pattern(s).)
  - 6. Supervisor: completeness_loop (Loop #1: Clinical SQL shows 48-52m Cardiology waits; inspect Pharmacy JSON and Triage Vector notes for root cause. Next source(s): [Pharmacy JSON (Pharmacy), Triage Vector (Triage)].)
  - 7. Database: prepare_semi_structured_query ([Pharmacy JSON (Pharmacy)] Prepared find via schema_aware_fallback.)
  - 8. Security: validate_semi_structured ([Pharmacy JSON (Pharmacy)] Approved read-only 'find' query.)
  - 9. Database: run_semi_structured ([Pharmacy JSON (Pharmacy)] Returned 2 record(s).)
  - 10. Analytics: compute_kpis_and_patterns (Analyzed 2 source(s); detected 7 pattern(s).)
  - 11. Supervisor: continue_plan (Routing next source: Triage Vector (Triage))
  - 12. Database: prepare_vector_search ([Triage Vector (Triage)] Prepared similarity search (k=5).)
  - 13. Security: validate_vector_query ([Triage Vector (Triage)] Approved fixed semantic search query.)
  - 14. Database: run_unstructured ([Triage Vector (Triage)] Returned 1 record(s).)
  - 15. Analytics: compute_kpis_and_patterns (Analyzed 3 source(s); detected 8 pattern(s).)
  - 16. Supervisor: verify_completeness (Completed 3 source(s); formatted combined answer. Verdict: Clinical SQL shows 48-52m Cardiology waits; inspect Pharmacy JSON and Triage Vector notes for root cause.)
  - 17. Visualization: create_plotly_chart (Generated 2 chart(s) from: Clinic SQL (Clinical), Pharmacy JSON (Pharmacy).)
