"""Evaluation, security benchmark, and plug-and-play proof demo helpers for DataSentinel AI."""

from datasentinel.evaluation.benchmarks import (
    EVALUATION_SUITE_30,
    SECURITY_ATTACK_CASES,
    run_30_question_evaluation,
    run_full_self_evaluation,
    run_plug_and_play_proof_demo,
    run_security_benchmark,
)

__all__ = [
    "EVALUATION_SUITE_30",
    "SECURITY_ATTACK_CASES",
    "run_30_question_evaluation",
    "run_full_self_evaluation",
    "run_plug_and_play_proof_demo",
    "run_security_benchmark",
]
