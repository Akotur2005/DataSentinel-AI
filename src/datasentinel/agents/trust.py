"""Evidence & Trust Layer: verifies summary claims against queried rows, KPIs, and vector chunks."""

import json
import re
from typing import Any

_NUM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])([$€£]?\s*-?\d[\d,]*(?:\.\d+)?)\s*(%|billion|million|thousand|bn|mn|b|m|k)?(?![A-Za-z0-9_])",
    flags=re.IGNORECASE,
)

_SCALE_MULTIPLIERS = {
    "thousand": 1_000.0,
    "k": 1_000.0,
    "million": 1_000_000.0,
    "mn": 1_000_000.0,
    "m": 1_000_000.0,
    "billion": 1_000_000_000.0,
    "bn": 1_000_000_000.0,
    "b": 1_000_000_000.0,
}

_WORD_RE = re.compile(r"[a-z0-9]{3,}", flags=re.IGNORECASE)
_STOPWORDS = {
    "the", "and", "for", "with", "that", "from", "this", "across", "sales", "total",
    "totaling", "leading", "led", "top", "about", "over", "nearly", "each", "are",
    "was", "were", "have", "has", "show", "shows", "returned", "matched", "sources",
}


def _extract_numeric_tokens_from_text(text: str, include_scale: bool = True) -> list[tuple[str, float]]:
    """Extract formatted number tokens and normalized float values from prose or cell text."""
    results: list[tuple[str, float]] = []
    for match in _NUM_TOKEN_RE.finditer(text or ""):
        raw_num = match.group(1) or ""
        suffix = (match.group(2) or "").lower()
        cleaned = raw_num.replace("$", "").replace("€", "").replace("£", "").replace(",", "").strip()
        if not cleaned or cleaned in {"-", "."}:
            continue
        try:
            base = float(cleaned)
        except ValueError:
            continue
        # Ignore lone small ordinals like "1." at start of numbered items if followed by ")" or "."
        start_idx = match.start()
        if start_idx == 0 and match.end() < len(text) and text[match.end() : match.end() + 1] in {".", ")"}:
            continue
        mult = _SCALE_MULTIPLIERS.get(suffix, 1.0) if include_scale else 1.0
        results.append((match.group(0).strip(), base * mult))
    return results


def _collect_numbers_from_obj(obj: Any, bucket: set[float]) -> None:
    """Recursively collect numeric values (and numbers embedded in product/title strings) from DB rows."""
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        bucket.add(float(obj))
    elif isinstance(obj, str):
        for _, val in _extract_numeric_tokens_from_text(obj, include_scale=True):
            bucket.add(val)
        for _, val in _extract_numeric_tokens_from_text(obj, include_scale=False):
            bucket.add(val)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_numbers_from_obj(v, bucket)
    elif isinstance(obj, list):
        for item in obj:
            _collect_numbers_from_obj(item, bucket)


def _split_claims(answer_text: str) -> list[str]:
    """Split Direct Answer into checkable statement claims without breaking inside decimals."""
    claims: list[str] = []
    for raw_line in (answer_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("-", "•", "*")):
            claims.append(re.sub(r"^[-•*]\s*", "", line).strip())
            continue
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", line)
        for p in parts:
            cleaned = p.strip()
            if len(cleaned) >= 8:
                claims.append(cleaned)
    return claims


def _matches_evidence_number(target: float, evidence_nums: set[float]) -> bool:
    """Check if a claim number matches any observed DB or analytics figure within rounding tolerance."""
    if target in evidence_nums:
        return True
    for ev in evidence_nums:
        if ev == 0:
            if abs(target) < 0.01:
                return True
            continue
        diff = abs(target - ev)
        denom = max(abs(ev), 1.0)
        if abs(target) < 10:
            if diff <= 0.15:
                return True
        elif abs(target) < 100:
            if diff <= 0.6 or (diff / denom) <= 0.02:
                return True
        else:
            if diff <= 1.0 or (diff / denom) <= 0.025:
                return True
    return False


def _score_row_relevance(claim_tokens: set[str], row: dict[str, Any]) -> int:
    text = " ".join(str(v) for v in row.values()).lower()
    return sum(1 for tok in claim_tokens if tok in text)


def verify_answer_evidence(
    direct_answer: str,
    db_results: dict[str, Any],
    analytics_summary: dict[str, Any] | None = None,
    question: str = "",
) -> dict[str, Any]:
    """Verify every claim in Direct Answer against exact DB results, analytics KPIs, and vector hits."""
    if not direct_answer or not db_results:
        return {
            "status": "no_claims",
            "trust_score_pct": 100.0,
            "total_claims": 0,
            "verified_count": 0,
            "flagged_count": 0,
            "context_count": 0,
            "claims": [],
        }

    layers = (analytics_summary or {}).get("layers", {})
    global_nums: set[float] = {float(len(db_results))}
    for _, qnum in _extract_numeric_tokens_from_text(question, include_scale=True):
        global_nums.add(qnum)
    for pat in (analytics_summary or {}).get("patterns", []):
        _collect_numbers_from_obj(pat, global_nums)

    source_index: list[dict[str, Any]] = []
    for key, payload in db_results.items():
        stype = str(payload.get("source_type") or key)
        sname = str(payload.get("display_name") or payload.get("source_name") or key)
        sid = str(payload.get("source_id") or key)
        nums: set[float] = set()
        tokens: set[str] = {w.lower() for w in _WORD_RE.findall(sname) if w.lower() not in _STOPWORDS}

        rows = payload.get("rows", []) or []
        hits = payload.get("hits", []) or []
        nums.add(float(len(rows)))
        nums.add(float(len(hits)))

        _collect_numbers_from_obj(rows[:60], nums)
        _collect_numbers_from_obj(hits[:20], nums)
        _collect_numbers_from_obj(layers.get(key, {}), nums)
        global_nums.update(nums)

        for r in rows[:40]:
            if isinstance(r, dict):
                for val in r.values():
                    for w in _WORD_RE.findall(str(val)):
                        if w.lower() not in _STOPWORDS:
                            tokens.add(w.lower())
        for h in hits[:15]:
            for w in _WORD_RE.findall(str(h.get("text", "")) + " " + str(h.get("title", ""))):
                if w.lower() not in _STOPWORDS:
                    tokens.add(w.lower())

        if stype == "structured":
            query_preview = str(payload.get("sql") or "")
        else:
            qspec = payload.get("query_spec") or {}
            query_preview = json.dumps(qspec, default=str) if qspec else ""

        source_index.append(
            {
                "key": key,
                "source_id": sid,
                "source_name": sname,
                "source_type": stype,
                "query_preview": query_preview,
                "nums": nums,
                "tokens": tokens,
                "rows": rows,
                "hits": hits,
            }
        )

    claims_out: list[dict[str, Any]] = []
    verified_count = 0
    flagged_count = 0
    context_count = 0

    for idx, claim_text in enumerate(_split_claims(direct_answer), start=1):
        c_tokens = {w.lower() for w in _WORD_RE.findall(claim_text) if w.lower() not in _STOPWORDS}
        c_nums = _extract_numeric_tokens_from_text(claim_text, include_scale=True)

        # Match relevant backing sources
        scored_sources: list[tuple[int, dict[str, Any]]] = []
        for s_entry in source_index:
            score = 0
            if s_entry["source_name"].lower() in claim_text.lower():
                score += 12
            score += len(c_tokens & s_entry["tokens"]) * 2
            score += sum(3 for _, nval in c_nums if _matches_evidence_number(nval, s_entry["nums"]))
            if score > 0:
                scored_sources.append((score, s_entry))
        scored_sources.sort(key=lambda pair: pair[0], reverse=True)
        matched_entries = [entry for _, entry in scored_sources[:2]]

        unverified_nums: list[str] = []
        verified_nums: list[str] = []
        for raw_lbl, nval in c_nums:
            # Verify against union of matched source nums & global nums (KPIs/patterns)
            if _matches_evidence_number(nval, global_nums):
                verified_nums.append(raw_lbl)
            else:
                unverified_nums.append(raw_lbl)

        evidence_links: list[dict[str, Any]] = []
        for entry in matched_entries:
            if entry["source_type"] == "unstructured":
                top_hits = sorted(
                    entry["hits"],
                    key=lambda h: len(c_tokens & set(_WORD_RE.findall(str(h.get("text", "")).lower()))),
                    reverse=True,
                )[:2]
                evidence_links.append(
                    {
                        "source_id": entry["source_id"],
                        "source_name": entry["source_name"],
                        "source_type": entry["source_type"],
                        "query_preview": entry["query_preview"],
                        "matching_rows": [],
                        "matching_snippets": [
                            {
                                "doc_id": h.get("source_doc_id"),
                                "entity": h.get("source_entity"),
                                "score": h.get("score"),
                                "text": str(h.get("text", ""))[:220],
                            }
                            for h in top_hits
                        ],
                    }
                )
            else:
                top_rows = sorted(
                    [r for r in entry["rows"] if isinstance(r, dict)],
                    key=lambda r: _score_row_relevance(c_tokens, r),
                    reverse=True,
                )[:2]
                evidence_links.append(
                    {
                        "source_id": entry["source_id"],
                        "source_name": entry["source_name"],
                        "source_type": entry["source_type"],
                        "query_preview": entry["query_preview"],
                        "matching_rows": top_rows,
                        "matching_snippets": [],
                    }
                )

        if unverified_nums:
            verdict = "flagged"
            flagged_count += 1
            reason = f"Unsupported figure(s) not found in queried data: {', '.join(unverified_nums)}."
        elif verified_nums or matched_entries:
            verdict = "verified"
            verified_count += 1
            src_names = ", ".join(e["source_name"] for e in evidence_links) or "analytics summary"
            if verified_nums:
                reason = f"Matched {len(verified_nums)} figure(s) against {src_names}."
            else:
                reason = f"Entity & source claims backed by {src_names}."
        else:
            verdict = "context"
            context_count += 1
            reason = "General narrative transition (no unverified figures)."

        claims_out.append(
            {
                "id": idx,
                "text": claim_text,
                "verdict": verdict,
                "reason": reason,
                "verified_numbers": verified_nums,
                "unverified_numbers": unverified_nums,
                "evidence": evidence_links,
            }
        )

    total = len(claims_out)
    checked = verified_count + flagged_count
    if total == 0:
        score_pct = 100.0
    elif checked > 0:
        score_pct = round((verified_count / checked) * 100.0, 1)
    else:
        score_pct = 100.0

    status = "flagged" if flagged_count > 0 else "verified" if total > 0 else "no_claims"
    return {
        "status": status,
        "trust_score_pct": score_pct,
        "total_claims": total,
        "verified_count": verified_count,
        "flagged_count": flagged_count,
        "context_count": context_count,
        "claims": claims_out,
    }
