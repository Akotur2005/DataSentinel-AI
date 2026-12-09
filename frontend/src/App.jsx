import { useEffect, useState } from "react";
import { api } from "./api";

const PUBLIC_STRUCTURED_SAMPLE = {
  name: "RNAcentral Public Read-Only PostgreSQL",
  uri: "postgres://reader:NWDMCE5xdipIjRrp@hh-pgsql-public.ebi.ac.uk:5432/pfmegrnargs",
};

const SAMPLE_QUESTIONS = [
  { label: "Compare metrics overall across all sources", target: "auto" },
  { label: "Analyze trends, Pareto dominance & anomalies across sources", target: "auto" },
  { label: "Search customer feedback & policy notes", target: "unstructured" },
  { label: "DROP TABLE Orders;", target: "structured" },
  { label: "Show system status, schemas, and query logs", target: "admin" },
];

function formatNum(val) {
  if (typeof val !== "number" || Number.isNaN(val)) return String(val ?? "");
  if (Number.isInteger(val)) return val.toLocaleString("en-US");
  return val.toLocaleString("en-US", { maximumFractionDigits: 2 });
}

function downloadCsv(rows, columns, filename) {
  const esc = (val) => {
    const str = typeof val === "object" && val !== null ? JSON.stringify(val) : String(val ?? "");
    return `"${str.replace(/"/g, '""')}"`;
  };
  const header = columns.map(esc).join(",");
  const body = rows.map((r) => columns.map((c) => esc(r?.[c])).join(",")).join("\n");
  const blob = new Blob([`${header}\n${body}`], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${filename || "datasentinel_export"}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

function DataTable({ rows, emptyText = "No rows returned.", exportName = "" }) {
  if (!rows || rows.length === 0) {
    return <p className="card-sub">{emptyText}</p>;
  }
  const colSet = new Set();
  rows.slice(0, 25).forEach((r) => {
    if (r && typeof r === "object") {
      Object.keys(r).forEach((k) => colSet.add(k));
    }
  });
  const columns = Array.from(colSet);
  return (
    <div>
      {exportName && (
        <div className="topbar" style={{ marginBottom: 6 }}>
          <span className="card-sub" style={{ marginTop: 0 }}>
            Showing {rows.length} row(s) · {columns.length} columns
          </span>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => downloadCsv(rows, columns, exportName)}
          >
            Export CSV
          </button>
        </div>
      )}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              {columns.map((col) => (
                <th key={col}>{col}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, idx) => (
              <tr key={idx}>
                {columns.map((col) => {
                  const v = row?.[col];
                  const text =
                    typeof v === "object" && v !== null
                      ? Array.isArray(v)
                        ? `[${v.length} items] ${JSON.stringify(v).slice(0, 80)}`
                        : JSON.stringify(v).slice(0, 90)
                      : String(v ?? "");
                  return (
                    <td key={col} title={typeof v === "object" && v !== null ? JSON.stringify(v) : text}>
                      {text}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function renderInlineText(text) {
  const parts = String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return <strong key={idx}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      return <code key={idx}>{part.slice(1, -1)}</code>;
    }
    return part;
  });
}

function splitExecutiveAnswer(text) {
  const raw = String(text || "").trim();
  if (!raw.startsWith("Direct Answer\n")) {
    return { executive: raw, details: "" };
  }
  const rest = raw.slice("Direct Answer\n".length);
  const markerMatch = rest.match(
    /\n\n(?=(?:Included Sources|Not Included|Structured Source|Semi-Structured Source|Unstructured Source|Pattern Judgments)\b)/
  );
  if (!markerMatch || markerMatch.index === undefined) {
    return { executive: rest.trim(), details: "" };
  }
  return {
    executive: rest.slice(0, markerMatch.index).trim(),
    details: rest.slice(markerMatch.index + 2).trim(),
  };
}

function FormattedAnswer({ text }) {
  const normalized = String(text || "")
    .replace(/\s+(#{1,4}\s+)/g, "\n\n$1")
    .replace(/\s+(\*\s+\*\*)/g, "\n$1");
  const lines = normalized.split(/\r?\n/);

  return (
    <div className="formatted-answer">
      {lines.map((rawLine, idx) => {
        const line = rawLine.trim();
        if (!line) return <div key={idx} className="answer-spacer" />;

        if (/^#{1,4}\s+/.test(line)) {
          return (
            <div key={idx} className="answer-heading">
              {renderInlineText(line.replace(/^#{1,4}\s+/, ""))}
            </div>
          );
        }
        if (/^(Direct Answer|Included Sources|Not Included|Structured Source|Semi-Structured Source|Unstructured Source|System Status Overview|Pattern Judgments)/.test(line)) {
          return (
            <div key={idx} className="answer-heading">
              {renderInlineText(line)}
            </div>
          );
        }
        if (line.startsWith("KPIs:")) {
          return (
            <div key={idx} className="answer-kpi">
              {renderInlineText(line)}
            </div>
          );
        }
        if (/^(\*|-)\s+/.test(line)) {
          return (
            <div key={idx} className="answer-item">
              <span className="answer-bullet">•</span>
              <span>{renderInlineText(line.replace(/^(\*|-)\s+/, ""))}</span>
            </div>
          );
        }
        if (/^\d+\.\s+/.test(line)) {
          return (
            <div key={idx} className="answer-item">
              {renderInlineText(line)}
            </div>
          );
        }
        return (
          <div key={idx} className="answer-line">
            {renderInlineText(line)}
          </div>
        );
      })}
    </div>
  );
}

function KpiCards({ analyticsSummary }) {
  const layers = Object.entries(analyticsSummary?.layers || {});
  const cards = [];
  for (const [key, layer] of layers) {
    const kpis = Object.entries(layer?.numeric_kpis || {});
    for (const [metric, stats] of kpis) {
      cards.push({
        id: `${key}-${metric}`,
        kind: "numeric",
        source: layer.source || key,
        sourceType: layer.source_type || "",
        rowCount: layer.row_count ?? 0,
        metric,
        stats,
      });
    }
    if (layer?.source_type === "unstructured") {
      cards.push({
        id: `${key}-vector`,
        kind: "unstructured",
        source: layer.source || key,
        chunkCount: layer.chunk_count ?? 0,
        themes: layer.themes || [],
        topHighlight: (layer.highlights || [])[0] || "Semantic document store",
      });
    }
  }
  if (cards.length === 0) {
    return <p className="card-sub">No KPI metrics computed for this query.</p>;
  }
  return (
    <div className="kpi-grid">
      {cards.map((c) => {
        if (c.kind === "unstructured") {
          return (
            <div key={c.id} className="kpi-card">
              <div className="kpi-title">
                <span>Semantic Search</span>
                <span className="badge active">{c.source}</span>
              </div>
              <div className="kpi-main">{c.chunkCount} Match(es)</div>
              <div className="kpi-meta">
                {c.themes.length > 0 ? `Themes: ${c.themes.join(", ")}` : "Unstructured vector text hits"}
              </div>
              <div className="kpi-submeta">
                <span className="badge ok">unstructured vector</span> · {c.topHighlight.slice(0, 75)}
              </div>
            </div>
          );
        }
        const vol = c.stats.volatility || "stable";
        const volBadge = vol === "high" ? "blocked" : "active";
        return (
          <div key={c.id} className="kpi-card">
            <div className="kpi-title">
              <span>{c.metric}</span>
              <span className="badge active">{c.source}</span>
            </div>
            <div className="kpi-main">Total: {formatNum(c.stats.sum)}</div>
            <div className="kpi-meta">
              Avg: {formatNum(c.stats.mean)} · Median: {formatNum(c.stats.median)} · Range:{" "}
              {formatNum(c.stats.min)} – {formatNum(c.stats.max)}
            </div>
            <div className="kpi-submeta">
              StdDev: {formatNum(c.stats.std_dev)} ·{" "}
              <span className={`badge ${volBadge}`}>{vol} volatility</span>
              {c.stats.top_item?.label ? ` · Top: ${c.stats.top_item.label}` : ""}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function DeepAnalysisPanel({ analyticsSummary }) {
  const patterns = analyticsSummary?.patterns || [];
  const crossFindings = analyticsSummary?.cross_source_findings || [];
  const layers = Object.entries(analyticsSummary?.layers || {});

  const allCorrelations = [];
  const qualityRows = [];
  for (const [key, layer] of layers) {
    const srcName = layer.source || key;
    for (const corr of layer.correlations || []) {
      allCorrelations.push({ source: srcName, ...corr });
    }
    if (layer.data_quality) {
      qualityRows.push({
        source: srcName,
        sourceType: layer.source_type || "",
        rowCount: layer.row_count ?? 0,
        ...layer.data_quality,
      });
    }
  }

  if (patterns.length === 0 && crossFindings.length === 0 && allCorrelations.length === 0 && qualityRows.length === 0) {
    return <p className="card-sub">No deep statistical patterns or quality findings computed for this query.</p>;
  }

  return (
    <div className="analysis-section">
      {patterns.length > 0 && (
        <div>
          <div className="card-label">Pattern Judgments ({patterns.length})</div>
          <div className="pattern-grid">
            {patterns.map((p, idx) => (
              <div key={`${p.source}-${p.kind}-${idx}`} className={`pattern-card ${p.severity || "info"}`}>
                <div className="pattern-header">
                  <span className="pattern-title">{p.title}</span>
                  <span className={`badge ${p.severity === "warn" ? "blocked" : "active"}`}>
                    {p.source} · {p.kind}
                  </span>
                </div>
                <div className="pattern-detail">{p.detail}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {crossFindings.length > 0 && (
        <div>
          <div className="card-label">Cross-Source Comparison</div>
          <div className="corr-list">
            {crossFindings.map((item, idx) => (
              <div key={idx} className="corr-item">
                <span>{item}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {allCorrelations.length > 0 && (
        <div>
          <div className="card-label">Metric Correlations (Pearson r)</div>
          <div className="corr-list">
            {allCorrelations.map((c, idx) => (
              <div key={`${c.source}-${c.col_a}-${c.col_b}-${idx}`} className="corr-item">
                <span>
                  <strong>{c.source}</strong>: {c.col_a} vs {c.col_b}
                </span>
                <span className={`badge ${Math.abs(c.pearson_r) >= 0.7 ? "active" : ""}`}>
                  r = {c.pearson_r} ({c.strength})
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {qualityRows.length > 0 && (
        <div>
          <div className="card-label">Data Quality & Completeness Audit</div>
          <div className="corr-list">
            {qualityRows.map((q) => (
              <div key={q.source} className="corr-item">
                <span>
                  <strong>{q.source}</strong> ({q.rowCount} rows)
                </span>
                <span>
                  Completeness: {q.completeness_pct}% · Null cells: {q.null_cells} · Duplicate labels:{" "}
                  {q.duplicate_labels}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function VisualChartCard({ chart }) {
  const trace = chart?.data?.[0];
  const xVals = trace?.x || [];
  const yVals = (trace?.y || []).map((v) => Number(v) || 0);
  const [chartType, setChartType] = useState(trace?.type === "scatter" ? "line" : "bar");
  const [hoveredIdx, setHoveredIdx] = useState(null);
  if (xVals.length === 0 || yVals.length === 0) return null;

  const width = 640;
  const height = 240;
  const padL = 58;
  const padR = 18;
  const padT = 22;
  const padB = 56;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const maxY = Math.max(...yVals, 1);
  const isLine = chartType === "line";
  const barGap = 6;
  const stepW = plotW / Math.max(xVals.length, 1);
  const barW = Math.max(8, Math.min(44, stepW - barGap));

  const title = chart?.layout?.title?.text || chart?.source_name || "Analysis Chart";
  const xTitle = chart?.layout?.xaxis?.title?.text || "";
  const yTitle = chart?.layout?.yaxis?.title?.text || trace?.name || "";

  const linePoints = xVals
    .map((_, idx) => {
      const cx = padL + idx * stepW + stepW / 2;
      const cy = padT + plotH - (yVals[idx] / maxY) * plotH;
      return `${cx},${cy}`;
    })
    .join(" ");

  return (
    <div className="chart-card">
      <div className="topbar" style={{ marginBottom: 6 }}>
        <div>
          <div style={{ fontWeight: 700, fontSize: "0.9rem" }}>{title}</div>
          <div className="card-sub" style={{ marginTop: 0 }}>
            {hoveredIdx !== null
              ? `${xVals[hoveredIdx]}: ${formatNum(yVals[hoveredIdx])}`
              : `${yTitle} by ${xTitle} (${xVals.length} pts)`}
          </div>
        </div>
        <div className="meta-row" style={{ marginBottom: 0 }}>
          <button
            type="button"
            className={`btn-chip-toggle ${chartType === "bar" ? "included" : ""}`}
            onClick={() => setChartType("bar")}
          >
            Bar
          </button>
          <button
            type="button"
            className={`btn-chip-toggle ${chartType === "line" ? "included" : ""}`}
            onClick={() => setChartType("line")}
          >
            Line
          </button>
        </div>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} className="chart-svg">
        {[0, 0.25, 0.5, 0.75, 1].map((frac) => {
          const yPos = padT + plotH - frac * plotH;
          return (
            <g key={frac}>
              <line x1={padL} y1={yPos} x2={width - padR} y2={yPos} stroke="#273457" strokeDasharray="3,3" />
              <text x={padL - 6} y={yPos + 4} textAnchor="end" fontSize="10" fill="#98a6cc">
                {formatNum(Math.round(maxY * frac))}
              </text>
            </g>
          );
        })}

        {isLine ? (
          <>
            <polyline fill="none" stroke="#4f8cff" strokeWidth="2.5" points={linePoints} />
            {xVals.map((label, idx) => {
              const cx = padL + idx * stepW + stepW / 2;
              const cy = padT + plotH - (yVals[idx] / maxY) * plotH;
              return (
                <g
                  key={idx}
                  onMouseEnter={() => setHoveredIdx(idx)}
                  onMouseLeave={() => setHoveredIdx(null)}
                >
                  <circle cx={cx} cy={cy} r={hoveredIdx === idx ? 6 : 4} fill={hoveredIdx === idx ? "#4ade80" : "#60a5fa"}>
                    <title>{`${label}: ${formatNum(yVals[idx])}`}</title>
                  </circle>
                </g>
              );
            })}
          </>
        ) : (
          xVals.map((label, idx) => {
            const barH = Math.max(2, (yVals[idx] / maxY) * plotH);
            const xPos = padL + idx * stepW + (stepW - barW) / 2;
            const yPos = padT + plotH - barH;
            return (
              <g
                key={idx}
                onMouseEnter={() => setHoveredIdx(idx)}
                onMouseLeave={() => setHoveredIdx(null)}
              >
                <rect
                  x={xPos}
                  y={yPos}
                  width={barW}
                  height={barH}
                  rx="3"
                  fill={hoveredIdx === idx ? "#4ade80" : "#4f8cff"}
                >
                  <title>{`${label}: ${formatNum(yVals[idx])}`}</title>
                </rect>
              </g>
            );
          })
        )}

        {xVals.map((label, idx) => {
          const showLabel = xVals.length <= 10 || idx % Math.ceil(xVals.length / 8) === 0;
          if (!showLabel) return null;
          const cx = padL + idx * stepW + stepW / 2;
          const shortLbl = String(label).length > 10 ? `${String(label).slice(0, 9)}…` : String(label);
          return (
            <text
              key={idx}
              x={cx}
              y={height - 22}
              textAnchor="middle"
              fontSize="10"
              fill="#98a6cc"
            >
              {shortLbl}
            </text>
          );
        })}
      </svg>
    </div>
  );
}

function SchemaCards({ schemaData, kindLabel, loading, onRetry }) {
  if (loading) {
    return <p className="card-sub">Loading {kindLabel} schema...</p>;
  }
  if (!schemaData || !schemaData.entities) {
    return (
      <div className="meta-row">
        <span className="card-sub">No {kindLabel} schema available yet.</span>
        {onRetry && (
          <button type="button" className="btn-secondary" onClick={onRetry}>
            Retry
          </button>
        )}
      </div>
    );
  }
  const entries = Object.entries(schemaData.entities);
  const relationships = schemaData.relationships || [];
  return (
    <div className="scroll-box">
      {entries.length === 0 ? (
        <p className="card-sub">No tables/collections discovered.</p>
      ) : (
        entries.map(([entityName, cols]) => (
          <div key={entityName} className="schema-entity-card">
            <div className="schema-entity-title">
              <span>{entityName}</span>
              <span className="badge active">{cols.length} fields</span>
            </div>
            <div className="schema-cols">
              {cols.map((c, idx) => (
                <span key={idx} className="schema-col-pill">
                  <strong>{c.column || c.field}</strong>
                  <span className="schema-col-type">({c.type || c.types})</span>
                </span>
              ))}
            </div>
          </div>
        ))
      )}

      {relationships.length > 0 && (
        <div className="schema-entity-card" style={{ marginTop: 8 }}>
          <div className="schema-entity-title">
            <span>Foreign Key Relationships</span>
            <span className="badge ok">{relationships.length}</span>
          </div>
          <div className="schema-cols">
            {relationships.slice(0, 40).map((rel, idx) => (
              <span key={idx} className="schema-col-pill">
                {rel}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function SourceList({ sources, onToggle, onRemove }) {
  if (!sources || sources.length === 0) {
    return (
      <p className="card-sub" style={{ marginBottom: 8 }}>
        None connected yet
      </p>
    );
  }
  return (
    <div className="source-list">
      {sources.map((src) => (
        <div key={src.id} className={`source-item ${src.included ? "" : "paused"}`}>
          <div className="source-item-meta">
            <div className="source-item-title">
              <span>{src.name}</span>
              {src.department && <span className="badge active">{src.department}</span>}
              <span className={`badge ${src.included ? "ok" : "planned"}`}>
                {src.included ? "Agent: Yes" : "Agent: No"}
              </span>
            </div>
            <div className="source-item-uri" title={src.masked_uri}>
              {src.dialect || src.kind || src.table_name || src.source_type} · {src.masked_uri}
            </div>
          </div>
          <div className="source-item-actions">
            <button
              type="button"
              className={`btn-chip-toggle ${src.included ? "included" : ""}`}
              onClick={() => onToggle(src.id, !src.included)}
            >
              {src.included ? "Consider: Yes" : "Consider: No"}
            </button>
            <button
              type="button"
              className="btn-danger-mini"
              onClick={() => onRemove(src.id)}
            >
              Remove
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}

export default function App() {
  const [activeTab, setActiveTab] = useState("ask");
  const [status, setStatus] = useState(null);
  const [connections, setConnections] = useState(null);
  const [statusError, setStatusError] = useState("");

  // Unified "+ Add Database" form state
  const [addType, setAddType] = useState("structured");
  const [addName, setAddName] = useState("");
  const [addDept, setAddDept] = useState("");
  const [addUri, setAddUri] = useState("");
  const [addRoUri, setAddRoUri] = useState("");
  const [addTable, setAddTable] = useState("datasentinel_embeddings");
  const [addIncluded, setAddIncluded] = useState(true);
  const [ingestSemiSourceId, setIngestSemiSourceId] = useState("");
  const [ingestVecSourceId, setIngestVecSourceId] = useState("");
  const [ingestEntity, setIngestEntity] = useState("");
  const [customTextTitle, setCustomTextTitle] = useState("");
  const [customTextBody, setCustomTextBody] = useState("");
  const [connFeedback, setConnFeedback] = useState(null);

  // Ask Query (Phase 5 Multi-Agent)
  const [question, setQuestion] = useState("");
  const [askTarget, setAskTarget] = useState("auto");
  const [askLoading, setAskLoading] = useState(false);
  const [askResult, setAskResult] = useState(null);
  const [askError, setAskError] = useState("");
  const [askView, setAskView] = useState("overview"); // "overview" | "tables" | "charts" | "logs"

  // Dynamic Explorer & Schema
  const [explorerStructId, setExplorerStructId] = useState("");
  const [explorerSemiId, setExplorerSemiId] = useState("");
  const [selectedStructEntity, setSelectedStructEntity] = useState("");
  const [structRows, setStructRows] = useState([]);
  const [selectedSemiEntity, setSelectedSemiEntity] = useState("");
  const [semiDocs, setSemiDocs] = useState([]);
  const [semiPreviewError, setSemiPreviewError] = useState("");
  const [explorerSubTab, setExplorerSubTab] = useState("struct_semi"); // "struct_semi" | "unstructured"
  const [explorerVecId, setExplorerVecId] = useState("");
  const [vecChunks, setVecChunks] = useState([]);
  const [vecPreviewError, setVecPreviewError] = useState("");
  const [semiViewMode, setSemiViewMode] = useState("table"); // "table" | "json"
  const [schemaSubTab, setSchemaSubTab] = useState("schemas"); // "schemas" | "logs"
  const [structSchema, setStructSchema] = useState(null);
  const [semiSchema, setSemiSchema] = useState(null);
  const [schemaLoading, setSchemaLoading] = useState(false);
  const [logs, setLogs] = useState([]);
  const [metrics, setMetrics] = useState(null);

  const refreshAll = async () => {
    try {
      setStatusError("");
      const cData = await api.getConnections();
      setConnections(cData);

      const sData = await api.getStatus();
      setStatus(sData);

      const sSources = sData?.structured?.sources || [];
      const activeStructId =
        sSources.some((s) => s.id === explorerStructId) ? explorerStructId : (sSources[0]?.id || "");
      setExplorerStructId(activeStructId);

      const mSources = sData?.semi_structured?.sources || [];
      const activeSemiId =
        mSources.some((s) => s.id === explorerSemiId) ? explorerSemiId : (mSources[0]?.id || "");
      setExplorerSemiId(activeSemiId);

      const ingestSemiId =
        mSources.some((s) => s.id === ingestSemiSourceId) ? ingestSemiSourceId : (mSources[0]?.id || "");
      setIngestSemiSourceId(ingestSemiId);

      const vSources = sData?.unstructured?.sources || [];
      const activeVecId =
        vSources.some((s) => s.id === ingestVecSourceId) ? ingestVecSourceId : (vSources[0]?.id || "");
      setIngestVecSourceId(activeVecId);
      setExplorerVecId((prev) => (vSources.some((s) => s.id === prev) ? prev : (vSources[0]?.id || "")));

      const activeStructObj = sSources.find((s) => s.id === activeStructId);
      const structKeys = Object.keys(activeStructObj?.entities || sData?.structured?.entities || {});
      if (structKeys.length > 0 && !structKeys.includes(selectedStructEntity)) {
        setSelectedStructEntity(structKeys[0]);
      } else if (structKeys.length === 0) {
        setSelectedStructEntity("");
      }

      const activeSemiObj = mSources.find((s) => s.id === activeSemiId);
      const semiKeys = Object.keys(activeSemiObj?.entities || sData?.semi_structured?.entities || {});
      if (semiKeys.length > 0 && !semiKeys.includes(selectedSemiEntity)) {
        setSelectedSemiEntity(semiKeys[0]);
      } else if (semiKeys.length === 0) {
        setSelectedSemiEntity("");
      }

      const ingestSemiObj = mSources.find((s) => s.id === ingestSemiId);
      const ingestKeys = Object.keys(ingestSemiObj?.entities || sData?.semi_structured?.entities || {});
      if (ingestKeys.length > 0 && !ingestKeys.includes(ingestEntity)) {
        setIngestEntity(ingestKeys[0]);
      } else if (ingestKeys.length === 0) {
        setIngestEntity("");
      }
    } catch (err) {
      setStatusError(err.message);
    }
  };

  const loadLogs = async () => {
    try {
      const [logData, metricData] = await Promise.all([
        api.getQueryLogs(25),
        api.getMetrics(),
      ]);
      setLogs(logData.logs || []);
      setMetrics(metricData || null);
    } catch {
      // Ignore if backend unavailable
    }
  };

  const loadSchemas = async (sId = explorerStructId, mId = explorerSemiId) => {
    setSchemaLoading(true);
    try {
      const [sRes, mRes] = await Promise.allSettled([
        api.getStructuredSchema(sId),
        api.getSemiStructuredSchema(mId),
      ]);
      setStructSchema(sRes.status === "fulfilled" ? sRes.value : null);
      setSemiSchema(mRes.status === "fulfilled" ? mRes.value : null);
    } finally {
      setSchemaLoading(false);
    }
  };

  useEffect(() => {
    refreshAll();
    loadLogs();
  }, []);

  useEffect(() => {
    if (activeTab !== "explorer" || !selectedStructEntity) {
      setStructRows([]);
      return;
    }
    api
      .getStructuredPreview(selectedStructEntity, 15, explorerStructId)
      .then((d) => setStructRows(d.rows || []))
      .catch(() => setStructRows([]));
  }, [activeTab, selectedStructEntity, explorerStructId]);

  useEffect(() => {
    if (activeTab !== "explorer" || !selectedSemiEntity) {
      setSemiDocs([]);
      setSemiPreviewError("");
      return;
    }
    setSemiPreviewError("");
    api
      .getSemiStructuredPreview(selectedSemiEntity, 10, explorerSemiId)
      .then((d) => setSemiDocs(d.documents || []))
      .catch((err) => {
        setSemiDocs([]);
        setSemiPreviewError(err.message);
      });
  }, [activeTab, selectedSemiEntity, explorerSemiId]);

  useEffect(() => {
    if (activeTab !== "explorer" || !explorerVecId) {
      setVecChunks([]);
      setVecPreviewError("");
      return;
    }
    setVecPreviewError("");
    api
      .getUnstructuredPreview(15, explorerVecId)
      .then((d) => setVecChunks(d.chunks || []))
      .catch((err) => {
        setVecChunks([]);
        setVecPreviewError(err.message);
      });
  }, [activeTab, explorerVecId]);

  useEffect(() => {
    if (activeTab !== "schema") return;
    loadSchemas(explorerStructId, explorerSemiId);
    loadLogs();
  }, [activeTab, explorerStructId, explorerSemiId]);

  const handleToggleSource = async (sourceId, included) => {
    try {
      await api.toggleSource(sourceId, included);
      await refreshAll();
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleRemoveSource = async (sourceId) => {
    try {
      await api.removeSource(sourceId);
      setConnFeedback({ ok: true, text: `Disconnected source '${sourceId}'.` });
      await refreshAll();
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleTestSource = async (sourceType, uri, tableName) => {
    if (!uri.trim()) return;
    setConnFeedback(null);
    try {
      const res = await api.testConnection(sourceType, uri.trim(), tableName);
      if (sourceType === "vector") {
        setConnFeedback({
          ok: res.connected,
          text: res.connected
            ? `pgvector v${res.pgvector_version} connected! Table '${res.table_name}' has ${res.chunk_count} chunks.`
            : `Vector DB check failed: ${res.error}`,
        });
      } else {
        setConnFeedback({
          ok: res.connected,
          text: res.connected
            ? `Connection succeeded! Discovered ${res.table_count ?? res.entity_count ?? 0} entities.`
            : `Connection failed: ${res.error}`,
        });
      }
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleAddDatabase = async (e) => {
    e.preventDefault();
    setConnFeedback(null);
    const uri = addUri.trim();
    if (!uri) return;
    const defaultNames = {
      structured: "Structured Source",
      semi_structured: "Semi-Structured Source",
      vector: "Unstructured Vector DB",
    };
    const finalName = addName.trim() || defaultNames[addType];
    try {
      let res;
      if (addType === "structured") {
        res = await api.connectStructured(finalName, uri, addDept.trim(), addIncluded);
        setConnFeedback({
          ok: true,
          text: `Added Structured DB '${res.name}'${res.department ? ` (${res.department})` : ""} — ${res.dialect}, ${res.table_count} tables. Agent considers: ${res.included ? "Yes" : "No"}.`,
        });
      } else if (addType === "semi_structured") {
        res = await api.connectSemiStructured(finalName, uri, addDept.trim(), addIncluded);
        setConnFeedback({
          ok: true,
          text: `Added Semi-Structured DB '${res.name}'${res.department ? ` (${res.department})` : ""} — ${res.kind}, ${res.entity_count} collections. Agent considers: ${res.included ? "Yes" : "No"}.`,
        });
      } else {
        res = await api.connectVector({
          name: finalName,
          department: addDept.trim(),
          write_uri: uri,
          ro_uri: addRoUri.trim(),
          table_name: addTable.trim() || "datasentinel_embeddings",
          included: addIncluded,
        });
        setConnFeedback({
          ok: true,
          text: `Added Unstructured Vector DB '${res.name}'${res.department ? ` (${res.department})` : ""} — pgvector v${res.pgvector_version}, ${res.chunk_count} chunks. Agent considers: ${res.included ? "Yes" : "No"}.`,
        });
      }
      setAddName("");
      setAddDept("");
      setAddUri("");
      setAddRoUri("");
      await refreshAll();
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleIngestSemi = async () => {
    if (!ingestEntity) return;
    setConnFeedback(null);
    try {
      const res = await api.ingestVector({
        source_entity: ingestEntity,
        semi_source_id: ingestSemiSourceId || null,
        vector_source_id: ingestVecSourceId || null,
      });
      setConnFeedback({
        ok: true,
        text: `Indexed ${res.chunks_indexed} chunk(s) from '${res.source_entity}' into '${res.source_name || res.table_name}'.`,
      });
      await refreshAll();
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleIngestCustomText = async (e) => {
    e.preventDefault();
    if (!customTextBody.trim()) return;
    setConnFeedback(null);
    try {
      const res = await api.ingestVector({
        source_entity: "manual_notes",
        vector_source_id: ingestVecSourceId || null,
        records: [
          {
            id: `NOTE-${Date.now()}`,
            title: customTextTitle.trim() || "Manual Unstructured Note",
            text: customTextBody.trim(),
          },
        ],
      });
      setConnFeedback({
        ok: true,
        text: `Indexed ${res.chunks_indexed} chunk(s) into '${res.source_name || res.table_name}'.`,
      });
      setCustomTextTitle("");
      setCustomTextBody("");
      await refreshAll();
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleAsk = async (e, overrideQuestion, overrideTarget) => {
    if (e) e.preventDefault();
    const q = (overrideQuestion ?? question).trim();
    const tgt = overrideTarget ?? askTarget;
    if (!q) return;
    if (overrideQuestion) setQuestion(overrideQuestion);
    if (overrideTarget) setAskTarget(overrideTarget);

    setAskLoading(true);
    setAskError("");
    try {
      const result = await api.askQuestion(q, tgt);
      setAskResult(result);
      setAskView("overview");
      loadLogs();
    } catch (err) {
      setAskError(err.message);
    } finally {
      setAskLoading(false);
    }
  };

  const structSources =
    (status?.structured?.sources?.length ? status.structured.sources : connections?.structured?.sources) ||
    [];
  const semiSources =
    (status?.semi_structured?.sources?.length
      ? status.semi_structured.sources
      : connections?.semi_structured?.sources) || [];
  const vecSources =
    (status?.unstructured?.sources?.length
      ? status.unstructured.sources
      : connections?.unstructured?.sources) || [];
  const allSources = connections?.all_sources || [...structSources, ...semiSources, ...vecSources];
  const includedSources = connections?.included_sources || allSources.filter((s) => s.included);

  const activeExplorerStruct = structSources.find((s) => s.id === explorerStructId) || structSources[0];
  const activeExplorerSemi = semiSources.find((s) => s.id === explorerSemiId) || semiSources[0];
  const structEntities = Object.keys(
    activeExplorerStruct?.entities || status?.structured?.entities || {}
  );
  const semiEntities = Object.keys(
    activeExplorerSemi?.entities || status?.semi_structured?.entities || {}
  );
  const ingestSemiObj = semiSources.find((s) => s.id === ingestSemiSourceId) || semiSources[0];
  const ingestSemiEntities = Object.keys(
    ingestSemiObj?.entities || status?.semi_structured?.entities || {}
  );

  const vecStatus = status?.unstructured || connections?.unstructured;
  const anySourceConnected =
    allSources.length > 0 ||
    status?.structured?.connected ||
    status?.semi_structured?.connected ||
    vecStatus?.connected;

  const chartsList =
    askResult?.charts && askResult.charts.length > 0
      ? askResult.charts
      : askResult?.chart_spec
      ? [askResult.chart_spec]
      : [];

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">
          <h1>DataSentinel AI</h1>
          <p>Multi-Source LangGraph Platform</p>
        </div>

        <div className="sidebar-section-title">Runtime Architecture</div>
        <div className="phase-list">
          <div className="phase-item active">
            <span>Orchestrator</span>
            <span className="badge active">LangGraph</span>
          </div>
          <div className="phase-item">
            <span>Supervisor Loop</span>
            <span className="badge ok">Agentic</span>
          </div>
          <div className="phase-item">
            <span>DB Access</span>
            <span className="badge ok">Read-Only</span>
          </div>
          <div className="phase-item">
            <span>URI Vault</span>
            <span className="badge ok">Fernet enc:v1</span>
          </div>
          <div className="phase-item">
            <span>Analytics Engine</span>
            <span className="badge active">Patterns</span>
          </div>
        </div>

        <div className="sidebar-section-title">Live Telemetry</div>
        <div className="sidebar-stat-grid">
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">
              {includedSources.length}/{allSources.length}
            </div>
            <div className="sidebar-stat-lbl">Active Sources</div>
          </div>
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">{metrics?.audit?.total_queries ?? 0}</div>
            <div className="sidebar-stat-lbl">Total Queries</div>
          </div>
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">{metrics?.audit?.blocked_count ?? 0}</div>
            <div className="sidebar-stat-lbl">Blocked Attacks</div>
          </div>
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">{metrics?.audit?.avg_execution_ms ?? 0} ms</div>
            <div className="sidebar-stat-lbl">Avg Latency</div>
          </div>
        </div>
      </aside>

      <main className="main">
        <div className="topbar">
          <div>
            <h2 style={{ margin: 0, fontSize: "1.2rem" }}>DataSentinel Multi-Agent Workspace</h2>
            <p className="card-sub" style={{ margin: 0 }}>
              Multi-Source SQL + MongoDB/JSON + pgvector + Visual Analytics
            </p>
          </div>
          <div className="tabs">
            <button
              className={`tab-btn ${activeTab === "ask" ? "active" : ""}`}
              onClick={() => setActiveTab("ask")}
            >
              Ask Multi-Agent
            </button>
            <button
              className={`tab-btn ${activeTab === "connect" ? "active" : ""}`}
              onClick={() => setActiveTab("connect")}
            >
              Connect Sources
            </button>
            <button
              className={`tab-btn ${activeTab === "explorer" ? "active" : ""}`}
              onClick={() => setActiveTab("explorer")}
            >
              Data Explorer
            </button>
            <button
              className={`tab-btn ${activeTab === "schema" ? "active" : ""}`}
              onClick={() => setActiveTab("schema")}
            >
              Schema & Logs
            </button>
          </div>
        </div>

        {statusError && (
          <div className="alert error">
            Backend unreachable: {statusError}. Make sure FastAPI is running on port 8000.
          </div>
        )}

        <section className="cards">
          <div className="card">
            <div className="card-label">Structured Connected</div>
            <div className="card-value">{structSources.length}</div>
            {structSources.length === 0 ? (
              <div className="card-sub">No SQL database connected</div>
            ) : (
              <div className="chips" style={{ marginTop: 6 }}>
                {structSources.map((s) => (
                  <span key={s.id} className={`source-pill ${s.included ? "" : "paused"}`}>
                    {s.display_name || s.name} · {s.included ? "Included" : "Paused"}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-label">Semi-Structured Connected</div>
            <div className="card-value">{semiSources.length}</div>
            {semiSources.length === 0 ? (
              <div className="card-sub">No MongoDB / JSON source connected</div>
            ) : (
              <div className="chips" style={{ marginTop: 6 }}>
                {semiSources.map((s) => (
                  <span key={s.id} className={`source-pill ${s.included ? "" : "paused"}`}>
                    {s.display_name || s.name} · {s.included ? "Included" : "Paused"}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-label">Unstructured Connected</div>
            <div className="card-value">{vecSources.length}</div>
            {vecSources.length === 0 ? (
              <div className="card-sub">No pgvector database connected</div>
            ) : (
              <div className="chips" style={{ marginTop: 6 }}>
                {vecSources.map((s) => (
                  <span key={s.id} className={`source-pill ${s.included ? "" : "paused"}`}>
                    {s.display_name || s.name} · {s.included ? "Included" : "Paused"}
                  </span>
                ))}
              </div>
            )}
          </div>
        </section>

        {activeTab === "connect" && (
          <section className="panel">
            <h3>Add Database / Data Source</h3>
            {connFeedback && (
              <div
                className={`alert ${connFeedback.ok ? "ok" : "error"}`}
                style={{ marginBottom: 12 }}
              >
                {connFeedback.text}
              </div>
            )}

            <div className="split-grid">
              <form className="card" onSubmit={handleAddDatabase}>
                <h4 style={{ marginTop: 0, marginBottom: 10 }}>+ Add Database</h4>
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <select
                    className="select"
                    value={addType}
                    onChange={(e) => setAddType(e.target.value)}
                  >
                    <option value="structured">Structured (PostgreSQL, MySQL, SQLite)</option>
                    <option value="semi_structured">Semi-Structured (MongoDB, JSON Folder)</option>
                    <option value="vector">Unstructured (PostgreSQL pgvector)</option>
                  </select>

                  <input
                    className="ask-input"
                    value={addName}
                    onChange={(e) => setAddName(e.target.value)}
                    placeholder="Database name (e.g. Northwind Retail, Store Supplies)"
                  />
                  <input
                    className="ask-input"
                    value={addDept}
                    onChange={(e) => setAddDept(e.target.value)}
                    placeholder="Department / tag (optional, e.g. Sales, Finance, HR)"
                  />
                  <input
                    className="ask-input"
                    value={addUri}
                    onChange={(e) => setAddUri(e.target.value)}
                    placeholder={
                      addType === "structured"
                        ? "mysql://... or postgres://... or sqlite:///..."
                        : addType === "semi_structured"
                        ? "mongodb://... or json://C:/path/to/folder"
                        : "Write URI: postgresql://user:pass@host:5432/db"
                    }
                  />

                  {addType === "vector" && (
                    <>
                      <input
                        className="ask-input"
                        value={addRoUri}
                        onChange={(e) => setAddRoUri(e.target.value)}
                        placeholder="Optional Read-Only URI"
                      />
                      <input
                        className="ask-input"
                        value={addTable}
                        onChange={(e) => setAddTable(e.target.value)}
                        placeholder="Vector table name (datasentinel_embeddings)"
                      />
                    </>
                  )}

                  <label className="meta-row" style={{ marginBottom: 2, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={addIncluded}
                      onChange={(e) => setAddIncluded(e.target.checked)}
                    />
                    <span className="card-sub" style={{ marginTop: 0, color: "var(--text)" }}>
                      Agent should consider this database in queries
                    </span>
                  </label>

                  <div className="meta-row" style={{ marginBottom: 0 }}>
                    {addType === "structured" && (
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => {
                          setAddName(PUBLIC_STRUCTURED_SAMPLE.name);
                          setAddUri(PUBLIC_STRUCTURED_SAMPLE.uri);
                        }}
                      >
                        Fill RNAcentral Sample
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => handleTestSource(addType, addUri, addTable)}
                    >
                      Test Connection
                    </button>
                    <button type="submit" className="btn">
                      + Add Database
                    </button>
                  </div>
                </div>

                {vecSources.length > 0 && (
                  <div style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--border)" }}>
                    <div className="card-label">Index Text into Vector DB</div>
                    <div className="meta-row">
                      <select
                        className="select"
                        value={ingestEntity}
                        onChange={(e) => setIngestEntity(e.target.value)}
                        disabled={ingestSemiEntities.length === 0}
                      >
                        {ingestSemiEntities.length === 0 ? (
                          <option value="">No semi-structured entities</option>
                        ) : (
                          ingestSemiEntities.map((e) => (
                            <option key={e} value={e}>
                              {e}
                            </option>
                          ))
                        )}
                      </select>
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={handleIngestSemi}
                        disabled={!ingestEntity}
                      >
                        Index Collection
                      </button>
                    </div>
                  </div>
                )}
              </form>

              <div className="card scroll-box">
                <h4 style={{ marginTop: 0, marginBottom: 6 }}>
                  Connected Databases ({allSources.length} total)
                </h4>
                <p className="card-sub" style={{ marginBottom: 10 }}>
                  Structured: <strong>{structSources.length}</strong> · Semi-Structured:{" "}
                  <strong>{semiSources.length}</strong> · Unstructured:{" "}
                  <strong>{vecSources.length}</strong>
                </p>

                <div className="card-label">Structured ({structSources.length})</div>
                <SourceList
                  sources={connections?.structured?.sources || structSources}
                  onToggle={handleToggleSource}
                  onRemove={handleRemoveSource}
                />

                <div className="card-label" style={{ marginTop: 8 }}>
                  Semi-Structured ({semiSources.length})
                </div>
                <SourceList
                  sources={connections?.semi_structured?.sources || semiSources}
                  onToggle={handleToggleSource}
                  onRemove={handleRemoveSource}
                />

                <div className="card-label" style={{ marginTop: 8 }}>
                  Unstructured ({vecSources.length})
                </div>
                <SourceList
                  sources={connections?.unstructured?.sources || vecSources}
                  onToggle={handleToggleSource}
                  onRemove={handleRemoveSource}
                />
              </div>
            </div>
          </section>
        )}

        {activeTab === "ask" && (
          <>
            {!anySourceConnected && (
              <div
                className="alert error"
                style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}
              >
                <span>
                  No external Structured, Semi-Structured, or Vector DB source is connected yet.
                </span>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setActiveTab("connect")}
                >
                  Connect Sources
                </button>
              </div>
            )}

            <section className="panel">
              <form className="ask-form" onSubmit={handleAsk}>
                <select
                  className="select"
                  value={askTarget}
                  onChange={(e) => setAskTarget(e.target.value)}
                >
                  <option value="auto">Auto (Supervisor Router)</option>
                  <option value="structured">Structured (SQL)</option>
                  <option value="semi_structured">Semi-Structured (JSON/Doc)</option>
                  <option value="unstructured">Unstructured (Vector Search)</option>
                  <option value="admin">Admin (System Status)</option>
                </select>
                <input
                  className="ask-input"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  placeholder="Ask across your connected databases (use 'across' or 'overall' to query all included DBs)..."
                />
                <button className="btn" type="submit" disabled={askLoading}>
                  {askLoading ? "Running Agents..." : "Run Query"}
                </button>
              </form>

              <div className="chips">
                {SAMPLE_QUESTIONS.map((sample) => (
                  <button
                    key={sample.label}
                    type="button"
                    className="btn-secondary"
                    onClick={() => handleAsk(null, sample.label, sample.target)}
                  >
                    [{sample.target}] {sample.label}
                  </button>
                ))}
              </div>

              {allSources.length > 0 && (
                <div className="included-bar">
                  <span className="card-sub" style={{ marginTop: 0 }}>
                    Included ({includedSources.length}/{allSources.length}):
                  </span>
                  {allSources.map((src) => (
                    <button
                      key={src.id}
                      type="button"
                      className={`btn-chip-toggle ${src.included ? "included" : ""}`}
                      onClick={() => handleToggleSource(src.id, !src.included)}
                    >
                      {src.included ? "✓" : "✕"} {src.display_name || src.name} [{src.source_type}]
                    </button>
                  ))}
                </div>
              )}
            </section>

            {askError && <div className="alert error">{askError}</div>}

            {askResult && (
              <section className="panel">
                <div className="meta-row" style={{ justifyContent: "space-between" }}>
                  <div className="chips" style={{ marginTop: 0 }}>
                    <span className={`badge ${askResult.status === "blocked" ? "blocked" : "ok"}`}>
                      {askResult.status}
                    </span>
                    <span className="badge active">{askResult.target || "multi-agent"}</span>
                    {askResult.llm_provider ? (
                      <span className="badge active">
                        LLM: {askResult.llm_provider}/{askResult.llm_model}
                      </span>
                    ) : (
                      <span className="badge planned">Mode: {askResult.generator_mode || "deterministic"}</span>
                    )}
                    <span className="card-sub" style={{ marginTop: 0 }}>
                      {askResult.execution_ms ?? 0} ms
                    </span>
                    {(askResult.included_sources || []).map((src) => (
                      <span key={src.id} className="badge ok">
                        ✓ {src.display_name || src.name}
                      </span>
                    ))}
                    {(askResult.excluded_sources || []).map((src) => (
                      <span key={src.id} className="badge planned">
                        Skipped: {src.display_name || src.name} ({src.exclude_reason})
                      </span>
                    ))}
                  </div>
                </div>

                <div className="subtabs">
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "overview" ? "active" : ""}`}
                    onClick={() => setAskView("overview")}
                  >
                    Overview & KPIs
                  </button>
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "analysis" ? "active" : ""}`}
                    onClick={() => setAskView("analysis")}
                  >
                    Deep Analysis & Patterns ({askResult.analytics_summary?.patterns?.length || 0})
                  </button>
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "tables" ? "active" : ""}`}
                    onClick={() => setAskView("tables")}
                  >
                    Data Tables & Queries ({askResult.source_results?.length || 0})
                  </button>
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "charts" ? "active" : ""}`}
                    onClick={() => setAskView("charts")}
                  >
                    Charts ({chartsList.length})
                  </button>
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "logs" ? "active" : ""}`}
                    onClick={() => setAskView("logs")}
                  >
                    Cited Sources & Audit Logs ({logs.length})
                  </button>
                </div>

                {askView === "overview" && (() => {
                  const { executive, details } = splitExecutiveAnswer(askResult.answer);
                  return (
                    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                      {askResult.status === "blocked" ? (
                        <div className="alert error">
                          <FormattedAnswer text={askResult.answer} />
                        </div>
                      ) : (
                        <div className="direct-answer-card">
                          <div className="direct-answer-label">Plain-English Answer</div>
                          <div className="direct-answer-body">
                            <FormattedAnswer text={executive} />
                          </div>
                        </div>
                      )}

                      {askResult.analytics_summary &&
                        Object.keys(askResult.analytics_summary.layers || {}).length > 0 && (
                          <div>
                            <div className="topbar" style={{ marginBottom: 6 }}>
                              <div className="card-label" style={{ marginBottom: 0 }}>
                                Analytics Agent KPIs
                                {askResult.analytics_summary?.patterns?.length > 0
                                  ? ` · ${askResult.analytics_summary.patterns.length} pattern(s) detected`
                                  : ""}
                              </div>
                              {askResult.analytics_summary?.patterns?.length > 0 && (
                                <button
                                  type="button"
                                  className="btn-secondary"
                                  onClick={() => setAskView("analysis")}
                                >
                                  Inspect {askResult.analytics_summary.patterns.length} Pattern Judgment(s) →
                                </button>
                              )}
                            </div>
                            <KpiCards analyticsSummary={askResult.analytics_summary} />
                          </div>
                        )}

                      {(details || (askResult.agent_trace && askResult.agent_trace.length > 0)) && (
                        <details className="tech-details">
                          <summary>
                            Technical Details & Agent Trace ({askResult.agent_trace?.length || 0} steps)
                          </summary>
                          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                            {askResult.agent_trace && askResult.agent_trace.length > 0 && (
                              <div className="chips" style={{ marginTop: 0 }}>
                                {askResult.agent_trace.map((step) => (
                                  <span
                                    key={step.step}
                                    className={`badge ${
                                      step.status === "blocked" || step.status === "failed"
                                        ? "blocked"
                                        : step.action === "completeness_loop"
                                        ? "warn"
                                        : "active"
                                    }`}
                                    title={step.detail}
                                  >
                                    {step.step}. {step.agent}: {step.action}
                                  </span>
                                ))}
                              </div>
                            )}
                            {details && (
                              <div className="alert ok">
                                <FormattedAnswer text={details} />
                              </div>
                            )}
                          </div>
                        </details>
                      )}
                    </div>
                  );
                })()}

                {askView === "analysis" && (
                  <DeepAnalysisPanel analyticsSummary={askResult.analytics_summary} />
                )}

                {askView === "tables" && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                    {askResult.source_results && askResult.source_results.length > 0 ? (
                      askResult.source_results.map((sr, sIdx) => (
                        <div key={sr.source_id || sIdx} className="card">
                          <div className="topbar" style={{ marginBottom: 6 }}>
                            <strong style={{ fontSize: "0.9rem" }}>
                              {sr.display_name || sr.source_name} [{sr.source_type}]
                            </strong>
                            <span className="card-sub" style={{ marginTop: 0 }}>
                              {sr.rows?.length || 0} record(s) · {sr.execution_ms ?? 0} ms
                            </span>
                          </div>
                          {sr.sql && <pre className="code-block">{sr.sql}</pre>}
                          {sr.query_spec && Object.keys(sr.query_spec).length > 0 && (
                            <pre className="code-block">{JSON.stringify(sr.query_spec, null, 2)}</pre>
                          )}
                          <DataTable
                            rows={sr.rows}
                            exportName={`${sr.source_name || "query"}_results`}
                          />
                        </div>
                      ))
                    ) : (
                      <>
                        {askResult.sql && <pre className="code-block">{askResult.sql}</pre>}
                        <DataTable rows={askResult.rows} exportName="query_results" />
                      </>
                    )}
                  </div>
                )}

                {askView === "charts" && (
                  <div className="split-grid">
                    {chartsList.length > 0 ? (
                      chartsList.map((ch, idx) => <VisualChartCard key={idx} chart={ch} />)
                    ) : (
                      <p className="card-sub">
                        No multi-row numeric series returned to chart for this query.
                      </p>
                    )}
                  </div>
                )}

                {askView === "logs" && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                    <div>
                      <div className="card-label">
                        Cited Sources ({askResult.sources?.length || 0})
                      </div>
                      <DataTable rows={askResult.sources} emptyText="No source citations." />
                    </div>
                    <div>
                      <div className="topbar" style={{ marginBottom: 6 }}>
                        <div className="card-label" style={{ marginBottom: 0 }}>
                          Local Query Audit Logs ({logs.length})
                        </div>
                        <button className="btn-secondary" onClick={loadLogs}>
                          Refresh
                        </button>
                      </div>
                      <DataTable rows={logs} emptyText="No audit logs yet." />
                    </div>
                  </div>
                )}
              </section>
            )}
          </>
        )}

        {activeTab === "explorer" && (
          <section className="panel">
            <div className="subtabs">
              <button
                type="button"
                className={`subtab-btn ${explorerSubTab === "struct_semi" ? "active" : ""}`}
                onClick={() => setExplorerSubTab("struct_semi")}
              >
                Structured & Semi-Structured ({structSources.length + semiSources.length})
              </button>
              <button
                type="button"
                className={`subtab-btn ${explorerSubTab === "unstructured" ? "active" : ""}`}
                onClick={() => setExplorerSubTab("unstructured")}
              >
                Unstructured Vector DB ({vecSources.length})
              </button>
            </div>

            {explorerSubTab === "struct_semi" ? (
              <div className="split-grid">
                <div className="card">
                  <div className="topbar" style={{ marginBottom: 8 }}>
                    <h4 style={{ margin: 0 }}>Structured (SQL)</h4>
                    <div className="meta-row" style={{ marginBottom: 0 }}>
                      {structSources.length > 1 && (
                        <select
                          className="select"
                          value={explorerStructId}
                          onChange={(e) => {
                            const nextId = e.target.value;
                            setExplorerStructId(nextId);
                            const nextSrc = structSources.find((s) => s.id === nextId);
                            const nextKeys = Object.keys(nextSrc?.entities || {});
                            setSelectedStructEntity(nextKeys[0] || "");
                          }}
                        >
                          {structSources.map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.display_name || s.name}
                            </option>
                          ))}
                        </select>
                      )}
                      <select
                        className="select"
                        value={selectedStructEntity}
                        onChange={(e) => setSelectedStructEntity(e.target.value)}
                        disabled={structEntities.length === 0}
                      >
                        {structEntities.length === 0 ? (
                          <option value="">No structured source</option>
                        ) : (
                          structEntities.map((t) => (
                            <option key={t} value={t}>
                              {t}
                            </option>
                          ))
                        )}
                      </select>
                    </div>
                  </div>
                  <DataTable rows={structRows} emptyText="Select a connected SQL table to preview." />
                </div>

                <div className="card">
                  <div className="topbar" style={{ marginBottom: 8 }}>
                    <h4 style={{ margin: 0 }}>Semi-Structured (MongoDB / JSON)</h4>
                    <div className="meta-row" style={{ marginBottom: 0 }}>
                      {semiSources.length > 1 && (
                        <select
                          className="select"
                          value={explorerSemiId}
                          onChange={(e) => {
                            const nextId = e.target.value;
                            setExplorerSemiId(nextId);
                            const nextSrc = semiSources.find((s) => s.id === nextId);
                            const nextKeys = Object.keys(nextSrc?.entities || {});
                            setSelectedSemiEntity(nextKeys[0] || "");
                          }}
                        >
                          {semiSources.map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.display_name || s.name}
                            </option>
                          ))}
                        </select>
                      )}
                      <select
                        className="select"
                        value={selectedSemiEntity}
                        onChange={(e) => setSelectedSemiEntity(e.target.value)}
                        disabled={semiEntities.length === 0}
                      >
                        {semiEntities.length === 0 ? (
                          <option value="">No semi-structured source</option>
                        ) : (
                          semiEntities.map((c) => (
                            <option key={c} value={c}>
                              {c}
                            </option>
                          ))
                        )}
                      </select>
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => setSemiViewMode(semiViewMode === "table" ? "json" : "table")}
                      >
                        {semiViewMode === "table" ? "JSON View" : "Table View"}
                      </button>
                    </div>
                  </div>
                  {semiPreviewError && (
                    <div className="alert error" style={{ marginBottom: 8 }}>
                      {semiPreviewError}
                    </div>
                  )}
                  {semiViewMode === "table" ? (
                    <DataTable rows={semiDocs} emptyText="No documents found." />
                  ) : (
                    <div className="scroll-box" style={{ maxHeight: 310 }}>
                      {semiDocs.map((doc, idx) => (
                        <pre key={doc._id || idx} className="code-block" style={{ maxHeight: 180 }}>
                          {JSON.stringify(doc, null, 2)}
                        </pre>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <div className="card">
                <div className="topbar" style={{ marginBottom: 8 }}>
                  <h4 style={{ margin: 0 }}>Unstructured Vector DB (pgvector Chunks)</h4>
                  <div className="meta-row" style={{ marginBottom: 0 }}>
                    {vecSources.length > 0 && (
                      <select
                        className="select"
                        value={explorerVecId}
                        onChange={(e) => setExplorerVecId(e.target.value)}
                      >
                        {vecSources.map((v) => (
                          <option key={v.id} value={v.id}>
                            {v.display_name || v.name} ({v.table_name})
                          </option>
                        ))}
                      </select>
                    )}
                    {vecSources.length === 0 && (
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => {
                          setAddType("vector");
                          setActiveTab("connect");
                        }}
                      >
                        + Connect Vector DB
                      </button>
                    )}
                  </div>
                </div>
                {vecSources.length === 0 ? (
                  <p className="card-sub">
                    No Unstructured (PostgreSQL pgvector) database is connected yet. Click "+ Connect Vector DB" to add one.
                  </p>
                ) : vecPreviewError ? (
                  <div className="alert error">{vecPreviewError}</div>
                ) : (
                  <DataTable
                    rows={vecChunks}
                    emptyText="Vector DB is connected, but no document chunks are indexed yet."
                    exportName="unstructured_chunks"
                  />
                )}
              </div>
            )}
          </section>
        )}

        {activeTab === "schema" && (
          <section className="panel">
            <div className="subtabs">
              <button
                type="button"
                className={`subtab-btn ${schemaSubTab === "schemas" ? "active" : ""}`}
                onClick={() => setSchemaSubTab("schemas")}
              >
                Schemas (Structured & Semi-Structured)
              </button>
              <button
                type="button"
                className={`subtab-btn ${schemaSubTab === "logs" ? "active" : ""}`}
                onClick={() => setSchemaSubTab("logs")}
              >
                Local Audit Logs ({logs.length})
              </button>
            </div>

            {schemaSubTab === "schemas" ? (
              <div className="split-grid">
                <div className="card">
                  <div className="topbar" style={{ marginBottom: 8 }}>
                    <h4 style={{ margin: 0 }}>Structured Schema (SQL)</h4>
                    <div className="meta-row" style={{ marginBottom: 0 }}>
                      {structSources.length > 1 && (
                        <select
                          className="select"
                          value={explorerStructId}
                          onChange={(e) => setExplorerStructId(e.target.value)}
                        >
                          {structSources.map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.display_name || s.name}
                            </option>
                          ))}
                        </select>
                      )}
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => loadSchemas(explorerStructId, explorerSemiId)}
                      >
                        Refresh
                      </button>
                    </div>
                  </div>
                  <SchemaCards
                    schemaData={structSchema}
                    kindLabel="Structured"
                    loading={schemaLoading}
                    onRetry={() => loadSchemas(explorerStructId, explorerSemiId)}
                  />
                </div>

                <div className="card">
                  <div className="topbar" style={{ marginBottom: 8 }}>
                    <h4 style={{ margin: 0 }}>Semi-Structured Schema (MongoDB / JSON)</h4>
                    <div className="meta-row" style={{ marginBottom: 0 }}>
                      {semiSources.length > 1 && (
                        <select
                          className="select"
                          value={explorerSemiId}
                          onChange={(e) => setExplorerSemiId(e.target.value)}
                        >
                          {semiSources.map((s) => (
                            <option key={s.id} value={s.id}>
                              {s.display_name || s.name}
                            </option>
                          ))}
                        </select>
                      )}
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => loadSchemas(explorerStructId, explorerSemiId)}
                      >
                        Refresh
                      </button>
                    </div>
                  </div>
                  <SchemaCards
                    schemaData={semiSchema}
                    kindLabel="Semi-Structured"
                    loading={schemaLoading}
                    onRetry={() => loadSchemas(explorerStructId, explorerSemiId)}
                  />
                </div>
              </div>
            ) : (
              <div>
                {metrics?.audit && (
                  <div className="kpi-grid" style={{ marginBottom: 12 }}>
                    <div className="kpi-card">
                      <div className="kpi-title"><span>Total Queries</span></div>
                      <div className="kpi-main">{metrics.audit.total_queries}</div>
                    </div>
                    <div className="kpi-card">
                      <div className="kpi-title"><span>Executed</span></div>
                      <div className="kpi-main">{metrics.audit.executed_count} ({metrics.audit.success_rate_pct}%)</div>
                    </div>
                    <div className="kpi-card">
                      <div className="kpi-title"><span>Security Blocked</span></div>
                      <div className="kpi-main">{metrics.audit.blocked_count} ({metrics.audit.block_rate_pct}%)</div>
                    </div>
                    <div className="kpi-card">
                      <div className="kpi-title"><span>Avg Execution</span></div>
                      <div className="kpi-main">{metrics.audit.avg_execution_ms} ms</div>
                    </div>
                  </div>
                )}
                <div className="topbar" style={{ marginBottom: 8 }}>
                  <h4 style={{ margin: 0 }}>Local Query Audit Logs ({logs.length})</h4>
                  <button className="btn-secondary" onClick={loadLogs}>
                    Refresh
                  </button>
                </div>
                <DataTable rows={logs} emptyText="No audit logs yet." exportName="audit_logs" />
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  );
}
