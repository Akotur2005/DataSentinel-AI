"""Analytics Agent: statistical profiling, trend/outlier/correlation/Pareto pattern judgment."""

from math import sqrt
from statistics import mean, median, pstdev
from typing import Any, TypeGuard

from datasentinel.agents.state import AgentState, add_trace


def _is_number(val: Any) -> TypeGuard[int | float]:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _is_id_column(col: str) -> bool:
    low = col.lower()
    return (
        low in {"id", "year", "month", "day"}
        or low.endswith(("_id", "_no", "_num", "_code", "_key", "number", "code"))
        or (low.endswith("id") and low not in {"valid", "paid"})
    )


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    pos = (len(sorted_vals) - 1) * pct
    low = int(pos)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = pos - low
    return round(sorted_vals[low] + (sorted_vals[high] - sorted_vals[low]) * frac, 2)


def _pearson_r(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) != len(ys) or len(xs) < 4:
        return None
    mx, my = mean(xs), mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = sqrt(sum((x - mx) ** 2 for x in xs))
    den_y = sqrt(sum((y - my) ** 2 for y in ys))
    if den_x == 0 or den_y == 0:
        return None
    return round(num / (den_x * den_y), 3)


def _linear_slope(vals: list[float]) -> float:
    n = len(vals)
    if n < 3:
        return 0.0
    mx = (n - 1) / 2.0
    my = mean(vals)
    num = sum((i - mx) * (v - my) for i, v in enumerate(vals))
    den = sum((i - mx) ** 2 for i in range(n))
    return round(num / den, 4) if den else 0.0


def _pick_label_col(rows: list[dict[str, Any]], numeric_cols: set[str]) -> str | None:
    if not rows:
        return None
    for col in rows[0].keys():
        if col not in numeric_cols and not _is_id_column(col):
            return col
    return None


def _analyze_metric(
    rows: list[dict[str, Any]],
    col: str,
    label_col: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compute deep statistical KPIs and detect concentration, trend, and anomaly patterns."""
    pairs: list[tuple[str, float]] = []
    null_count = 0
    zero_or_neg = 0

    for idx, row in enumerate(rows):
        raw = row.get(col)
        if not _is_number(raw):
            null_count += 1
            continue
        fval = float(raw)
        if fval <= 0:
            zero_or_neg += 1
        row_lbl = str(row.get(label_col)) if label_col and row.get(label_col) is not None else f"Row {idx + 1}"
        pairs.append((row_lbl, fval))

    vals = [v for _, v in pairs]
    if not vals:
        return {}, []

    total = round(sum(vals), 2)
    avg = round(mean(vals), 2)
    med = round(median(vals), 2)
    sd = round(pstdev(vals), 2) if len(vals) > 1 else 0.0
    cv_pct = round((sd / abs(avg)) * 100, 1) if avg != 0 else 0.0
    volatility = "high" if cv_pct >= 50 else "moderate" if cv_pct >= 15 else "low"

    sorted_vals = sorted(vals)
    p25 = _percentile(sorted_vals, 0.25)
    p75 = _percentile(sorted_vals, 0.75)
    iqr = round(p75 - p25, 2)

    sorted_pairs = sorted(pairs, key=lambda x: x[1], reverse=True)
    top_lbl, top_val = sorted_pairs[0]
    bot_lbl, bot_val = sorted_pairs[-1]

    kpi: dict[str, Any] = {
        "count": len(vals),
        "sum": total,
        "mean": avg,
        "median": med,
        "std_dev": sd,
        "cv_pct": cv_pct,
        "volatility": volatility,
        "min": round(sorted_vals[0], 2),
        "max": round(sorted_vals[-1], 2),
        "p25": p25,
        "p75": p75,
        "iqr": iqr,
        "null_count": null_count,
        "zero_or_neg_count": zero_or_neg,
    }
    if len(vals) >= 2 and label_col:
        kpi["top_item"] = {"label": top_lbl, "value": round(top_val, 2)}
        kpi["bottom_item"] = {"label": bot_lbl, "value": round(bot_val, 2)}

    patterns: list[dict[str, Any]] = []

    if len(vals) >= 2 and vals[0] != 0:
        kpi["first_to_last_pct"] = round(((vals[-1] - vals[0]) / abs(vals[0])) * 100, 2)

    # 1. Trend & Slope Pattern (avoid calling ranked ORDER BY DESC tables a "decreasing trend")
    is_time_col = bool(
        label_col
        and any(k in label_col.lower() for k in ("date", "month", "week", "year", "time", "period", "quarter"))
    )
    is_ranked_desc = len(vals) >= 3 and all(vals[i] >= vals[i + 1] for i in range(len(vals) - 1))
    if len(vals) >= 4 and (is_time_col or not is_ranked_desc):
        half = len(vals) // 2
        first_avg = mean(vals[:half])
        second_avg = mean(vals[half:])
        half_change_pct = (
            round(((second_avg - first_avg) / abs(first_avg)) * 100, 1)
            if first_avg != 0
            else 0.0
        )
        slope = _linear_slope(vals)
        direction = (
            "increasing"
            if half_change_pct >= 10
            else "decreasing"
            if half_change_pct <= -10
            else "stable"
        )
        kpi["trend"] = {
            "direction": direction,
            "half_shift_pct": half_change_pct,
            "slope": slope,
        }
        if direction != "stable":
            patterns.append(
                {
                    "kind": "trend",
                    "severity": "warn" if direction == "decreasing" else "ok",
                    "metric": col,
                    "title": f"{direction.title()} trend in {col}",
                    "detail": (
                        f"Second half averages {round(second_avg, 2)} vs {round(first_avg, 2)} "
                        f"in first half ({half_change_pct:+.1f}%)."
                    ),
                }
            )

    # 1b. Leader vs Runner-Up Lead Gap (for ranked comparisons)
    if len(sorted_pairs) >= 2 and sorted_pairs[1][1] > 0:
        second_lbl, second_val = sorted_pairs[1]
        lead_ratio = round(top_val / second_val, 2)
        lead_gap_pct = round(((top_val - second_val) / abs(second_val)) * 100, 1)
        kpi["lead_gap"] = {
            "leader": top_lbl,
            "leader_value": round(top_val, 2),
            "runner_up": second_lbl,
            "runner_up_value": round(second_val, 2),
            "lead_ratio_x": lead_ratio,
            "lead_gap_pct": lead_gap_pct,
        }
        if lead_gap_pct >= 40:
            patterns.append(
                {
                    "kind": "dominance",
                    "severity": "info",
                    "metric": col,
                    "title": f"Strong leader gap in {col}: {top_lbl} ({lead_ratio}x #2)",
                    "detail": (
                        f"{top_lbl} ({top_val:,.2f}) leads runner-up {second_lbl} ({second_val:,.2f}) "
                        f"by +{lead_gap_pct}%."
                    ),
                }
            )

    # 2. Pareto / Top Concentration Pattern + HHI index
    if total > 0 and len(sorted_pairs) >= 5 and all(v >= 0 for _, v in sorted_pairs):
        top1_share = round((top_val / total) * 100, 1)
        top3_names = [lbl for lbl, _ in sorted_pairs[:3]]
        top3_share = round((sum(v for _, v in sorted_pairs[:3]) / total) * 100, 1)
        hhi = round(sum(((v / total) * 100) ** 2 for _, v in sorted_pairs))
        level = (
            "high"
            if top1_share >= 45 or top3_share >= 75 or hhi >= 2500
            else "moderate"
            if top3_share >= 50 or hhi >= 1500
            else "balanced"
        )
        kpi["pareto"] = {
            "top1_share_pct": top1_share,
            "top3_share_pct": top3_share,
            "top3_labels": top3_names,
            "hhi": hhi,
            "concentration": level,
        }
        if level in {"high", "moderate"}:
            patterns.append(
                {
                    "kind": "concentration",
                    "severity": "warn" if level == "high" else "info",
                    "metric": col,
                    "title": f"{level.title()} Pareto concentration on {col} (HHI {hhi})",
                    "detail": (
                        f"Top 1 ({top_lbl}) holds {top1_share}% and top 3 ({', '.join(top3_names)}) "
                        f"account for {top3_share}% of total {col}."
                    ),
                }
            )

    # 3. Outlier / Anomaly Detection (Z-score & IQR fence)
    outliers: list[dict[str, Any]] = []
    if len(vals) >= 4 and sd > 0:
        upper_fence = p75 + 1.5 * iqr
        lower_fence = p25 - 1.5 * iqr
        for lbl, v in sorted_pairs:
            z = round((v - avg) / sd, 2)
            if abs(z) >= 1.8 or (iqr > 0 and (v > upper_fence or v < lower_fence)):
                mult = round(v / med, 2) if med != 0 else 0.0
                outliers.append({"label": lbl, "value": round(v, 2), "z_score": z, "vs_median_x": mult})
        if outliers:
            kpi["outliers"] = outliers[:5]
            top_out = outliers[0]
            patterns.append(
                {
                    "kind": "outlier",
                    "severity": "warn",
                    "metric": col,
                    "title": f"Anomaly detected in {col}: {top_out['label']}",
                    "detail": (
                        f"{top_out['label']} ({top_out['value']:,.2f}) deviates significantly "
                        f"(z={top_out['z_score']:+.2f}, {top_out['vs_median_x']}x median)."
                    ),
                }
            )

    # 4. Volatility Signal
    if len(vals) >= 3 and cv_pct >= 50:
        patterns.append(
            {
                "kind": "dispersion",
                "severity": "info",
                "metric": col,
                "title": f"High spread / volatility in {col} (CV {cv_pct}%)",
                "detail": f"Values span from {round(sorted_vals[0], 2):,.2f} to {round(sorted_vals[-1], 2):,.2f} around median {med:,.2f}.",
            }
        )

    return kpi, patterns


def _compute_correlations(
    rows: list[dict[str, Any]],
    numeric_cols: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    corrs: list[dict[str, Any]] = []
    patterns: list[dict[str, Any]] = []
    for i in range(len(numeric_cols)):
        for j in range(i + 1, len(numeric_cols)):
            c1, c2 = numeric_cols[i], numeric_cols[j]
            xs: list[float] = []
            ys: list[float] = []
            for r in rows:
                v1, v2 = r.get(c1), r.get(c2)
                if _is_number(v1) and _is_number(v2):
                    xs.append(float(v1))
                    ys.append(float(v2))
            r_val = _pearson_r(xs, ys)
            if r_val is None:
                continue
            strength = "strong" if abs(r_val) >= 0.7 else "moderate" if abs(r_val) >= 0.4 else "weak"
            entry = {"col_a": c1, "col_b": c2, "pearson_r": r_val, "strength": strength}
            corrs.append(entry)
            if abs(r_val) >= 0.7:
                rel = "positive" if r_val > 0 else "inverse"
                patterns.append(
                    {
                        "kind": "correlation",
                        "severity": "ok" if r_val > 0 else "info",
                        "metric": f"{c1} vs {c2}",
                        "title": f"Strong {rel} correlation: {c1} & {c2} (r={r_val})",
                        "detail": f"{c1} and {c2} move strongly {'together' if r_val > 0 else 'in opposite directions'} across {len(xs)} rows.",
                    }
                )
    return corrs, patterns


def _audit_quality(rows: list[dict[str, Any]], label_col: str | None) -> dict[str, Any]:
    if not rows:
        return {"completeness_pct": 100.0, "null_cells": 0, "duplicate_labels": 0}
    cols = list(rows[0].keys())
    total_cells = len(rows) * max(len(cols), 1)
    null_cells = sum(1 for r in rows for c in cols if r.get(c) is None or r.get(c) == "")
    completeness = round(((total_cells - null_cells) / total_cells) * 100, 1) if total_cells else 100.0

    dup_count = 0
    if label_col:
        seen: set[str] = set()
        for r in rows:
            val = str(r.get(label_col, ""))
            if val in seen:
                dup_count += 1
            seen.add(val)

    return {
        "completeness_pct": completeness,
        "null_cells": null_cells,
        "duplicate_labels": dup_count,
    }


def _summarize_rows(rows: list[dict[str, Any]], label: str, source_type: str = "") -> dict[str, Any]:
    """Compute descriptive stats, pattern judgments, correlations, and quality audit."""
    columns = list(rows[0].keys()) if rows else []
    numeric_cols = [
        col
        for col in columns
        if not _is_id_column(col) and any(_is_number(r.get(col)) for r in rows)
    ]
    label_col = _pick_label_col(rows, set(numeric_cols))

    numeric_kpis: dict[str, Any] = {}
    patterns: list[dict[str, Any]] = []
    for col in numeric_cols:
        kpi, col_patterns = _analyze_metric(rows, col, label_col)
        if kpi:
            numeric_kpis[col] = kpi
            for p in col_patterns:
                patterns.append({"source": label, **p})

    corrs, corr_patterns = _compute_correlations(rows, numeric_cols[:6])
    for p in corr_patterns:
        patterns.append({"source": label, **p})

    quality = _audit_quality(rows, label_col)
    if quality["null_cells"] > 0:
        patterns.append(
            {
                "source": label,
                "kind": "quality",
                "severity": "warn",
                "metric": "completeness",
                "title": f"Data completeness {quality['completeness_pct']}%",
                "detail": f"Detected {quality['null_cells']} empty/null cell(s) across {len(rows)} rows.",
            }
        )

    return {
        "source": label,
        "source_type": source_type,
        "row_count": len(rows),
        "columns": columns,
        "numeric_kpis": numeric_kpis,
        "correlations": corrs,
        "data_quality": quality,
        "patterns": patterns,
    }


def _extract_text_themes(hits: list[dict[str, Any]]) -> list[str]:
    theme_keywords = {
        "shipping/delay": ("delay", "delayed", "shipping", "late", "slow"),
        "quality/defect": ("broken", "defect", "damaged", "issue", "problem", "fail"),
        "pricing/cost": ("price", "expensive", "cost", "refund", "discount"),
        "positive": ("fast", "great", "good", "excellent", "resolved"),
    }
    counts: dict[str, int] = {}
    for h in hits:
        txt = str(h.get("text", "")).lower()
        for theme, words in theme_keywords.items():
            if any(w in txt for w in words):
                counts[theme] = counts.get(theme, 0) + 1
    return [f"{k} ({v} hit{'s' if v > 1 else ''})" for k, v in sorted(counts.items(), key=lambda x: -x[1])]


def _build_decisions(
    layer_summaries: dict[str, Any],
    all_hits: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Synthesize actionable business decisions from KPIs, Pareto, outliers, correlations, and cross-DB totals."""
    decisions: list[dict[str, Any]] = []
    decision_patterns: list[dict[str, Any]] = []

    tabular_totals: list[tuple[str, str, float]] = []
    for layer in layer_summaries.values():
        src = layer.get("source", "Source")
        kpis = layer.get("numeric_kpis", {}) or {}
        if layer.get("source_type") in {"structured", "semi_structured"} and kpis:
            primary_col, primary_kpi = next(iter(kpis.items()))
            tabular_totals.append((src, primary_col, float(primary_kpi.get("sum", 0.0))))

            pareto = primary_kpi.get("pareto")
            if pareto and pareto.get("concentration") == "high":
                top_name = (primary_kpi.get("top_item") or {}).get("label", "Top item")
                runners = [lbl for lbl in (pareto.get("top3_labels") or [])[1:3]]
                runners_txt = ", ".join(runners) if runners else "secondary items"
                dec = (
                    f"Diversify dependency on {top_name} ({pareto['top1_share_pct']}% of {primary_col}, HHI {pareto.get('hhi', 0)}): "
                    f"protect stock/retention for {top_name} while running targeted promotions on {runners_txt}."
                )
                decisions.append(
                    {
                        "priority": "high",
                        "source": src,
                        "category": "Concentration Risk",
                        "decision": dec,
                        "metric": primary_col,
                    }
                )
                decision_patterns.append(
                    {
                        "source": src,
                        "kind": "decision",
                        "severity": "warn",
                        "metric": primary_col,
                        "title": f"Decision — De-risk concentration on {top_name}",
                        "detail": dec,
                    }
                )

            outliers = primary_kpi.get("outliers") or []
            if outliers:
                top_out = outliers[0]
                dec = (
                    f"Audit & replicate outlier '{top_out['label']}' ({top_out['value']:,.2f}, "
                    f"{top_out['vs_median_x']}x median): verify whether driven by repeatable demand or a one-off bulk order before forecasting."
                )
                decisions.append(
                    {
                        "priority": "medium",
                        "source": src,
                        "category": "Outlier Action",
                        "decision": dec,
                        "metric": primary_col,
                    }
                )
                decision_patterns.append(
                    {
                        "source": src,
                        "kind": "decision",
                        "severity": "info",
                        "metric": primary_col,
                        "title": f"Decision — Audit & replicate {top_out['label']}",
                        "detail": dec,
                    }
                )

            lead_gap = primary_kpi.get("lead_gap")
            if lead_gap and lead_gap.get("lead_gap_pct", 0) >= 60 and not outliers:
                dec = (
                    f"Bundle or cross-sell runner-up '{lead_gap['runner_up']}' with leader '{lead_gap['leader']}' "
                    f"to lift mid-tier conversion and narrow the +{lead_gap['lead_gap_pct']}% lead gap."
                )
                decisions.append(
                    {
                        "priority": "medium",
                        "source": src,
                        "category": "Portfolio Growth",
                        "decision": dec,
                        "metric": primary_col,
                    }
                )

            for corr in layer.get("correlations") or []:
                if corr.get("strength") == "strong":
                    dec = (
                        f"Use {corr['col_a']} as a direct lever for {corr['col_b']} (Pearson r={corr['pearson_r']}): "
                        f"changing {corr['col_a']} reliably moves {corr['col_b']}."
                    )
                    decisions.append(
                        {
                            "priority": "medium",
                            "source": src,
                            "category": "Operational Lever",
                            "decision": dec,
                            "metric": f"{corr['col_a']} vs {corr['col_b']}",
                        }
                    )
                    break

    if len(tabular_totals) >= 2:
        ranked = sorted(tabular_totals, key=lambda x: x[2], reverse=True)
        grand_total = sum(x[2] for x in ranked if x[2] > 0)
        top_src, top_col, top_sum = ranked[0]
        low_src, low_col, low_sum = ranked[-1]
        share_pct = round((top_sum / grand_total) * 100, 1) if grand_total > 0 else 0.0
        dec = (
            f"Allocate primary focus to {top_src} ({top_col}: {top_sum:,.2f}, {share_pct}% of combined queried volume) "
            f"and benchmark under-performing channels against {low_src} ({low_col}: {low_sum:,.2f})."
        )
        decisions.insert(
            0,
            {
                "priority": "high",
                "source": "Cross-Source",
                "category": "Resource Allocation",
                "decision": dec,
                "metric": top_col,
            },
        )
        decision_patterns.insert(
            0,
            {
                "source": "Cross-Source",
                "kind": "decision",
                "severity": "ok",
                "metric": "allocation",
                "title": f"Executive Decision — Prioritize {top_src} ({share_pct}% share)",
                "detail": dec,
            },
        )

    if tabular_totals and all_hits:
        themes = _extract_text_themes(all_hits)
        if themes:
            dec = (
                f"Align quantitative top performers with unstructured customer evidence ({', '.join(themes)}) "
                "to confirm high-revenue items don't carry hidden fulfillment or refund complaints."
            )
            decisions.append(
                {
                    "priority": "info",
                    "source": "Unstructured + Tabular",
                    "category": "Customer Experience Check",
                    "decision": dec,
                    "metric": "semantic_themes",
                }
            )

    return decisions[:8], decision_patterns[:6]


def analytics_node(state: AgentState) -> dict[str, Any]:
    """Analyze retrieved results and judge statistical/cross-source patterns."""
    db_results = state.get("db_results", {})
    layer_summaries: dict[str, Any] = {}
    text_highlights: list[str] = []
    all_patterns: list[dict[str, Any]] = []
    all_hits: list[dict[str, Any]] = []

    for key, payload in db_results.items():
        stype = payload.get("source_type") or key
        label = payload.get("display_name") or payload.get("source_name") or key

        if stype in {"structured", "semi_structured"}:
            rows = payload.get("rows", [])
            if rows:
                summary = _summarize_rows(rows, label, source_type=stype)
                layer_summaries[key] = summary
                all_patterns.extend(summary.get("patterns", []))
            else:
                layer_summaries[key] = {
                    "source": label,
                    "source_type": stype,
                    "row_count": 0,
                    "numeric_kpis": {},
                    "patterns": [],
                }
        elif stype == "unstructured":
            hits = payload.get("hits", [])
            all_hits.extend(hits)
            highlights = []
            for h in hits[:5]:
                snippet = str(h.get("text", ""))[:180]
                line = f"[{label} · {h.get('source_entity')}/{h.get('source_doc_id')}] {snippet}"
                highlights.append(line)
                text_highlights.append(line)
            themes = _extract_text_themes(hits)
            layer_summaries[key] = {
                "source": label,
                "source_type": "unstructured",
                "chunk_count": len(hits),
                "highlights": highlights,
                "themes": themes,
            }
            if themes:
                all_patterns.append(
                    {
                        "source": label,
                        "kind": "text_theme",
                        "severity": "info",
                        "metric": "semantic_hits",
                        "title": f"Recurring text themes in {label}",
                        "detail": "Detected themes: " + ", ".join(themes),
                    }
                )

    cross_source_findings: list[str] = []
    tabular_layers = [
        v for v in layer_summaries.values() if v.get("source_type") in {"structured", "semi_structured"}
    ]
    if len(tabular_layers) >= 2:
        ranked_by_rows = sorted(tabular_layers, key=lambda x: x.get("row_count", 0), reverse=True)
        cross_source_findings.append(
            f"Queried {len(tabular_layers)} tabular/document sources; largest result set is "
            f"{ranked_by_rows[0]['source']} ({ranked_by_rows[0]['row_count']} rows)."
        )
        all_patterns.append(
            {
                "source": "Cross-Source",
                "kind": "cross_source",
                "severity": "info",
                "metric": "coverage",
                "title": "Cross-source volume comparison",
                "detail": " · ".join(f"{layer_info['source']}: {layer_info['row_count']} rows" for layer_info in ranked_by_rows),
            }
        )
    if tabular_layers and all_hits:
        themes = _extract_text_themes(all_hits)
        if themes:
            cross_source_findings.append(
                f"Unstructured evidence complements quantitative metrics with themes: {', '.join(themes)}."
            )

    decisions, decision_patterns = _build_decisions(layer_summaries, all_hits)
    all_patterns = decision_patterns + all_patterns
    if decisions:
        cross_source_findings.append(f"Primary Decision: {decisions[0]['decision']}")

    analytics_summary = {
        "layers": layer_summaries,
        "text_highlights": text_highlights,
        "patterns": all_patterns,
        "decisions": decisions,
        "cross_source_findings": cross_source_findings,
    }

    return {
        "analytics_summary": analytics_summary,
        "step_count": state.get("step_count", 0) + 1,
        "agent_trace": add_trace(
            state,
            agent="Analytics",
            action="compute_kpis_and_patterns",
            detail=f"Analyzed {len(layer_summaries)} source(s); detected {len(all_patterns)} pattern(s).",
        ),
    }
