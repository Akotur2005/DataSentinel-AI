"""Visualization Agent: builds clean interactive Plotly chart specs from retrieved rows."""

import json
from typing import Any

import plotly.graph_objects as go

from datasentinel.agents.state import AgentState, add_trace


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _build_plotly_spec(rows: list[dict[str, Any]], title: str) -> dict[str, Any] | None:
    """Create a clean Plotly bar or line chart spec without heavy default template bloat."""
    if not rows or len(rows) < 2:
        return None

    columns = list(rows[0].keys())
    numeric_cols = [
        c
        for c in columns
        if not c.lower().endswith(("_id", "number", "code", "_no", "_key"))
        and c.lower() not in {"id", "score", "year", "month", "day"}
        and any(_is_number(r.get(c)) for r in rows)
    ]
    if not numeric_cols:
        return None

    non_numeric_cols = [c for c in columns if c not in numeric_cols]
    x_col = non_numeric_cols[0] if non_numeric_cols else columns[0]
    y_col = numeric_cols[0]

    is_time_series = any(k in x_col.lower() for k in ("date", "month", "week", "year", "time", "period"))
    sample_rows = rows[:20]
    x_vals = [str(r.get(x_col, "")) for r in sample_rows]
    y_vals = [float(r[y_col]) if _is_number(r.get(y_col)) else 0.0 for r in sample_rows]

    if is_time_series:
        trace = go.Scatter(x=x_vals, y=y_vals, mode="lines+markers", name=y_col)
    else:
        trace = go.Bar(x=x_vals, y=y_vals, name=y_col)

    fig = go.Figure(data=[trace])
    fig.update_layout(
        title=title,
        xaxis_title=x_col,
        yaxis_title=y_col,
        margin=dict(l=40, r=20, t=40, b=40),
    )
    spec = json.loads(fig.to_json())
    if isinstance(spec.get("layout"), dict):
        spec["layout"].pop("template", None)
    return spec


def visualization_node(state: AgentState) -> dict[str, Any]:
    """Generate Plotly chart specifications across all chartable queried sources."""
    db_results = state.get("db_results", {})
    charts: list[dict[str, Any]] = []
    chart_sources: list[str] = []

    for key, layer_data in db_results.items():
        stype = layer_data.get("source_type") or (key if key in {"structured", "semi_structured", "unstructured"} else "")
        label = layer_data.get("display_name") or layer_data.get("source_name") or key
        title = f"{label}: {state.get('question', 'Analysis Chart')[:55]}"

        if stype in {"structured", "semi_structured"}:
            rows = layer_data.get("rows", [])
        elif stype == "unstructured":
            hits = layer_data.get("hits", []) or []
            rows = [
                {
                    "Document": str(h.get("title") or h.get("source_doc_id") or f"Doc {i + 1}")[:48],
                    "RelevancePct": round(max(0.0, (1.0 - float(h.get("score") or 0.0)) * 100.0), 1),
                }
                for i, h in enumerate(hits)
            ]
        else:
            continue

        spec = _build_plotly_spec(rows, title=title)
        if spec is not None:
            charts.append(
                {
                    "source_id": layer_data.get("source_id", key),
                    "source_type": stype,
                    "source_name": label,
                    **spec,
                }
            )
            chart_sources.append(label)

    tabular_charts = [c for c in charts if c.get("source_type") in {"structured", "semi_structured"}]
    if len(tabular_charts) >= 2:
        summary_rows = [
            {
                "Source": c.get("source_name", "Source"),
                "PrimaryMetricTotal": round(
                    sum(float(v) for v in (c.get("data", [{}])[0].get("y") or []) if _is_number(v)),
                    2,
                ),
            }
            for c in tabular_charts
        ]
        inter_spec = _build_plotly_spec(
            summary_rows,
            title="Cross-Source Interconnection: Combined Comparison",
        )
        if inter_spec is not None:
            charts.append(
                {
                    "source_id": "cross-source-interconnection",
                    "source_type": "cross_source",
                    "source_name": "Cross-Source Interconnection",
                    **inter_spec,
                }
            )
            chart_sources.append("Cross-Source Interconnection")

    chart_spec = charts[0] if charts else None

    return {
        "chart_spec": chart_spec,
        "charts": charts,
        "step_count": state.get("step_count", 0) + 1,
        "agent_trace": add_trace(
            state,
            agent="Visualization",
            action="create_plotly_chart",
            status="ok" if chart_spec else "skipped",
            detail=(
                f"Generated {len(charts)} chart(s) from: {', '.join(chart_sources)}."
                if chart_spec
                else "No multi-row numeric series to chart."
            ),
        ),
    }
