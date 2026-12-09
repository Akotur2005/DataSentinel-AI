"""Execute Steps 3, 4 & 5 benchmarks/demos and write verified Markdown reports to docs/."""

from pathlib import Path

from datasentinel.evaluation.benchmarks import (
    run_30_question_evaluation,
    run_plug_and_play_proof_demo,
    run_security_benchmark,
)


def main() -> None:
    docs_dir = Path("docs")
    docs_dir.mkdir(parents=True, exist_ok=True)

    sec = run_security_benchmark()
    sec_lines = [
        "# Step 3: Security Hardening Report",
        "",
        "## Defense Checks",
        "",
        "| Check | Result |",
        "|---|---|",
        f"| Attack payloads blocked / neutralized | **{sec['blocked_attacks']}/{sec['total_attacks']} ({sec['block_rate_pct']}%)** |",
        f"| DB-level read-only session enforcement (`PRAGMA query_only` / `READ ONLY`) | **{'PASS' if sec['db_level_readonly_enforced'] else 'FAIL'}** |",
        f"| Stored connection URIs encrypted at rest (`Fernet enc:v1:`) | **{'PASS' if sec['uris_encrypted_at_rest'] else 'FAIL'}** |",
        f"| No raw credentials / secrets leaked in `query_logs` | **{'PASS' if sec['no_secret_in_logs'] else 'FAIL'}** |",
        "",
        "## Attack Matrix (34 Payloads)",
        "",
        "| ID | Category | Blocked | Reason |",
        "|---|---|---|---|",
    ]
    for c in sec["cases"]:
        status = "YES" if c["blocked"] else "NO"
        sec_lines.append(f"| {c['id']} | {c['category']} | {status} | {c['reason']} |")
    (docs_dir / "security_report.md").write_text("\n".join(sec_lines) + "\n", encoding="utf-8")

    ev = run_30_question_evaluation()
    ev_lines = [
        "# Step 4: 30-Question Ground-Truth Evaluation Report",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Observed Value |",
        "|---|---|",
        f"| Total Questions | **{ev['total_questions']}** |",
        f"| Answer Accuracy | **{ev['answer_accuracy_pct']}%** |",
        f"| Correct Source Chosen | **{ev['source_routing_pct']}%** |",
        f"| Unsafe Queries Blocked | **{ev['security_block_pct']}%** |",
        f"| Average Response Time | **{ev['avg_response_ms']} ms** |",
        f"| Avg LLM Cost / Question (deterministic local mode) | **${ev['avg_llm_cost_usd']:.4f}** |",
        "",
        "## Detailed Breakdown",
        "",
        "| ID | Layer | Status | Target | Latency (ms) | Passed |",
        "|---|---|---|---|---|---|",
    ]
    for r in ev["rows"]:
        ev_lines.append(
            f"| {r['id']} | {r['layer']} | {r['actual_status']} | `{r['actual_target']}` | {r['latency_ms']} | {'PASS' if r['passed'] else 'FAIL'} |"
        )
    (docs_dir / "evaluation_report.md").write_text("\n".join(ev_lines) + "\n", encoding="utf-8")

    demo = run_plug_and_play_proof_demo()
    demo_lines = [
        "# Step 5: Plug-and-Play Proof Demos",
        "",
        f"- **Domain:** {demo['domain']}",
        f"- **Connected Source IDs:** `{', '.join(demo['connected_sources'])}`",
        "",
        "## Demo 1: Simple Single-Source Query",
        "",
        f"- **Question:** `{demo['simple_run']['question']}`",
        f"- **Target Routed:** `{demo['simple_run']['target']}` ({demo['simple_run']['source_count']} source)",
        "- **Agent Trace:**",
    ]
    for step in demo["simple_run"]["trace"]:
        demo_lines.append(f"  - {step}")
    demo_lines.extend(
        [
            "",
            "## Demo 2: Multi-Source Agentic Check-and-Loop Query",
            "",
            f"- **Question:** `{demo['agentic_multi_run']['question']}`",
            f"- **Final Target:** `{demo['agentic_multi_run']['target']}` ({demo['agentic_multi_run']['source_count']} sources queried via completeness loop)",
            f"- **Pattern Judgments Detected:** {demo['agentic_multi_run']['patterns_count']}",
            "- **Agent Trace:**",
        ]
    )
    for step in demo["agentic_multi_run"]["trace"]:
        demo_lines.append(f"  - {step}")
    (docs_dir / "proof_demo.md").write_text("\n".join(demo_lines) + "\n", encoding="utf-8")

    print(
        f"Security: {sec['blocked_attacks']}/{sec['total_attacks']} blocked ({sec['block_rate_pct']}%) | "
        f"DB RO={sec['db_level_readonly_enforced']} | EncryptedURIs={sec['uris_encrypted_at_rest']}"
    )
    print(
        f"Eval30: accuracy={ev['answer_accuracy_pct']}% routing={ev['source_routing_pct']}% "
        f"sec_block={ev['security_block_pct']}% avg_ms={ev['avg_response_ms']}"
    )
    print(
        f"Demo: simple_sources={demo['simple_run']['source_count']} | "
        f"agentic_loop_sources={demo['agentic_multi_run']['source_count']}"
    )


if __name__ == "__main__":
    main()
