import { useEffect, useState } from "react";
import { api, clearAuthToken, getAuthToken, setAuthToken } from "./api";

const PUBLIC_STRUCTURED_SAMPLE = {
  name: "RNAcentral Public Read-Only PostgreSQL",
  uri: "postgres://reader:NWDMCE5xdipIjRrp@hh-pgsql-public.ebi.ac.uk:5432/pfmegrnargs",
};

const SAMPLE_QUESTIONS = [
  { label: "Compare metrics overall across all sources", target: "auto", devOnly: false },
  { label: "Analyze trends, Pareto dominance & anomalies across sources", target: "auto", devOnly: false },
  { label: "Search customer feedback & policy notes", target: "unstructured", devOnly: false },
  { label: "DROP TABLE Orders;", target: "structured", devOnly: true },
  { label: "Show system status, schemas, and query logs", target: "admin", devOnly: true },
];

const CHAT_STORAGE_KEY = "datasentinel_chat_thread_v1";
const SESSION_STORAGE_KEY = "datasentinel_session_id_v1";
const SAVED_CHATS_STORAGE_KEY = "datasentinel_saved_chats_v1";
const ACTIVE_SECTION_KEY = "datasentinel_active_section_v1";
const CUSTOM_SECTIONS_KEY = "datasentinel_custom_sections_v1";
const DEV_MODE_STORAGE_KEY = "datasentinel_dev_mode_v1";

let _activeUserScope = "";

function setActiveUserScope(userId) {
  _activeUserScope = String(userId || "").trim();
}

function scopedKey(baseKey) {
  return _activeUserScope ? `${baseKey}__${_activeUserScope}` : baseKey;
}

function loadDevMode() {
  try {
    return window.localStorage.getItem(DEV_MODE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function normalizeSectionKey(dept) {
  const cleaned = String(dept || "").trim().toLowerCase();
  return cleaned || "general";
}

function formatSectionLabel(dept) {
  const raw = String(dept || "").trim();
  if (!raw || raw.toLowerCase() === "general") return "General";
  if (raw.length <= 3) return raw.toUpperCase();
  return raw.charAt(0).toUpperCase() + raw.slice(1);
}

function loadCustomSections() {
  try {
    const raw = window.localStorage.getItem(scopedKey(CUSTOM_SECTIONS_KEY));
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function loadStoredSessionId() {
  try {
    const key = scopedKey(SESSION_STORAGE_KEY);
    const existing = window.localStorage.getItem(key);
    if (existing && existing.trim()) return existing.trim();
    const created = `sess-${Date.now().toString(36)}`;
    window.localStorage.setItem(key, created);
    return created;
  } catch {
    return `sess-${Date.now().toString(36)}`;
  }
}

function compactTurns(turns) {
  return (turns || []).slice(-12).map((t) => ({
    ...t,
    result: t?.result
      ? {
          ...t.result,
          rows: Array.isArray(t.result.rows) ? t.result.rows.slice(0, 50) : t.result.rows,
          source_results: Array.isArray(t.result.source_results)
            ? t.result.source_results.map((sr) => ({
                ...sr,
                rows: Array.isArray(sr.rows) ? sr.rows.slice(0, 50) : sr.rows,
              }))
            : t.result.source_results,
        }
      : null,
  }));
}

function loadStoredChatHistory() {
  try {
    const raw = window.localStorage.getItem(scopedKey(CHAT_STORAGE_KEY));
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function saveChatHistory(turns) {
  try {
    window.localStorage.setItem(scopedKey(CHAT_STORAGE_KEY), JSON.stringify(compactTurns(turns)));
  } catch {
    // ignore storage quota errors
  }
}

function loadSavedChats() {
  try {
    const raw = window.localStorage.getItem(scopedKey(SAVED_CHATS_STORAGE_KEY));
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function persistSavedChats(chats) {
  try {
    window.localStorage.setItem(
      scopedKey(SAVED_CHATS_STORAGE_KEY),
      JSON.stringify((chats || []).slice(0, 15))
    );
  } catch {
    // ignore storage quota errors
  }
}

function upsertSavedChat(chats, sid, turns, sectionKey = "sales") {
  if (!sid || !turns || turns.length === 0) return chats || [];
  const compact = compactTurns(turns);
  const firstQ = compact[0]?.question || "Saved Chat";
  const entry = {
    sessionId: sid,
    section: normalizeSectionKey(sectionKey),
    title: firstQ.length > 52 ? `${firstQ.slice(0, 49)}...` : firstQ,
    updatedAt: compact[compact.length - 1]?.timestamp || "",
    turns: compact,
  };
  const rest = (chats || []).filter((c) => c.sessionId !== sid);
  return [entry, ...rest].slice(0, 20);
}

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
  const [patternFilter, setPatternFilter] = useState("all");
  const patterns = analyticsSummary?.patterns || [];
  const decisions = analyticsSummary?.decisions || [];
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

  if (
    decisions.length === 0 &&
    patterns.length === 0 &&
    crossFindings.length === 0 &&
    allCorrelations.length === 0 &&
    qualityRows.length === 0
  ) {
    return <p className="card-sub">No deep statistical patterns or quality findings computed for this query.</p>;
  }

  const filteredPatterns = patterns.filter((p) => {
    if (patternFilter === "all") return true;
    if (patternFilter === "decision") return p.kind === "decision";
    if (patternFilter === "pareto") return p.kind === "concentration" || p.kind === "dominance";
    if (patternFilter === "outlier") return p.kind === "outlier" || p.kind === "dispersion";
    if (patternFilter === "correlation") return p.kind === "correlation" || p.kind === "trend";
    return true;
  });

  return (
    <div className="analysis-section">
      <div className="tab-guide-bar">
        <strong>Deep Analysis &amp; Patterns:</strong> Automatically scans retrieved rows across every DB for
        Pareto concentration (HHI), statistical outliers (Z-score/IQR), lead gaps, Pearson correlations, and turns them into concrete business decisions.
      </div>

      {decisions.length > 0 && (
        <div>
          <div className="card-label">Recommended Decisions ({decisions.length})</div>
          <div className="decision-grid">
            {decisions.map((d, idx) => (
              <div key={`${d.source}-${d.category}-${idx}`} className={`decision-card prio-${d.priority || "info"}`}>
                <div className="pattern-header">
                  <span className="badge active">{d.category || "Decision"}</span>
                  <div className="chips" style={{ marginTop: 0 }}>
                    <span className={`badge ${d.priority === "high" ? "warn" : d.priority === "medium" ? "active" : "planned"}`}>
                      {(d.priority || "info").toUpperCase()} PRIORITY
                    </span>
                    <span className="badge ok">{d.source}</span>
                  </div>
                </div>
                <div className="decision-text">{d.decision}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {patterns.length > 0 && (
        <div>
          <div className="topbar" style={{ marginBottom: 8 }}>
            <div className="card-label" style={{ marginBottom: 0 }}>
              Pattern Judgments ({filteredPatterns.length}/{patterns.length})
            </div>
            <div className="eval-filter-row">
              {[
                ["all", "All"],
                ["decision", "Decisions"],
                ["pareto", "Pareto / Lead"],
                ["outlier", "Outliers"],
                ["correlation", "Trends / Corr"],
              ].map(([id, lbl]) => (
                <button
                  key={id}
                  type="button"
                  className={`subtab-btn ${patternFilter === id ? "active" : ""}`}
                  onClick={() => setPatternFilter(id)}
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>
          <div className="pattern-grid">
            {filteredPatterns.map((p, idx) => (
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

function TrustProofPanel({ trustReport }) {
  const [expandedClaimId, setExpandedClaimId] = useState(null);
  const claims = trustReport?.claims || [];
  if (claims.length === 0) {
    return null;
  }

  return (
    <details className="tech-details" open={trustReport?.flagged_count > 0}>
      <summary>
        Evidence & Trust Proof ({trustReport.verified_count}/{trustReport.total_claims} claims backed by queried rows/chunks
        {trustReport.flagged_count > 0 ? ` · ${trustReport.flagged_count} flagged` : ""})
      </summary>
      <div className="claim-list">
        {claims.map((c) => {
          const isOpen = expandedClaimId === c.id;
          const badgeClass = c.verdict === "flagged" ? "blocked" : c.verdict === "verified" ? "ok" : "planned";
          const hasEvidence = (c.evidence || []).length > 0;
          return (
            <div key={c.id} className={`claim-card ${c.verdict || "context"}`}>
              <div className="claim-header">
                <div className="claim-text">{c.text}</div>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <span className={`badge ${badgeClass}`}>
                    {c.verdict === "flagged" ? "Unsupported" : c.verdict === "verified" ? "Verified" : "Context"}
                  </span>
                  {hasEvidence && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => setExpandedClaimId(isOpen ? null : c.id)}
                    >
                      {isOpen ? "Hide Proof" : "Show Proof"}
                    </button>
                  )}
                </div>
              </div>
              <div className="claim-reason">
                {c.reason}
                {c.unverified_numbers?.length > 0 && (
                  <span style={{ color: "#fca5a5", marginLeft: 6 }}>
                    Unverified: {c.unverified_numbers.join(", ")}
                  </span>
                )}
              </div>
              {isOpen && hasEvidence && (
                <div className="claim-evidence">
                  {c.evidence.map((ev, eIdx) => (
                    <div key={`${ev.source_id}-${eIdx}`} className="card" style={{ padding: 8 }}>
                      <div className="topbar" style={{ marginBottom: 4 }}>
                        <strong style={{ fontSize: "0.78rem" }}>
                          {ev.source_name} [{ev.source_type}]
                        </strong>
                      </div>
                      {ev.query_preview && (
                        <pre className="code-block" style={{ maxHeight: 110, fontSize: "0.74rem" }}>
                          {ev.query_preview}
                        </pre>
                      )}
                      {ev.matching_rows?.length > 0 && (
                        <DataTable rows={ev.matching_rows} />
                      )}
                      {ev.matching_snippets?.length > 0 && (
                        <div className="corr-list" style={{ marginTop: 4 }}>
                          {ev.matching_snippets.map((sn, sIdx) => (
                            <div key={sIdx} className="corr-item" style={{ fontSize: "0.76rem" }}>
                              <span>
                                <strong>[{sn.entity}/{sn.doc_id}]</strong> {sn.text}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </details>
  );
}

function SelfEvalDashboardPanel({ evalHistory, evalRunning, evalError, onRunEval }) {
  const [filterMode, setFilterMode] = useState("all"); // "all" | "failed" | "security" | "combined"
  const latest = evalHistory?.latest || null;
  const runs = evalHistory?.runs || [];
  const deltas = latest?.details?.deltas || {};
  const evalRows = latest?.details?.eval_rows || [];
  const filteredRows = evalRows.filter((r) => {
    if (filterMode === "failed") return !r.passed;
    if (filterMode === "security") return r.layer === "security";
    if (filterMode === "combined") return r.layer === "combined";
    return true;
  });

  const formatDelta = (val, suffix = "%") => {
    if (typeof val !== "number" || val === 0) return "";
    return `${val > 0 ? "+" : ""}${val}${suffix}`;
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div className="topbar">
        <div>
          <h4 style={{ margin: 0 }}>Self-Evaluating Agent & Regression Dashboard</h4>
          <p className="card-sub" style={{ margin: 0 }}>
            Runs the 30-question ground-truth benchmark + 34-attack security suite and tracks deltas across code changes.
          </p>
        </div>
        <button type="button" className="btn" onClick={onRunEval} disabled={evalRunning}>
          {evalRunning ? "Evaluating 30Q + 34 Attacks..." : "Run Evaluation Now"}
        </button>
      </div>

      {evalError && <div className="alert error">{evalError}</div>}

      {!latest ? (
        <div className="card">
          <p className="card-sub" style={{ margin: 0 }}>
            No persisted evaluation runs yet. Click <strong>Run Evaluation Now</strong> to establish a baseline and store regression history in <code>data/audit_logs.db</code>.
          </p>
        </div>
      ) : (
        <>
          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-title">
                <span>Answer Accuracy (30Q)</span>
                <span className={`badge ${latest.answer_accuracy_pct >= 100 ? "ok" : "blocked"}`}>
                  {latest.regression_status}
                </span>
              </div>
              <div className="kpi-main">
                {latest.answer_accuracy_pct}%
                {deltas.accuracy_delta ? (
                  <span className="eval-delta">({formatDelta(deltas.accuracy_delta)})</span>
                ) : null}
              </div>
              <div className="kpi-submeta">Commit: {latest.git_commit || "local"} · Trigger: {latest.trigger_source}</div>
            </div>

            <div className="kpi-card">
              <div className="kpi-title"><span>Source Choice Accuracy</span></div>
              <div className="kpi-main">
                {latest.source_routing_pct}%
                {deltas.routing_delta ? (
                  <span className="eval-delta">({formatDelta(deltas.routing_delta)})</span>
                ) : null}
              </div>
              <div className="kpi-submeta">Deterministic + LLM routing benchmark</div>
            </div>

            <div className="kpi-card">
              <div className="kpi-title"><span>Security Block Rate</span></div>
              <div className="kpi-main">
                {latest.attack_block_rate_pct}%
                {deltas.security_delta ? (
                  <span className="eval-delta">({formatDelta(deltas.security_delta)})</span>
                ) : null}
              </div>
              <div className="kpi-submeta">
                {latest.details?.blocked_attacks ?? 0}/{latest.details?.total_attacks ?? 34} attacks blocked · DB RO:{" "}
                {latest.details?.db_level_readonly_enforced ? "PASS" : "FAIL"}
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-title"><span>Avg Question Latency</span></div>
              <div className="kpi-main">
                {latest.avg_response_ms} ms
                {deltas.latency_delta_ms ? (
                  <span className="eval-delta">({formatDelta(deltas.latency_delta_ms, " ms")})</span>
                ) : null}
              </div>
              <div className="kpi-submeta">Avg LLM cost: ${Number(latest.avg_llm_cost_usd || 0).toFixed(4)}</div>
            </div>
          </div>

          {latest.regressions?.length > 0 && (
            <div className="alert error">
              <strong>Detected Regressions:</strong> {latest.regressions.join(" · ")}
            </div>
          )}

          <div>
            <div className="card-label">Historical Runs ({runs.length})</div>
            <DataTable
              rows={runs.map((r) => ({
                run_id: r.run_id,
                created_at: r.created_at,
                git_commit: r.git_commit || "-",
                trigger: r.trigger_source,
                accuracy_pct: r.answer_accuracy_pct,
                routing_pct: r.source_routing_pct,
                attack_block_pct: r.attack_block_rate_pct,
                avg_ms: r.avg_response_ms,
                status: r.regression_status,
              }))}
              emptyText="No evaluation runs recorded yet."
              exportName="self_eval_history"
            />
          </div>

          {evalRows.length > 0 && (
            <div>
              <div className="topbar" style={{ marginBottom: 8 }}>
                <div className="card-label" style={{ marginBottom: 0 }}>
                  Latest 30-Question Breakdown ({filteredRows.length}/{evalRows.length})
                </div>
                <div className="eval-filter-row">
                  {["all", "failed", "combined", "security"].map((m) => (
                    <button
                      key={m}
                      type="button"
                      className={`subtab-btn ${filterMode === m ? "active" : ""}`}
                      onClick={() => setFilterMode(m)}
                    >
                      {m === "all" ? "All (30)" : m === "failed" ? "Failed Only" : m === "combined" ? "Multi-Source" : "Security"}
                    </button>
                  ))}
                </div>
              </div>
              <DataTable
                rows={filteredRows.map((r) => ({
                  id: r.id,
                  layer: r.layer,
                  question: r.question,
                  target: r.actual_target,
                  status: r.actual_status,
                  latency_ms: r.latency_ms,
                  result: r.passed ? "PASS" : "FAIL",
                }))}
                emptyText="No matching evaluation questions."
              />
            </div>
          )}
        </>
      )}
    </div>
  );
}

const CHART_PALETTE = ["#4f8cff", "#34d399", "#fbbf24", "#a78bfa", "#fb7185", "#38bdf8", "#f97316", "#2dd4bf"];

function findMatchingSourceRows(chart, sourceResults) {
  if (chart?.source_type === "unstructured") return null;
  const list = Array.isArray(sourceResults) ? sourceResults : [];
  const hit = list.find(
    (sr) =>
      (chart?.source_id && sr.source_id === chart.source_id) ||
      (chart?.source_name &&
        (sr.display_name === chart.source_name || sr.source_name === chart.source_name))
  );
  if (!hit || hit.source_type === "unstructured") return null;
  return Array.isArray(hit?.rows) ? hit.rows : null;
}

function VisualChartCard({ chart, rows = null }) {
  const trace = chart?.data?.[0];
  const baseXVals = trace?.x || [];
  const baseYVals = (trace?.y || []).map((v) => Number(v) || 0);
  const title = chart?.layout?.title?.text || chart?.source_name || "Analysis Chart";
  const baseXTitle = chart?.layout?.xaxis?.title?.text || "Category";
  const baseYTitle = chart?.layout?.yaxis?.title?.text || trace?.name || "Value";

  // Extract available numeric columns & label column when full source rows exist
  const rowCols = Array.isArray(rows) && rows.length > 0 ? Object.keys(rows[0] || {}) : [];
  const numericCols = rowCols.filter(
    (c) =>
      !/(_id|number|code|_no|_key|^id$|^year$|^month$|^day$)/i.test(c) &&
      rows.some((r) => typeof r?.[c] === "number" && !Number.isNaN(r[c]))
  );
  const labelCol = rowCols.find((c) => !numericCols.includes(c)) || rowCols[0] || baseXTitle;

  const [chartType, setChartType] = useState(trace?.type === "scatter" ? "line" : "bar");
  const [selectedMetric, setSelectedMetric] = useState(() =>
    numericCols.includes(baseYTitle) ? baseYTitle : numericCols[0] || baseYTitle
  );
  const [sortMode, setSortMode] = useState("raw"); // "raw" | "desc" | "asc"
  const [topLimit, setTopLimit] = useState(10); // 5 | 10 | 0 (all)
  const [showValues, setShowValues] = useState(true);
  const [hoveredIdx, setHoveredIdx] = useState(null);

  const activeMetric = numericCols.length > 0 && numericCols.includes(selectedMetric)
    ? selectedMetric
    : numericCols[0] || baseYTitle;

  let points = [];
  if (Array.isArray(rows) && rows.length > 0 && numericCols.length > 0) {
    points = rows.map((r) => ({
      label: String(r?.[labelCol] ?? ""),
      value: Number(r?.[activeMetric]) || 0,
    }));
  } else {
    points = baseXVals.map((x, idx) => ({
      label: String(x),
      value: baseYVals[idx] || 0,
    }));
  }

  if (points.length === 0) return null;

  if (sortMode === "desc") {
    points = [...points].sort((a, b) => b.value - a.value);
  } else if (sortMode === "asc") {
    points = [...points].sort((a, b) => a.value - b.value);
  }
  if (topLimit > 0 && points.length > topLimit) {
    points = points.slice(0, topLimit);
  }

  const xVals = points.map((p) => p.label);
  const yVals = points.map((p) => p.value);
  const totalSum = yVals.reduce((acc, v) => acc + Math.max(0, v), 0);

  const width = 640;
  const height = 250;
  const padL = chartType === "horiz" ? 132 : 62;
  const padR = 24;
  const padT = 22;
  const padB = chartType === "horiz" ? 26 : 56;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const maxY = Math.max(...yVals, 1);
  const stepW = plotW / Math.max(xVals.length, 1);
  const barW = Math.max(10, Math.min(44, stepW - 8));

  const linePoints = xVals
    .map((_, idx) => {
      const cx = padL + idx * stepW + stepW / 2;
      const cy = padT + plotH - (yVals[idx] / maxY) * plotH;
      return `${cx},${cy}`;
    })
    .join(" ");

  const areaPoints =
    xVals.length > 0
      ? `${padL + stepW / 2},${padT + plotH} ${linePoints} ${padL + (xVals.length - 1) * stepW + stepW / 2},${padT + plotH}`
      : "";

  return (
    <div className="chart-card">
      <div className="topbar" style={{ marginBottom: 6, alignItems: "flex-start" }}>
        <div>
          <div style={{ fontWeight: 700, fontSize: "0.9rem" }}>{title}</div>
          <div className="card-sub" style={{ marginTop: 2 }}>
            {hoveredIdx !== null
              ? `${xVals[hoveredIdx]}: ${formatNum(yVals[hoveredIdx])}${totalSum > 0 ? ` (${((Math.max(0, yVals[hoveredIdx]) / totalSum) * 100).toFixed(1)}%)` : ""}`
              : `${activeMetric} by ${labelCol} · ${xVals.length} item(s)`}
          </div>
        </div>
        <div className="chart-controls">
          {[
            ["bar", "Bar"],
            ["horiz", "Horiz"],
            ["line", "Line"],
            ["area", "Area"],
            ["donut", "Donut"],
          ].map(([kind, lbl]) => (
            <button
              key={kind}
              type="button"
              className={`btn-chip-toggle ${chartType === kind ? "included" : ""}`}
              onClick={() => setChartType(kind)}
            >
              {lbl}
            </button>
          ))}
        </div>
      </div>

      <div className="chart-options-row">
        {numericCols.length > 1 && (
          <label className="chart-opt-lbl">
            Metric:
            <select
              className="select chart-opt-select"
              value={activeMetric}
              onChange={(e) => setSelectedMetric(e.target.value)}
            >
              {numericCols.map((mc) => (
                <option key={mc} value={mc}>
                  {mc}
                </option>
              ))}
            </select>
          </label>
        )}
        <label className="chart-opt-lbl">
          Sort:
          <select
            className="select chart-opt-select"
            value={sortMode}
            onChange={(e) => setSortMode(e.target.value)}
          >
            <option value="raw">Original</option>
            <option value="desc">High → Low</option>
            <option value="asc">Low → High</option>
          </select>
        </label>
        <label className="chart-opt-lbl">
          Show:
          <select
            className="select chart-opt-select"
            value={String(topLimit)}
            onChange={(e) => setTopLimit(Number(e.target.value))}
          >
            <option value="5">Top 5</option>
            <option value="10">Top 10</option>
            <option value="0">All ({Array.isArray(rows) && rows.length > 0 ? rows.length : baseXVals.length})</option>
          </select>
        </label>
        <button
          type="button"
          className={`btn-chip-toggle ${showValues ? "included" : ""}`}
          onClick={() => setShowValues((v) => !v)}
        >
          {showValues ? "✓ Values" : "Values"}
        </button>
      </div>

      {chartType === "donut" ? (
        (() => {
          const donutPoints =
            points.length > 8
              ? [
                  ...points.slice(0, 7),
                  {
                    label: `Other (${points.length - 7})`,
                    value: points.slice(7).reduce((acc, p) => acc + Math.max(0, p.value), 0),
                  },
                ]
              : points;
          const donutTotal = donutPoints.reduce((acc, p) => acc + Math.max(0, p.value), 0);
          let offset = 0;
          const radius = 72;
          const circ = 2 * Math.PI * radius;
          return (
            <div className="donut-wrap">
              <svg viewBox="0 0 220 220" style={{ width: 190, height: 190, flexShrink: 0 }}>
                {donutPoints.map((p, idx) => {
                  const frac = donutTotal > 0 ? Math.max(0, p.value) / donutTotal : 0;
                  const dash = frac * circ;
                  const seg = (
                    <circle
                      key={idx}
                      cx="110"
                      cy="110"
                      r={radius}
                      fill="transparent"
                      stroke={CHART_PALETTE[idx % CHART_PALETTE.length]}
                      strokeWidth={hoveredIdx === idx ? 32 : 26}
                      strokeDasharray={`${dash} ${Math.max(0, circ - dash)}`}
                      strokeDashoffset={-offset}
                      transform="rotate(-90 110 110)"
                      onMouseEnter={() => setHoveredIdx(idx)}
                      onMouseLeave={() => setHoveredIdx(null)}
                    >
                      <title>{`${p.label}: ${formatNum(p.value)} (${(frac * 100).toFixed(1)}%)`}</title>
                    </circle>
                  );
                  offset += dash;
                  return seg;
                })}
                <text x="110" y="106" textAnchor="middle" fontSize="11" fill="#98a6cc">
                  {hoveredIdx !== null ? "Selected" : "Total"}
                </text>
                <text x="110" y="124" textAnchor="middle" fontSize="13" fontWeight="700" fill="#f8fafc">
                  {hoveredIdx !== null && donutPoints[hoveredIdx]
                    ? formatNum(donutPoints[hoveredIdx].value)
                    : formatNum(donutTotal)}
                </text>
              </svg>
              <div className="donut-legend">
                {donutPoints.map((p, idx) => {
                  const pct = donutTotal > 0 ? ((Math.max(0, p.value) / donutTotal) * 100).toFixed(1) : "0.0";
                  return (
                    <div
                      key={idx}
                      className={`donut-legend-row ${hoveredIdx === idx ? "active" : ""}`}
                      onMouseEnter={() => setHoveredIdx(idx)}
                      onMouseLeave={() => setHoveredIdx(null)}
                    >
                      <span className="donut-dot" style={{ background: CHART_PALETTE[idx % CHART_PALETTE.length] }} />
                      <span className="donut-lbl">{p.label}</span>
                      <span className="donut-val">
                        {showValues ? `${formatNum(p.value)} (${pct}%)` : `${pct}%`}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>
          );
        })()
      ) : chartType === "horiz" ? (
        <svg viewBox={`0 0 ${width} ${height}`} className="chart-svg">
          {xVals.map((label, idx) => {
            const rowH = plotH / Math.max(xVals.length, 1);
            const hBarH = Math.max(10, Math.min(24, rowH - 6));
            const yPos = padT + idx * rowH + (rowH - hBarH) / 2;
            const wBar = Math.max(3, (yVals[idx] / maxY) * (plotW - 60));
            const shortLbl = String(label).length > 18 ? `${String(label).slice(0, 17)}…` : String(label);
            return (
              <g
                key={idx}
                onMouseEnter={() => setHoveredIdx(idx)}
                onMouseLeave={() => setHoveredIdx(null)}
              >
                <text x={padL - 8} y={yPos + hBarH / 2 + 4} textAnchor="end" fontSize="10.5" fill="#cbd5e1">
                  {shortLbl}
                </text>
                <rect
                  x={padL}
                  y={yPos}
                  width={wBar}
                  height={hBarH}
                  rx="3"
                  fill={hoveredIdx === idx ? "#4ade80" : CHART_PALETTE[idx % CHART_PALETTE.length]}
                >
                  <title>{`${label}: ${formatNum(yVals[idx])}`}</title>
                </rect>
                {showValues && (
                  <text x={padL + wBar + 6} y={yPos + hBarH / 2 + 4} fontSize="10" fill="#93c5fd">
                    {formatNum(yVals[idx])}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      ) : (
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

          {chartType === "line" || chartType === "area" ? (
            <>
              {chartType === "area" && areaPoints && (
                <polygon fill="rgba(79, 140, 255, 0.22)" points={areaPoints} />
              )}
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
                    {showValues && xVals.length <= 10 && (
                      <text x={cx} y={Math.max(padT + 10, cy - 8)} textAnchor="middle" fontSize="9.5" fill="#93c5fd">
                        {formatNum(yVals[idx])}
                      </text>
                    )}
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
                  {showValues && xVals.length <= 10 && (
                    <text
                      x={xPos + barW / 2}
                      y={Math.max(padT + 10, yPos - 5)}
                      textAnchor="middle"
                      fontSize="9.5"
                      fill="#93c5fd"
                    >
                      {formatNum(yVals[idx])}
                    </text>
                  )}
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
      )}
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
  const [authChecked, setAuthChecked] = useState(false);
  const [authUser, setAuthUser] = useState(null);
  const [authMode, setAuthMode] = useState("login"); // "login" | "signup"
  const [authName, setAuthName] = useState("");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authError, setAuthError] = useState("");
  const [authBusy, setAuthBusy] = useState(false);

  const [activeTab, setActiveTab] = useState("ask");
  const [activeSection, setActiveSection] = useState(() => {
    try {
      return window.localStorage.getItem(scopedKey(ACTIVE_SECTION_KEY)) || "general";
    } catch {
      return "general";
    }
  });
  const [customSections, setCustomSections] = useState(() => loadCustomSections());
  const [showNewSectionBox, setShowNewSectionBox] = useState(false);
  const [newSectionInput, setNewSectionInput] = useState("");
  const [confirmDeleteSection, setConfirmDeleteSection] = useState(null);
  const [deletingSection, setDeletingSection] = useState(false);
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
  const [uploadingFile, setUploadingFile] = useState(false);
  const [bridgeInfo, setBridgeInfo] = useState(null);
  const [bridgeAgents, setBridgeAgents] = useState([]);
  const [bridgeLoading, setBridgeLoading] = useState(false);
  const [bridgeCopied, setBridgeCopied] = useState(false);

  // Ask Query (Phase 5 Multi-Agent)
  const [question, setQuestion] = useState("");
  const [askTarget, setAskTarget] = useState("auto");
  const [askLoading, setAskLoading] = useState(false);
  const [chatHistory, setChatHistory] = useState(() => loadStoredChatHistory());
  const [activeTurnId, setActiveTurnId] = useState(() => {
    const stored = loadStoredChatHistory();
    return stored.length > 0 ? stored[stored.length - 1].id : "";
  });
  const [showChatThread, setShowChatThread] = useState(true);
  const [askResult, setAskResult] = useState(() => {
    const stored = loadStoredChatHistory();
    return stored.length > 0 ? stored[stored.length - 1].result : null;
  });
  const [devMode, setDevMode] = useState(() => loadDevMode());
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [askError, setAskError] = useState("");
  const [askView, setAskView] = useState("overview"); // "overview" | "analysis" | "tables" | "charts" | "logs"
  const [tablesSourceFilter, setTablesSourceFilter] = useState("all");
  const [tablesViewMode, setTablesViewMode] = useState(() => (loadDevMode() ? "both" : "tables")); // "both" | "tables" | "queries"
  const [tablesRowSearch, setTablesRowSearch] = useState("");
  const [sessionId, setSessionId] = useState(() => loadStoredSessionId());
  const [savedChats, setSavedChats] = useState(() => {
    const initial = loadSavedChats();
    const sid = loadStoredSessionId();
    const cur = loadStoredChatHistory();
    if (cur.length > 0 && !initial.some((c) => c.sessionId === sid)) {
      const updated = upsertSavedChat(initial, sid, cur);
      persistSavedChats(updated);
      return updated;
    }
    return initial;
  });
  const [memoryTurns, setMemoryTurns] = useState(() => loadStoredChatHistory().length);
  const [glossaryTerms, setGlossaryTerms] = useState([]);
  const [glossaryTermInput, setGlossaryTermInput] = useState("");
  const [glossaryDeptInput, setGlossaryDeptInput] = useState("");
  const [glossaryDefInput, setGlossaryDefInput] = useState("");
  const [shareUrl, setShareUrl] = useState("");
  const [shareReportId, setShareReportId] = useState("");
  const [shareError, setShareError] = useState("");
  const [sharedReportView, setSharedReportView] = useState(null);
  const [sharedReportLoading, setSharedReportLoading] = useState(false);
  const [sharedReportError, setSharedReportError] = useState("");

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
  const [evalHistory, setEvalHistory] = useState(null);
  const [evalRunning, setEvalRunning] = useState(false);
  const [evalError, setEvalError] = useState("");
  const [llmStatus, setLlmStatus] = useState(null);
  const [llmProvider, setLlmProvider] = useState("gemini");
  const [llmModel, setLlmModel] = useState("");
  const [llmApiKey, setLlmApiKey] = useState("");
  const [llmBaseUrl, setLlmBaseUrl] = useState("");
  const [llmAutoFailover, setLlmAutoFailover] = useState(true);
  const [llmFeedback, setLlmFeedback] = useState(null);
  const [llmBusy, setLlmBusy] = useState(false);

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

  const loadLogs = async (deptOverride) => {
    const rawDept = deptOverride !== undefined ? deptOverride : activeSection;
    const deptParam = !rawDept || rawDept === "all" ? "" : rawDept;
    try {
      const [logData, metricData, evalData, glossData, llmData] = await Promise.all([
        api.getQueryLogs(25, deptParam),
        api.getMetrics(deptParam),
        api.getEvalHistory(15),
        api.getGlossary(),
        api.getLlmConfig(),
      ]);
      setLogs(logData.logs || []);
      setMetrics(metricData || null);
      setEvalHistory(evalData || null);
      setGlossaryTerms(glossData?.terms || []);
      if (llmData) {
        setLlmStatus(llmData);
        setLlmProvider((prev) => prev || llmData.provider || "gemini");
        setLlmAutoFailover(llmData.auto_failover !== false);
      }
    } catch {
      // Ignore if backend unavailable
    }
  };

  const handleRunSelfEval = async () => {
    setEvalRunning(true);
    setEvalError("");
    try {
      await api.runSelfEval();
      const evalData = await api.getEvalHistory(15);
      setEvalHistory(evalData || null);
      await loadLogs();
    } catch (err) {
      setEvalError(err.message || "Evaluation run failed");
    } finally {
      setEvalRunning(false);
    }
  };

  const loadSchemas = async (sId = explorerStructId, mId = explorerSemiId) => {
    setSchemaLoading(true);
    try {
      const [sRes, mRes] = await Promise.allSettled([
        sId ? api.getStructuredSchema(sId) : Promise.resolve(null),
        mId ? api.getSemiStructuredSchema(mId) : Promise.resolve(null),
      ]);
      setStructSchema(sRes.status === "fulfilled" ? sRes.value : null);
      setSemiSchema(mRes.status === "fulfilled" ? mRes.value : null);
    } finally {
      setSchemaLoading(false);
    }
  };

  useEffect(() => {
    const match = window.location.pathname.match(/^\/report\/([A-Za-z0-9_-]+)/);
    if (match) {
      setAuthChecked(true);
      setSharedReportLoading(true);
      api
        .getReport(match[1])
        .then((doc) => setSharedReportView(doc))
        .catch((err) => setSharedReportError(err.message || "Shared report not found"))
        .finally(() => setSharedReportLoading(false));
      return;
    }

    const handleUnauthorized = () => {
      setActiveUserScope("");
      setAuthUser(null);
      setConnections(null);
      setStatus(null);
      setLogs([]);
      setMetrics(null);
      setGlossaryTerms([]);
      setChatHistory([]);
      setSavedChats([]);
      setAskResult(null);
      setCustomSections([]);
    };
    window.addEventListener("datasentinel:unauthorized", handleUnauthorized);

    const token = getAuthToken();
    if (!token) {
      setAuthChecked(true);
      return () => window.removeEventListener("datasentinel:unauthorized", handleUnauthorized);
    }

    api
      .me()
      .then((res) => {
        if (res?.user?.user_id) {
          applyAuthenticatedUser(res.user);
        } else {
          clearAuthToken();
        }
      })
      .catch(() => {
        clearAuthToken();
      })
      .finally(() => setAuthChecked(true));

    return () => window.removeEventListener("datasentinel:unauthorized", handleUnauthorized);
  }, []);

  useEffect(() => {
    if (!authUser) return;
    refreshAll();
    loadLogs(effectiveSection);
  }, [authUser?.user_id]);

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

  const refreshBridgeStatus = async () => {
    try {
      const res = await api.getBridgeStatus();
      setBridgeAgents(res.agents || []);
    } catch {
      // ignore background status errors
    }
  };

  useEffect(() => {
    if (!authUser || activeTab !== "connect") return;
    refreshBridgeStatus();
  }, [activeTab, authUser?.user_id]);

  const handleGenerateBridgeToken = async () => {
    setBridgeLoading(true);
    setBridgeCopied(false);
    try {
      const res = await api.createBridgeToken();
      setBridgeInfo(res);
      setBridgeAgents(res.connected_agents || []);
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    } finally {
      setBridgeLoading(false);
    }
  };

  const handleUploadFile = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setConnFeedback(null);
    if (file.size > 10 * 1024 * 1024) {
      setConnFeedback({ ok: false, text: "Uploaded file exceeds 10 MB limit." });
      return;
    }
    setUploadingFile(true);
    try {
      const contentBase64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
          const dataUrl = String(reader.result || "");
          const commaIdx = dataUrl.indexOf(",");
          resolve(commaIdx >= 0 ? dataUrl.slice(commaIdx + 1) : dataUrl);
        };
        reader.onerror = () => reject(new Error("Could not read selected file."));
        reader.readAsDataURL(file);
      });
      const targetDept =
        addDept.trim() ||
        (effectiveSection !== "all" && effectiveSection !== "general" ? formatSectionLabel(effectiveSection) : "");
      const res = await api.uploadSource({
        name: addName.trim() || file.name.replace(/\.[^.]+$/, ""),
        department: targetDept,
        filename: file.name,
        content_base64: contentBase64,
        included: addIncluded,
      });
      setConnFeedback({
        ok: true,
        text: `Uploaded '${res.name}'${res.department ? ` (${res.department})` : ""} — ${res.table_count ?? res.entity_count ?? 0} tables/collections ready.`,
      });
      setAddName("");
      await refreshAll();
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message || "File upload failed." });
    } finally {
      setUploadingFile(false);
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
    const targetDept =
      addDept.trim() || (effectiveSection !== "all" && effectiveSection !== "general" ? formatSectionLabel(effectiveSection) : "");
    try {
      let res;
      if (addType === "structured") {
        res = await api.connectStructured(finalName, uri, targetDept, addIncluded);
        setConnFeedback({
          ok: true,
          text: `Added Structured DB '${res.name}'${res.department ? ` (${res.department})` : ""} — ${res.dialect}, ${res.table_count} tables. Agent considers: ${res.included ? "Yes" : "No"}.`,
        });
      } else if (addType === "semi_structured") {
        res = await api.connectSemiStructured(finalName, uri, targetDept, addIncluded);
        setConnFeedback({
          ok: true,
          text: `Added Semi-Structured DB '${res.name}'${res.department ? ` (${res.department})` : ""} — ${res.kind}, ${res.entity_count} collections. Agent considers: ${res.included ? "Yes" : "No"}.`,
        });
      } else {
        res = await api.connectVector({
          name: finalName,
          department: targetDept,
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
      if (targetDept) {
        const key = normalizeSectionKey(targetDept);
        setActiveSection(key);
        try {
          window.localStorage.setItem(scopedKey(ACTIVE_SECTION_KEY), key);
        } catch {
          // ignore
        }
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
    setShareUrl("");
    setShareError("");
    try {
      const deptScope = effectiveSection === "all" ? "" : effectiveSection;
      const result = await api.askQuestion(q, tgt, sessionId, deptScope);
      const turn = {
        id: `turn-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        question: q,
        target: tgt,
        timestamp: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        result,
      };
      setChatHistory((prev) => {
        const next = [...prev, turn].slice(-12);
        saveChatHistory(next);
        setSavedChats((prevChats) => {
          const updated = upsertSavedChat(prevChats, sessionId, next, effectiveSection);
          persistSavedChats(updated);
          return updated;
        });
        return next;
      });
      setActiveTurnId(turn.id);
      setAskResult(result);
      setTablesSourceFilter("all");
      setMemoryTurns((prev) => Math.max(result.memory_turns || 0, prev + 1));
      setAskView("overview");
      if (!overrideQuestion) setQuestion("");
      loadLogs(effectiveSection);
    } catch (err) {
      setAskError(err.message);
    } finally {
      setAskLoading(false);
    }
  };

  const applyAuthenticatedUser = (user) => {
    setActiveUserScope(user.user_id);
    setAuthUser(user);
    setConnections(null);
    setStatus(null);
    setStatusError("");
    setConnFeedback(null);
    setAskError("");
    setShareUrl("");
    setShareError("");

    let sec = "general";
    try {
      sec = window.localStorage.getItem(scopedKey(ACTIVE_SECTION_KEY)) || "general";
    } catch {
      sec = "general";
    }
    setActiveSection(sec);
    setCustomSections(loadCustomSections());
    const storedHist = loadStoredChatHistory();
    const storedSaved = loadSavedChats();
    const sid = loadStoredSessionId();
    setSessionId(sid);
    setChatHistory(storedHist);
    setSavedChats(storedSaved);
    setActiveTurnId(storedHist.length > 0 ? storedHist[storedHist.length - 1].id : "");
    setAskResult(storedHist.length > 0 ? storedHist[storedHist.length - 1].result : null);
    setMemoryTurns(storedHist.length);
  };

  const handleAuthSubmit = async (e) => {
    e.preventDefault();
    setAuthError("");
    if (!authEmail.trim() || !authPassword) {
      setAuthError("Please enter your email and password.");
      return;
    }
    if (authMode === "signup" && authPassword.length < 6) {
      setAuthError("Password must be at least 6 characters.");
      return;
    }
    setAuthBusy(true);
    try {
      const res =
        authMode === "signup"
          ? await api.signup(authName.trim(), authEmail.trim(), authPassword)
          : await api.login(authEmail.trim(), authPassword);
      setAuthToken(res.token);
      setAuthPassword("");
      applyAuthenticatedUser(res.user);
    } catch (err) {
      setAuthError(err.message || "Authentication failed.");
    } finally {
      setAuthBusy(false);
    }
  };

  const handleSignOut = () => {
    clearAuthToken();
    setActiveUserScope("");
    setAuthUser(null);
    setConnections(null);
    setStatus(null);
    setLogs([]);
    setMetrics(null);
    setGlossaryTerms([]);
    setChatHistory([]);
    setSavedChats([]);
    setAskResult(null);
    setCustomSections([]);
    setAuthError("");
  };

  const handleSelectTurn = (turn) => {
    if (!turn?.result) return;
    setActiveTurnId(turn.id);
    setAskResult(turn.result);
    setTablesSourceFilter("all");
    setAskView("overview");
    setShareUrl("");
    setShareError("");
  };

  const handleLoadSavedChat = (chat) => {
    if (!chat?.turns?.length) return;
    const chatSec = normalizeSectionKey(chat.section || effectiveSection);
    if (chatHistory.length > 0) {
      setSavedChats((prevChats) => {
        const updated = upsertSavedChat(prevChats, sessionId, chatHistory, effectiveSection);
        persistSavedChats(updated);
        return updated;
      });
    }
    const lastTurn = chat.turns[chat.turns.length - 1];
    try {
      window.localStorage.setItem(scopedKey(SESSION_STORAGE_KEY), chat.sessionId);
      window.localStorage.setItem(scopedKey(ACTIVE_SECTION_KEY), chatSec);
    } catch {
      // ignore storage errors
    }
    saveChatHistory(chat.turns);
    setActiveSection(chatSec);
    setSessionId(chat.sessionId);
    setChatHistory(chat.turns);
    setActiveTurnId(lastTurn.id);
    setAskResult(lastTurn.result || null);
    setTablesSourceFilter("all");
    setMemoryTurns(chat.turns.length);
    setAskView("overview");
    setActiveTab("ask");
    setShareUrl("");
    setShareError("");
  };

  const handleDeleteSavedChat = async (e, targetSid) => {
    e.stopPropagation();
    try {
      await api.clearSession(targetSid);
    } catch {
      // ignore reset errors
    }
    setSavedChats((prev) => {
      const next = prev.filter((c) => c.sessionId !== targetSid);
      persistSavedChats(next);
      return next;
    });
    if (targetSid === sessionId) {
      try {
        window.localStorage.removeItem(scopedKey(CHAT_STORAGE_KEY));
      } catch {
        // ignore storage errors
      }
      setChatHistory([]);
      setActiveTurnId("");
      setAskResult(null);
      setMemoryTurns(0);
    }
  };

  const handleNewChat = async () => {
    if (chatHistory.length > 0) {
      setSavedChats((prevChats) => {
        const updated = upsertSavedChat(prevChats, sessionId, chatHistory, effectiveSection);
        persistSavedChats(updated);
        return updated;
      });
    }
    const nextSid = `sess-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    try {
      window.localStorage.setItem(scopedKey(SESSION_STORAGE_KEY), nextSid);
      window.localStorage.removeItem(scopedKey(CHAT_STORAGE_KEY));
    } catch {
      // ignore storage errors
    }
    setSessionId(nextSid);
    setMemoryTurns(0);
    setChatHistory([]);
    setActiveTurnId("");
    setAskResult(null);
    setTablesSourceFilter("all");
    setShareUrl("");
    setShareError("");
  };

  const handleSelectSection = (nextSectionKey) => {
    const cleanKey = normalizeSectionKey(nextSectionKey);
    if (cleanKey === effectiveSection) return;

    let latestChats = savedChats;
    if (chatHistory.length > 0) {
      latestChats = upsertSavedChat(savedChats, sessionId, chatHistory, effectiveSection);
      setSavedChats(latestChats);
      persistSavedChats(latestChats);
    }

    try {
      window.localStorage.setItem(scopedKey(ACTIVE_SECTION_KEY), cleanKey);
    } catch {
      // ignore storage errors
    }
    setActiveSection(cleanKey);
    setTablesSourceFilter("all");
    setConnFeedback(null);
    setAskError("");
    setShareUrl("");
    setShareError("");
    loadLogs(cleanKey);

    const matchingChat = latestChats.find(
      (c) => cleanKey === "all" || normalizeSectionKey(c.section || "sales") === cleanKey
    );
    if (matchingChat && matchingChat.turns?.length > 0) {
      const lastTurn = matchingChat.turns[matchingChat.turns.length - 1];
      try {
        window.localStorage.setItem(scopedKey(SESSION_STORAGE_KEY), matchingChat.sessionId);
      } catch {
        // ignore
      }
      saveChatHistory(matchingChat.turns);
      setSessionId(matchingChat.sessionId);
      setChatHistory(matchingChat.turns);
      setActiveTurnId(lastTurn.id);
      setAskResult(lastTurn.result || null);
      setMemoryTurns(matchingChat.turns.length);
    } else {
      const freshSid = `sess-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
      try {
        window.localStorage.setItem(scopedKey(SESSION_STORAGE_KEY), freshSid);
        window.localStorage.removeItem(scopedKey(CHAT_STORAGE_KEY));
      } catch {
        // ignore
      }
      setSessionId(freshSid);
      setChatHistory([]);
      setActiveTurnId("");
      setAskResult(null);
      setMemoryTurns(0);
    }
  };

  const handleCreateSection = (e) => {
    e.preventDefault();
    const raw = newSectionInput.trim();
    if (!raw) return;
    const key = normalizeSectionKey(raw);
    const label = formatSectionLabel(raw);
    setCustomSections((prev) => {
      if (prev.some((c) => c.key === key)) return prev;
      const next = [...prev, { key, label }];
      try {
        window.localStorage.setItem(scopedKey(CUSTOM_SECTIONS_KEY), JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
    setNewSectionInput("");
    setShowNewSectionBox(false);
    setAddDept(label);
    setActiveTab("connect");
    handleSelectSection(key);
  };

  const handleDeleteSection = async (sec) => {
    if (!sec?.key || sec.key === "all") return;
    setDeletingSection(true);
    try {
      const targetSources = rawAllSources.filter(
        (s) => normalizeSectionKey(s?.department) === sec.key
      );
      for (const src of targetSources) {
        await api.removeSource(src.id);
      }

      const nextCustom = customSections.filter((c) => c.key !== sec.key);
      setCustomSections(nextCustom);
      try {
        window.localStorage.setItem(scopedKey(CUSTOM_SECTIONS_KEY), JSON.stringify(nextCustom));
      } catch {
        // ignore
      }

      const toDeleteChats = savedChats.filter(
        (c) => normalizeSectionKey(c.section || "sales") === sec.key
      );
      for (const ch of toDeleteChats) {
        try {
          await api.clearSession(ch.sessionId);
        } catch {
          // ignore
        }
      }
      const remainingChats = savedChats.filter(
        (c) => normalizeSectionKey(c.section || "sales") !== sec.key
      );
      setSavedChats(remainingChats);
      persistSavedChats(remainingChats);

      const remainingBuckets = sectionBuckets.filter((b) => b.key !== sec.key);
      const nextSection = remainingBuckets[0]?.key || "all";
      if (effectiveSection === sec.key) {
        try {
          window.localStorage.setItem(scopedKey(ACTIVE_SECTION_KEY), nextSection);
        } catch {
          // ignore
        }
        setActiveSection(nextSection);
        const matchChat = remainingChats.find(
          (c) => nextSection === "all" || normalizeSectionKey(c.section || "sales") === nextSection
        );
        if (matchChat && matchChat.turns?.length > 0) {
          const lastTurn = matchChat.turns[matchChat.turns.length - 1];
          saveChatHistory(matchChat.turns);
          setSessionId(matchChat.sessionId);
          setChatHistory(matchChat.turns);
          setActiveTurnId(lastTurn.id);
          setAskResult(lastTurn.result || null);
          setMemoryTurns(matchChat.turns.length);
        } else {
          try {
            window.localStorage.removeItem(scopedKey(CHAT_STORAGE_KEY));
          } catch {
            // ignore
          }
          setChatHistory([]);
          setActiveTurnId("");
          setAskResult(null);
          setMemoryTurns(0);
        }
      }
      setConfirmDeleteSection(null);
      setConnFeedback({
        ok: true,
        text: `Deleted workspace section '${sec.label}'${targetSources.length ? ` and disconnected ${targetSources.length} source(s)` : ""}.`,
      });
      await refreshAll();
      await loadLogs(effectiveSection === sec.key ? nextSection : effectiveSection);
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message || "Could not delete section." });
    } finally {
      setDeletingSection(false);
    }
  };

  const handleAddGlossary = async (e) => {
    e.preventDefault();
    if (!glossaryTermInput.trim() || !glossaryDefInput.trim()) return;
    const deptTag =
      glossaryDeptInput.trim() ||
      (effectiveSection !== "all" && effectiveSection !== "general" ? formatSectionLabel(effectiveSection) : "");
    try {
      await api.addGlossaryTerm(glossaryTermInput.trim(), glossaryDefInput.trim(), deptTag);
      setGlossaryTermInput("");
      setGlossaryDeptInput("");
      setGlossaryDefInput("");
      const data = await api.getGlossary();
      setGlossaryTerms(data?.terms || []);
      setConnFeedback({ ok: true, text: "Saved business glossary rule." });
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleDeleteGlossary = async (termId) => {
    try {
      await api.deleteGlossaryTerm(termId);
      const data = await api.getGlossary();
      setGlossaryTerms(data?.terms || []);
    } catch (err) {
      setConnFeedback({ ok: false, text: err.message });
    }
  };

  const handleShareReport = async () => {
    if (!askResult) return;
    setShareError("");
    try {
      const activeQuestion =
        chatHistory.find((t) => t.id === activeTurnId)?.question || question || "DataSentinel Report";
      const res = await api.createReport(activeQuestion, askResult, 7);
      const fullUrl = `${window.location.origin}${res.share_path}`;
      setShareUrl(fullUrl);
      setShareReportId(res.report_id || "");
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(fullUrl).catch(() => {});
      }
    } catch (err) {
      setShareError(err.message || "Could not create shared snapshot.");
    }
  };

  const handleRevokeShareReport = async () => {
    if (!shareReportId) return;
    try {
      await api.revokeReport(shareReportId);
      setShareUrl("");
      setShareReportId("");
    } catch (err) {
      setShareError(err.message || "Could not revoke shared link.");
    }
  };

  const handleSelectLlmProvider = (prov) => {
    setLlmProvider(prov);
    const meta = (llmStatus?.available_providers || []).find((p) => p.provider === prov);
    setLlmModel(meta?.default_model || llmStatus?.default_models?.[prov] || "");
    setLlmBaseUrl(meta?.base_url || "");
    setLlmApiKey("");
    setLlmFeedback(null);
  };

  const handleApplyLlm = async (e) => {
    if (e) e.preventDefault();
    setLlmBusy(true);
    setLlmFeedback(null);
    try {
      const updated = await api.configureLlm({
        provider: llmProvider,
        model: llmModel.trim(),
        api_key: llmApiKey.trim(),
        base_url: llmBaseUrl.trim(),
        auto_failover: llmAutoFailover,
      });
      setLlmStatus(updated);
      setLlmApiKey("");
      setLlmFeedback({
        ok: true,
        text: `Active LLM set to ${updated.provider} (${updated.model})${updated.auto_failover ? " with Auto-Failover ON" : ""}.`,
      });
    } catch (err) {
      setLlmFeedback({ ok: false, text: err.message });
    } finally {
      setLlmBusy(false);
    }
  };

  const handleTestLlm = async () => {
    setLlmBusy(true);
    setLlmFeedback(null);
    try {
      const res = await api.testLlm({
        provider: llmProvider,
        model: llmModel.trim(),
        api_key: llmApiKey.trim(),
        base_url: llmBaseUrl.trim(),
      });
      setLlmFeedback({
        ok: res.connected,
        text: res.connected
          ? `${res.provider} (${res.model}) reachable! Reply: ${res.reply}`
          : `${res.provider} failed: ${res.error}`,
      });
    } catch (err) {
      setLlmFeedback({ ok: false, text: err.message });
    } finally {
      setLlmBusy(false);
    }
  };

  const rawStructSources =
    (status?.structured?.sources?.length ? status.structured.sources : connections?.structured?.sources) ||
    [];
  const rawSemiSources =
    (status?.semi_structured?.sources?.length
      ? status.semi_structured.sources
      : connections?.semi_structured?.sources) || [];
  const rawVecSources =
    (status?.unstructured?.sources?.length
      ? status.unstructured.sources
      : connections?.unstructured?.sources) || [];
  const rawAllSources = connections?.all_sources || [...rawStructSources, ...rawSemiSources, ...rawVecSources];

  const sectionMap = new Map();
  for (const s of rawAllSources) {
    const key = normalizeSectionKey(s.department);
    if (!sectionMap.has(key)) {
      sectionMap.set(key, { key, label: formatSectionLabel(s.department), count: 0 });
    }
    sectionMap.get(key).count += 1;
  }
  for (const cs of customSections) {
    if (cs?.key && !sectionMap.has(cs.key)) {
      sectionMap.set(cs.key, { key: cs.key, label: cs.label || formatSectionLabel(cs.key), count: 0 });
    }
  }
  const sectionBuckets = Array.from(sectionMap.values());
  const effectiveSection =
    activeSection === "all" || sectionMap.has(activeSection)
      ? activeSection
      : sectionBuckets[0]?.key || "all";

  const matchesActiveSection = (src) =>
    effectiveSection === "all" || normalizeSectionKey(src?.department) === effectiveSection;

  const structSources = rawStructSources.filter(matchesActiveSection);
  const semiSources = rawSemiSources.filter(matchesActiveSection);
  const vecSources = rawVecSources.filter(matchesActiveSection);
  const allSources = rawAllSources.filter(matchesActiveSection);
  const includedSources = allSources.filter((s) => s.included);

  const visibleSavedChats = savedChats.filter(
    (c) => effectiveSection === "all" || normalizeSectionKey(c.section || "sales") === effectiveSection
  );

  const sectionSourceNames = new Set(
    allSources.flatMap((s) =>
      [s.display_name, s.name]
        .filter(Boolean)
        .map((val) => String(val).trim().toLowerCase())
    )
  );
  const sectionLogs =
    effectiveSection === "all"
      ? logs
      : logs.filter((l) =>
          l?.department
            ? normalizeSectionKey(l.department) === effectiveSection
            : sectionSourceNames.has(String(l?.source_name || "").trim().toLowerCase())
        );

  const sectionGlossaryTerms =
    effectiveSection === "all"
      ? glossaryTerms
      : glossaryTerms.filter(
          (g) => !g.department || normalizeSectionKey(g.department) === effectiveSection
        );

  useEffect(() => {
    const nextStructId = structSources.some((s) => s.id === explorerStructId)
      ? explorerStructId
      : (structSources[0]?.id || "");
    if (nextStructId !== explorerStructId) {
      setExplorerStructId(nextStructId);
    }
    const nextStructObj = structSources.find((s) => s.id === nextStructId);
    const nextStructKeys = Object.keys(nextStructObj?.entities || {});
    if (nextStructKeys.length === 0) {
      if (selectedStructEntity !== "") setSelectedStructEntity("");
      setStructRows([]);
    } else if (!nextStructKeys.includes(selectedStructEntity)) {
      setSelectedStructEntity(nextStructKeys[0]);
    }

    const nextSemiId = semiSources.some((s) => s.id === explorerSemiId)
      ? explorerSemiId
      : (semiSources[0]?.id || "");
    if (nextSemiId !== explorerSemiId) {
      setExplorerSemiId(nextSemiId);
    }
    const nextSemiObj = semiSources.find((s) => s.id === nextSemiId);
    const nextSemiKeys = Object.keys(nextSemiObj?.entities || {});
    if (nextSemiKeys.length === 0) {
      if (selectedSemiEntity !== "") setSelectedSemiEntity("");
      setSemiDocs([]);
    } else if (!nextSemiKeys.includes(selectedSemiEntity)) {
      setSelectedSemiEntity(nextSemiKeys[0]);
    }

    const nextIngestSemiId = semiSources.some((s) => s.id === ingestSemiSourceId)
      ? ingestSemiSourceId
      : (semiSources[0]?.id || "");
    if (nextIngestSemiId !== ingestSemiSourceId) {
      setIngestSemiSourceId(nextIngestSemiId);
    }
    const nextIngestSemiObj = semiSources.find((s) => s.id === nextIngestSemiId);
    const nextIngestKeys = Object.keys(nextIngestSemiObj?.entities || {});
    if (nextIngestKeys.length === 0) {
      if (ingestEntity !== "") setIngestEntity("");
    } else if (!nextIngestKeys.includes(ingestEntity)) {
      setIngestEntity(nextIngestKeys[0]);
    }

    const nextVecId = vecSources.some((s) => s.id === explorerVecId)
      ? explorerVecId
      : (vecSources[0]?.id || "");
    if (nextVecId !== explorerVecId) {
      setExplorerVecId(nextVecId);
    }
    if (!nextVecId) {
      setVecChunks([]);
    }

    const nextIngestVecId = vecSources.some((s) => s.id === ingestVecSourceId)
      ? ingestVecSourceId
      : (vecSources[0]?.id || "");
    if (nextIngestVecId !== ingestVecSourceId) {
      setIngestVecSourceId(nextIngestVecId);
    }
  }, [effectiveSection, rawStructSources.length, rawSemiSources.length, rawVecSources.length, status, connections]);

  const activeExplorerStruct = structSources.find((s) => s.id === explorerStructId) || structSources[0];
  const activeExplorerSemi = semiSources.find((s) => s.id === explorerSemiId) || semiSources[0];
  const structEntities = Object.keys(
    activeExplorerStruct?.entities || (effectiveSection === "all" ? status?.structured?.entities : null) || {}
  );
  const semiEntities = Object.keys(
    activeExplorerSemi?.entities || (effectiveSection === "all" ? status?.semi_structured?.entities : null) || {}
  );
  const ingestSemiObj = semiSources.find((s) => s.id === ingestSemiSourceId) || semiSources[0];
  const ingestSemiEntities = Object.keys(
    ingestSemiObj?.entities || (effectiveSection === "all" ? status?.semi_structured?.entities : null) || {}
  );

  useEffect(() => {
    if (!authUser) return;
    loadLogs(effectiveSection);
  }, [effectiveSection, authUser?.user_id]);

  useEffect(() => {
    if (!authUser || activeTab !== "schema") return;
    loadSchemas(explorerStructId, explorerSemiId);
    loadLogs(effectiveSection);
  }, [activeTab, explorerStructId, explorerSemiId, effectiveSection, authUser?.user_id]);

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

  if (window.location.pathname.startsWith("/report/")) {
    const snap = sharedReportView?.payload || null;
    return (
      <div style={{ maxWidth: 1120, margin: "28px auto", padding: "0 20px" }}>
        <div className="panel">
          <div className="topbar" style={{ marginBottom: 12 }}>
            <div>
              <h2 style={{ margin: 0 }}>DataSentinel AI — Shared Read-Only Report</h2>
              <p className="card-sub" style={{ margin: 0 }}>
                {sharedReportView
                  ? `Snapshot ${sharedReportView.report_id} · Created ${sharedReportView.created_at}`
                  : "Loading shared snapshot..."}
              </p>
            </div>
            <a href="/" className="btn-secondary" style={{ textDecoration: "none" }}>
              ← Open Full Workspace
            </a>
          </div>
          {sharedReportLoading && <p className="card-sub">Loading shared report...</p>}
          {sharedReportError && <div className="alert error">{sharedReportError}</div>}
          {snap && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="card">
                <div className="card-label">Question</div>
                <div style={{ fontWeight: 600, fontSize: "1.02rem" }}>{sharedReportView.question}</div>
              </div>
              <div className="direct-answer-card">
                <div className="topbar" style={{ marginBottom: 6 }}>
                  <div className="direct-answer-label" style={{ marginBottom: 0 }}>
                    Plain-English Answer
                  </div>
                  {snap.trust_report?.total_claims > 0 && (
                    <span className={`badge ${snap.trust_report.flagged_count > 0 ? "warn" : "ok"}`}>
                      {snap.trust_report.flagged_count > 0
                        ? `⚠ ${snap.trust_report.flagged_count} Unsupported Claim(s)`
                        : `✓ Verified ${snap.trust_report.trust_score_pct}%`}
                    </span>
                  )}
                </div>
                <FormattedAnswer text={splitExecutiveAnswer(snap.answer || "").executive} />
              </div>
              {snap.trust_report?.claims?.length > 0 && (
                <TrustProofPanel trustReport={snap.trust_report} />
              )}
              {snap.analytics_summary && Object.keys(snap.analytics_summary.layers || {}).length > 0 && (
                <KpiCards analyticsSummary={snap.analytics_summary} />
              )}
              {(snap.analytics_summary?.decisions || []).length > 0 && (
                <DeepAnalysisPanel analyticsSummary={snap.analytics_summary} />
              )}
              {(snap.charts || []).length > 0 && (
                <div className="split-grid">
                  {snap.charts.map((c, idx) => (
                    <VisualChartCard
                      key={c.source_id || idx}
                      chart={c}
                      rows={findMatchingSourceRows(c, snap.source_results)}
                    />
                  ))}
                </div>
              )}
              {(snap.source_results || []).map((sr, idx) => (
                <div key={idx} className="card">
                  <div className="topbar" style={{ marginBottom: 6 }}>
                    <strong>{sr.display_name || sr.source_name}</strong>
                  </div>
                  <DataTable
                    rows={sr.rows || []}
                    exportName={`${sr.source_name || "report"}_results`}
                  />
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    );
  }

  if (!authChecked) {
    return (
      <div className="auth-shell">
        <div className="auth-card" style={{ textAlign: "center" }}>
          <h2 style={{ margin: "0 0 8px" }}>DataSentinel AI</h2>
          <p className="card-sub" style={{ margin: 0 }}>Checking workspace session...</p>
        </div>
      </div>
    );
  }

  if (!authUser) {
    return (
      <div className="auth-shell">
        <div className="auth-card">
          <div style={{ textAlign: "center" }}>
            <h1 style={{ margin: 0, fontSize: "1.45rem" }}>DataSentinel AI</h1>
            <p className="card-sub" style={{ marginTop: 4 }}>
              Private multi-source analytics workspace
            </p>
          </div>

          <div className="auth-tabs">
            <button
              type="button"
              className={`subtab-btn ${authMode === "login" ? "active" : ""}`}
              onClick={() => {
                setAuthMode("login");
                setAuthError("");
              }}
            >
              Sign In
            </button>
            <button
              type="button"
              className={`subtab-btn ${authMode === "signup" ? "active" : ""}`}
              onClick={() => {
                setAuthMode("signup");
                setAuthError("");
              }}
            >
              Create Account
            </button>
          </div>

          {authError && (
            <div className="alert error" style={{ marginBottom: 12 }}>
              {authError}
            </div>
          )}

          <form className="auth-form" onSubmit={handleAuthSubmit}>
            {authMode === "signup" && (
              <div className="auth-field">
                <label htmlFor="auth-name">Full Name</label>
                <input
                  id="auth-name"
                  className="ask-input"
                  value={authName}
                  onChange={(e) => setAuthName(e.target.value)}
                  placeholder="Alex Rivera"
                  autoComplete="name"
                />
              </div>
            )}
            <div className="auth-field">
              <label htmlFor="auth-email">Work Email</label>
              <input
                id="auth-email"
                type="email"
                className="ask-input"
                value={authEmail}
                onChange={(e) => setAuthEmail(e.target.value)}
                placeholder="you@company.com"
                autoComplete="email"
                required
              />
            </div>
            <div className="auth-field">
              <label htmlFor="auth-password">Password</label>
              <input
                id="auth-password"
                type="password"
                className="ask-input"
                value={authPassword}
                onChange={(e) => setAuthPassword(e.target.value)}
                placeholder={authMode === "signup" ? "Minimum 6 characters" : "Enter password"}
                autoComplete={authMode === "signup" ? "new-password" : "current-password"}
                required
              />
            </div>
            <button type="submit" className="btn" disabled={authBusy} style={{ marginTop: 4 }}>
              {authBusy
                ? "Please wait..."
                : authMode === "signup"
                ? "Create Account & Enter Workspace"
                : "Sign In"}
            </button>
          </form>

          <div className="chips" style={{ justifyContent: "center", marginTop: 16 }}>
            <span className="badge ok">Private Per-User DBs</span>
            <span className="badge ok">Encrypted URI Vault</span>
            <span className="badge active">Read-Only SQL/NoSQL</span>
          </div>
          <p className="card-sub" style={{ textAlign: "center", marginTop: 12, fontSize: "0.74rem" }}>
            Demo workspace: avoid sensitive/production data on free tiers. Password reset is not available yet.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="layout">
      {mobileSidebarOpen && (
        <div
          className="sidebar-backdrop"
          onClick={() => setMobileSidebarOpen(false)}
        />
      )}
      <aside className={`sidebar ${mobileSidebarOpen ? "open" : ""}`}>
        <div className="brand" style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
          <div>
            <h1>DataSentinel AI</h1>
            <p>{devMode ? "Multi-Source LangGraph Platform" : "Executive Business Analytics"}</p>
          </div>
          <button
            type="button"
            className="sidebar-close-btn"
            onClick={() => setMobileSidebarOpen(false)}
            aria-label="Close sidebar"
          >
            ✕
          </button>
        </div>

        {devMode ? (
          <>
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
              <div className="phase-item">
                <span>Trust Verifier</span>
                <span className="badge ok">Claim Proof</span>
              </div>
              <div className="phase-item">
                <span>Self-Eval Gate</span>
                <span
                  className={`badge ${
                    evalHistory?.latest?.regression_status === "regression" ? "blocked" : "ok"
                  }`}
                >
                  {evalHistory?.latest ? `${evalHistory.latest.answer_accuracy_pct}%` : "30Q + 34Atk"}
                </span>
              </div>
              <div className="phase-item">
                <span>Active LLM</span>
                <span className={`badge ${llmStatus?.configured ? "ok" : "planned"}`}>
                  {llmStatus?.provider ? llmStatus.provider.toUpperCase() : "FALLBACK"}
                </span>
              </div>
            </div>
          </>
        ) : (
          <div className="phase-list">
            <div className="phase-item active">
              <span>Data Protection</span>
              <span className="badge ok">Read-Only</span>
            </div>
            <div className="phase-item">
              <span>Fact Checking</span>
              <span className="badge ok">Verified</span>
            </div>
          </div>
        )}

        <div className="sidebar-section-title">{devMode ? "Live Telemetry" : "Workspace Activity"}</div>
        <div className="sidebar-stat-grid">
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">
              {includedSources.length}/{allSources.length}
            </div>
            <div className="sidebar-stat-lbl">{devMode ? "Active Sources" : "Data Sources"}</div>
          </div>
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">{metrics?.audit?.total_queries ?? 0}</div>
            <div className="sidebar-stat-lbl">{devMode ? "Total Queries" : "Questions"}</div>
          </div>
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">{metrics?.audit?.blocked_count ?? 0}</div>
            <div className="sidebar-stat-lbl">{devMode ? "Blocked Attacks" : "Blocked Risks"}</div>
          </div>
          <div className="sidebar-stat">
            <div className="sidebar-stat-val">{metrics?.audit?.avg_execution_ms ?? 0} ms</div>
            <div className="sidebar-stat-lbl">{devMode ? "Avg Latency" : "Avg Speed"}</div>
          </div>
        </div>

        <div className="sidebar-section-title" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span>
            Previous Chats ({visibleSavedChats.length})
          </span>
          <button
            type="button"
            className="sidebar-mini-btn"
            onClick={() => {
              setMobileSidebarOpen(false);
              handleNewChat();
            }}
            title="Archive current chat and start a new one"
          >
            + New
          </button>
        </div>
        <div className="saved-chat-list">
          {visibleSavedChats.length === 0 ? (
            <div className="card-sub" style={{ marginTop: 0, fontSize: "0.75rem" }}>
              Conversations in {effectiveSection === "all" ? "all sections" : formatSectionLabel(effectiveSection)} appear here.
            </div>
          ) : (
            visibleSavedChats.map((chat) => {
              const isCurrent = chat.sessionId === sessionId && chatHistory.length > 0;
              return (
                <div
                  key={chat.sessionId}
                  role="button"
                  tabIndex={0}
                  onClick={() => {
                    setMobileSidebarOpen(false);
                    handleLoadSavedChat(chat);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      setMobileSidebarOpen(false);
                      handleLoadSavedChat(chat);
                    }
                  }}
                  className={`saved-chat-item ${isCurrent ? "active" : ""}`}
                >
                  <div className="saved-chat-title">{chat.title}</div>
                  <div className="saved-chat-meta">
                    <span>
                      {chat.turns?.length || 0} turn{(chat.turns?.length || 0) === 1 ? "" : "s"}
                      {chat.updatedAt ? ` · ${chat.updatedAt}` : ""}
                    </span>
                    <button
                      type="button"
                      className="saved-chat-del"
                      onClick={(e) => handleDeleteSavedChat(e, chat.sessionId)}
                      title="Delete saved chat"
                    >
                      ✕
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>

        <div style={{ marginTop: "auto", paddingTop: 10, borderTop: "1px solid var(--border)", display: "flex", flexDirection: "column", gap: 8 }}>
          <div className="user-account-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: "0.82rem", fontWeight: 700, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {authUser.name || "Workspace User"}
                </div>
                <div style={{ fontSize: "0.72rem", color: "var(--muted)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {authUser.email}
                </div>
              </div>
              <button
                type="button"
                className="btn-secondary"
                style={{ fontSize: "0.72rem", padding: "4px 8px", flexShrink: 0 }}
                onClick={handleSignOut}
              >
                Sign Out
              </button>
            </div>
          </div>
          <button
            type="button"
            className="btn-secondary"
            style={{ width: "100%", fontSize: "0.76rem", padding: "6px 10px" }}
            onClick={() => {
              setDevMode((prev) => {
                const next = !prev;
                try {
                  window.localStorage.setItem(DEV_MODE_STORAGE_KEY, next ? "1" : "0");
                } catch {
                  // ignore
                }
                if (!next) {
                  if (askTarget === "admin") setAskTarget("auto");
                  if (schemaSubTab === "eval") setSchemaSubTab("schemas");
                  setTablesViewMode("tables");
                } else {
                  setTablesViewMode("both");
                }
                return next;
              });
            }}
          >
            {devMode ? "Switch to Business View" : "Developer Tools: Off"}
          </button>
        </div>
      </aside>

      <main className="main">
        <div className="topbar">
          <div style={{ display: "flex", alignItems: "flex-start", gap: 10, minWidth: 0 }}>
            <button
              type="button"
              className="mobile-menu-btn"
              onClick={() => setMobileSidebarOpen(true)}
              aria-label="Open workspace menu"
            >
              ☰ Menu
            </button>
            <div style={{ minWidth: 0 }}>
              <h2 style={{ margin: 0, fontSize: "1.2rem" }}>
                {devMode ? "DataSentinel Multi-Agent Workspace" : "DataSentinel Business Workspace"}
              </h2>
              <p className="card-sub" style={{ margin: 0 }}>
                {devMode
                  ? "Multi-Source SQL + MongoDB/JSON + pgvector + Visual Analytics"
                  : "Ask questions, inspect KPIs, and share verified charts across all your company data"}
              </p>
            </div>
          </div>
          <div className="tabs">
            <button
              className={`tab-btn ${activeTab === "ask" ? "active" : ""}`}
              onClick={() => setActiveTab("ask")}
            >
              {devMode ? "Ask Multi-Agent" : "Ask AI"}
            </button>
            <button
              className={`tab-btn ${activeTab === "connect" ? "active" : ""}`}
              onClick={() => setActiveTab("connect")}
            >
              {devMode ? "Connect Sources" : "Data Sources"}
            </button>
            <button
              className={`tab-btn ${activeTab === "explorer" ? "active" : ""}`}
              onClick={() => setActiveTab("explorer")}
            >
              {devMode ? "Data Explorer" : "Browse Data"}
            </button>
            <button
              className={`tab-btn ${activeTab === "schema" ? "active" : ""}`}
              onClick={() => setActiveTab("schema")}
            >
              {devMode ? "Schema & Logs" : "Data Dictionary & Audit"}
            </button>
          </div>
        </div>

        {statusError && (
          <div className="alert error">
            Backend unreachable: {statusError}. Make sure FastAPI is running on port 8000.
          </div>
        )}

        <div className="section-switcher-bar">
          <div className="chips" style={{ marginTop: 0 }}>
            <span className="card-label" style={{ marginBottom: 0, marginRight: 4 }}>
              Workspace Section:
            </span>
            {sectionBuckets.map((sec) => (
              <span
                key={sec.key}
                className={`section-pill-group ${effectiveSection === sec.key ? "included" : ""}`}
              >
                <button
                  type="button"
                  className="section-pill-btn"
                  onClick={() => handleSelectSection(sec.key)}
                >
                  {sec.label} ({sec.count})
                </button>
                <button
                  type="button"
                  className="section-pill-del"
                  title={`Delete workspace section '${sec.label}'`}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (sec.count === 0) {
                      handleDeleteSection(sec);
                    } else {
                      setConfirmDeleteSection(sec);
                    }
                  }}
                >
                  ✕
                </button>
              </span>
            ))}
            {rawAllSources.length > 0 && sectionBuckets.length > 1 && (
              <button
                type="button"
                className={`btn-chip-toggle ${effectiveSection === "all" ? "included" : ""}`}
                onClick={() => handleSelectSection("all")}
              >
                All Sections ({rawAllSources.length})
              </button>
            )}
            <button
              type="button"
              className="sidebar-mini-btn"
              onClick={() => setShowNewSectionBox((v) => !v)}
            >
              + New Section
            </button>
          </div>
          {confirmDeleteSection && (
            <div className="alert error" style={{ marginTop: 8, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
              <span>
                Delete workspace <strong>{confirmDeleteSection.label}</strong>? This will disconnect{" "}
                <strong>{confirmDeleteSection.count}</strong> source(s) and clear its saved chats.
              </span>
              <div className="chips" style={{ marginTop: 0 }}>
                <button
                  type="button"
                  className="btn-danger-mini"
                  disabled={deletingSection}
                  onClick={() => handleDeleteSection(confirmDeleteSection)}
                >
                  {deletingSection ? "Deleting..." : "Confirm Delete"}
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={deletingSection}
                  onClick={() => setConfirmDeleteSection(null)}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
          {showNewSectionBox && (
            <form className="meta-row" style={{ marginBottom: 0, marginTop: 8 }} onSubmit={handleCreateSection}>
              <input
                className="ask-input"
                style={{ maxWidth: 260 }}
                value={newSectionInput}
                onChange={(e) => setNewSectionInput(e.target.value)}
                placeholder="Section name (e.g. Finance, HR, Support)"
              />
              <button type="submit" className="btn">
                Create &amp; Add DB
              </button>
              <button type="button" className="btn-secondary" onClick={() => setShowNewSectionBox(false)}>
                Cancel
              </button>
            </form>
          )}
        </div>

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
            <div className="topbar" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>
                Add Database / Data Source —{" "}
                <span style={{ color: "#7dd3fc" }}>
                  {effectiveSection === "all" ? "All Sections" : `${formatSectionLabel(effectiveSection)} Section`}
                </span>
              </h3>
              <span className="badge active">{allSources.length} source(s) in section</span>
            </div>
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
                    <option value="structured">
                      {devMode ? "Structured (PostgreSQL, MySQL, SQLite)" : "SQL Database (PostgreSQL, MySQL, SQLite)"}
                    </option>
                    <option value="semi_structured">
                      {devMode ? "Semi-Structured (MongoDB, JSON Folder)" : "Document / JSON Store (MongoDB, Folder)"}
                    </option>
                    <option value="vector">
                      {devMode ? "Unstructured (PostgreSQL pgvector)" : "Knowledge Base (pgvector Notes)"}
                    </option>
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
                        ? "postgres://..., mysql://..., or https://.../database.sqlite"
                        : addType === "semi_structured"
                        ? "https://dummyjson.com/products or mongodb://..."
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
                    {devMode && addType === "structured" && (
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

                  <div style={{ marginTop: 8, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
                    <div className="card-label">Or Upload File (.csv, .db, .sqlite, .json — No DB Link Needed)</div>
                    <label
                      className="btn-secondary"
                      style={{ display: "inline-block", cursor: uploadingFile ? "wait" : "pointer" }}
                    >
                      {uploadingFile ? "Uploading & Indexing..." : "Choose CSV / SQLite / JSON File"}
                      <input
                        type="file"
                        accept=".csv,.db,.sqlite,.sqlite3,.json,.jsonl"
                        onChange={handleUploadFile}
                        disabled={uploadingFile}
                        style={{ display: "none" }}
                      />
                    </label>
                    <span className="card-sub" style={{ marginLeft: 8 }}>
                      Up to 10 MB · Auto-converts CSV to SQL
                    </span>
                  </div>
                </div>

                {devMode && vecSources.length > 0 && (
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
                  sources={structSources}
                  onToggle={handleToggleSource}
                  onRemove={handleRemoveSource}
                />

                <div className="card-label" style={{ marginTop: 8 }}>
                  Semi-Structured ({semiSources.length})
                </div>
                <SourceList
                  sources={semiSources}
                  onToggle={handleToggleSource}
                  onRemove={handleRemoveSource}
                />

                <div className="card-label" style={{ marginTop: 8 }}>
                  Unstructured ({vecSources.length})
                </div>
                <SourceList
                  sources={vecSources}
                  onToggle={handleToggleSource}
                  onRemove={handleRemoveSource}
                />
              </div>
            </div>

            <div className="card" style={{ marginTop: 14 }}>
              <div className="topbar" style={{ marginBottom: 6 }}>
                <h4 style={{ margin: 0 }}>Private Local DB Bridge (Keep DB Offline &amp; Live)</h4>
                <span className={`badge ${bridgeAgents.length > 0 ? "ok" : "planned"}`}>
                  {bridgeAgents.length > 0 ? `${bridgeAgents.length} Agent Online` : "No Local Agent Connected"}
                </span>
              </div>
              <p className="card-sub" style={{ marginBottom: 10 }}>
                Don&apos;t want to enter database passwords online? Run our lightweight connector on your own PC or office server. Your DB URI &amp; credentials stay 100% on your machine while live queries run over a secure tunnel.
              </p>
              <div className="meta-row" style={{ marginBottom: bridgeInfo ? 10 : 0 }}>
                <button
                  type="button"
                  className="btn"
                  onClick={handleGenerateBridgeToken}
                  disabled={bridgeLoading}
                >
                  {bridgeLoading ? "Generating..." : "Generate Pairing Command"}
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={async () => {
                    await refreshBridgeStatus();
                    await refreshAll();
                  }}
                >
                  Refresh Live Agents
                </button>
                {bridgeInfo?.script_url && (
                  <a
                    href={bridgeInfo.script_url}
                    download="datasentinel_agent.py"
                    className="btn-secondary"
                    style={{ textDecoration: "none" }}
                  >
                    Download datasentinel_agent.py
                  </a>
                )}
              </div>

              {bridgeInfo && (
                <div className="code-block" style={{ maxHeight: "none", marginTop: 6 }}>
                  <div style={{ marginBottom: 6, color: "var(--muted)" }}>
                    1) Install WebSocket client once: <code>pip install websockets</code> (add <code>sqlalchemy</code> if connecting local Postgres/MySQL)
                  </div>
                  <div style={{ marginBottom: 6, color: "var(--muted)" }}>
                    2) Download <code>datasentinel_agent.py</code> and run in your folder (or pass <code>--scan-dir ./data</code>):
                  </div>
                  <div style={{ wordBreak: "break-all", marginBottom: 8 }}>{bridgeInfo.command_hint}</div>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => {
                      navigator.clipboard?.writeText(bridgeInfo.command_hint);
                      setBridgeCopied(true);
                    }}
                  >
                    {bridgeCopied ? "Copied!" : "Copy Command"}
                  </button>
                </div>
              )}

              {bridgeAgents.length > 0 && (
                <div style={{ marginTop: 10 }}>
                  {bridgeAgents.map((ag) => (
                    <div key={ag.agent_id} className="source-item">
                      <div className="source-item-meta">
                        <div className="source-item-title">
                          {ag.agent_name} <span className="badge ok">LIVE TUNNEL</span>
                        </div>
                        <div className="source-item-uri">
                          {ag.source_count} private source(s): {(ag.sources || []).map((s) => s.name).join(", ")}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="card" style={{ marginTop: 14 }}>
              <h4 style={{ marginTop: 0, marginBottom: 6 }}>
                Business Glossary & Metric Rules ({sectionGlossaryTerms.length})
              </h4>
              <p className="card-sub" style={{ marginBottom: 10 }}>
                Define company terms (e.g., <code>VIP Customer</code> = <code>totalSpent &gt; 100000</code>). Applied automatically across SQL, NoSQL, and summary agents.
              </p>
              <form className="meta-row" onSubmit={handleAddGlossary} style={{ marginBottom: 10, flexWrap: "wrap" }}>
                <input
                  className="input"
                  style={{ flex: "1 1 160px" }}
                  value={glossaryTermInput}
                  onChange={(e) => setGlossaryTermInput(e.target.value)}
                  placeholder="Term (e.g. VIP Customer)"
                />
                <input
                  className="input"
                  style={{ flex: "0 1 140px" }}
                  value={glossaryDeptInput}
                  onChange={(e) => setGlossaryDeptInput(e.target.value)}
                  placeholder={
                    effectiveSection !== "all" && effectiveSection !== "general"
                      ? `Section (${formatSectionLabel(effectiveSection)})`
                      : "Department (optional)"
                  }
                />
                <input
                  className="input"
                  style={{ flex: "2 1 280px" }}
                  value={glossaryDefInput}
                  onChange={(e) => setGlossaryDefInput(e.target.value)}
                  placeholder="Rule / Definition (e.g. totalSpent > 100000)"
                />
                <button type="submit" className="btn-secondary">
                  + Save Rule
                </button>
              </form>
              {sectionGlossaryTerms.length > 0 && (
                <div className="chips">
                  {sectionGlossaryTerms.map((g) => (
                    <span key={g.term_id} className="badge active" style={{ gap: 8 }}>
                      <span>
                        <strong>{g.term}</strong>
                        {g.department ? ` (${g.department})` : ""}: {g.definition}
                      </span>
                      <button
                        type="button"
                        className="btn-secondary"
                        style={{ padding: "1px 6px", fontSize: "0.72rem" }}
                        onClick={() => handleDeleteGlossary(g.term_id)}
                      >
                        ✕
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </div>

            {devMode && (
            <form className="card" onSubmit={handleApplyLlm} style={{ marginTop: 14 }}>
              <div className="topbar" style={{ marginBottom: 8 }}>
                <div>
                  <h4 style={{ margin: 0 }}>
                    Runtime LLM Switcher & Auto-Failover ({llmStatus?.provider || llmProvider})
                  </h4>
                  <p className="card-sub" style={{ margin: 0 }}>
                    Switch live between Gemini, Groq, Ollama, and OpenAI without restarting. With Auto-Failover ON, rate-limit/outage errors fall back automatically across ready providers.
                  </p>
                </div>
                {llmStatus?.configured ? (
                  <span className="badge ok">Active: {llmStatus.provider} / {llmStatus.model}</span>
                ) : (
                  <span className="badge planned">Deterministic Fallback</span>
                )}
              </div>

              <div className="chips" style={{ marginBottom: 10 }}>
                {(llmStatus?.available_providers || []).map((p) => (
                  <button
                    key={p.provider}
                    type="button"
                    className={llmProvider === p.provider ? "btn" : "btn-secondary"}
                    style={{ padding: "5px 10px", fontSize: "0.78rem" }}
                    onClick={() => handleSelectLlmProvider(p.provider)}
                  >
                    {p.provider.toUpperCase()} {p.configured ? "✓ Ready" : "(no key)"}
                  </button>
                ))}
              </div>

              {llmFeedback && (
                <div className={`alert ${llmFeedback.ok ? "ok" : "error"}`} style={{ marginBottom: 10 }}>
                  {llmFeedback.text}
                </div>
              )}

              <div className="meta-row" style={{ flexWrap: "wrap", gap: 8 }}>
                <select
                  className="select"
                  value={llmProvider}
                  onChange={(e) => handleSelectLlmProvider(e.target.value)}
                >
                  <option value="gemini">Gemini</option>
                  <option value="groq">Groq</option>
                  <option value="ollama">Ollama (Local)</option>
                  <option value="openai">OpenAI</option>
                  <option value="openai_compatible">OpenAI-Compatible</option>
                </select>
                <input
                  className="input"
                  style={{ flex: "1 1 180px" }}
                  value={llmModel}
                  onChange={(e) => setLlmModel(e.target.value)}
                  placeholder="Model (blank = provider default)"
                />
                {llmProvider !== "ollama" ? (
                  <input
                    className="input"
                    type="password"
                    style={{ flex: "1 1 200px" }}
                    value={llmApiKey}
                    onChange={(e) => setLlmApiKey(e.target.value)}
                    placeholder="API Key (blank = use saved .env key)"
                  />
                ) : (
                  <input
                    className="input"
                    style={{ flex: "1 1 200px" }}
                    value={llmBaseUrl}
                    onChange={(e) => setLlmBaseUrl(e.target.value)}
                    placeholder="Ollama URL (http://localhost:11434/v1)"
                  />
                )}
                <label className="checkbox-row" style={{ margin: "0 4px" }}>
                  <input
                    type="checkbox"
                    checked={llmAutoFailover}
                    onChange={(e) => setLlmAutoFailover(e.target.checked)}
                  />
                  <span>Auto-Failover</span>
                </label>
                <button type="button" className="btn-secondary" onClick={handleTestLlm} disabled={llmBusy}>
                  Test LLM
                </button>
                <button type="submit" className="btn" disabled={llmBusy}>
                  Apply LLM
                </button>
              </div>
            </form>
            )}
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
                  <option value="auto">{devMode ? "Auto (Supervisor Router)" : "All Data Sources (Auto)"}</option>
                  <option value="structured">{devMode ? "Structured (SQL)" : "SQL Databases"}</option>
                  <option value="semi_structured">{devMode ? "Semi-Structured (JSON/Doc)" : "Documents & JSON"}</option>
                  <option value="unstructured">{devMode ? "Unstructured (Vector Search)" : "Knowledge & Notes"}</option>
                  {devMode && <option value="admin">Admin (System Status)</option>}
                </select>
                <input
                  className="ask-input"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  placeholder={
                    devMode
                      ? "Ask across your connected databases (use 'across' or 'overall' to query all included DBs)..."
                      : "Ask a business question across your data (e.g., Compare top 5 projects across all sources)..."
                  }
                />
                <button className="btn" type="submit" disabled={askLoading}>
                  {askLoading ? (devMode ? "Running Agents..." : "Analyzing...") : (devMode ? "Run Query" : "Ask")}
                </button>
                {devMode && (
                  <span className="badge planned" title="Conversation turns stored in current session">
                    Memory: {memoryTurns}
                  </span>
                )}
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={handleNewChat}
                  title="Clear follow-up session memory"
                >
                  New Chat
                </button>
              </form>

              <div className="chips">
                {SAMPLE_QUESTIONS.filter((s) => devMode || !s.devOnly).map((sample) => (
                  <button
                    key={sample.label}
                    type="button"
                    className="btn-secondary"
                    onClick={() => handleAsk(null, sample.label, sample.target)}
                  >
                    {devMode ? `[${sample.target}] ` : ""}{sample.label}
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
                      {src.included ? "✓" : "✕"} {src.display_name || src.name}
                      {devMode ? ` [${src.source_type}]` : ""}
                    </button>
                  ))}
                </div>
              )}
            </section>

            {askError && <div className="alert error">{askError}</div>}

            {chatHistory.length > 0 && (
              <section className="panel chat-thread-panel">
                <div className="topbar" style={{ marginBottom: showChatThread ? 10 : 0 }}>
                  <div className="chips" style={{ marginTop: 0 }}>
                    <strong style={{ fontSize: "0.92rem" }}>
                      Conversation Thread ({chatHistory.length})
                    </strong>
                    <span className="card-sub" style={{ marginTop: 0 }}>
                      Click any previous turn to view its full charts, tables, and trust proof
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setShowChatThread((v) => !v)}
                  >
                    {showChatThread ? "Collapse Thread" : "Show Thread"}
                  </button>
                </div>

                {showChatThread && (
                  <div className="chat-thread-list">
                    {chatHistory.map((turn, idx) => {
                      const isActive = turn.id === activeTurnId;
                      const { executive } = splitExecutiveAnswer(turn.result?.answer || "");
                      const preview =
                        executive ||
                        (turn.result?.answer || "").slice(0, 220) ||
                        "No answer recorded.";
                      return (
                        <button
                          key={turn.id}
                          type="button"
                          onClick={() => handleSelectTurn(turn)}
                          className={`chat-turn-card ${isActive ? "active" : ""}`}
                        >
                          <div className="chat-turn-head">
                            <div className="chips" style={{ marginTop: 0 }}>
                              <span className="badge active">Turn #{idx + 1}</span>
                              <span
                                className={`badge ${
                                  turn.result?.status === "blocked" ? "blocked" : "ok"
                                }`}
                              >
                                {turn.result?.status || "executed"}
                              </span>
                              {turn.result?.followup_used && (
                                <span className="badge active">FOLLOW-UP</span>
                              )}
                              {turn.result?.trust_report?.total_claims > 0 && (
                                <span
                                  className={`badge ${
                                    turn.result.trust_report.status === "flagged" ? "warn" : "ok"
                                  }`}
                                >
                                  Trust {turn.result.trust_report.trust_score_pct}%
                                </span>
                              )}
                            </div>
                            <span className="card-sub" style={{ marginTop: 0 }}>
                              {turn.timestamp} · {turn.result?.execution_ms ?? 0} ms
                            </span>
                          </div>
                          <div className="chat-turn-q">
                            <strong>You:</strong> {turn.question}
                          </div>
                          <div className="chat-turn-a">
                            <strong>Answer:</strong> {preview}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                )}
              </section>
            )}

            {askResult && (
              <section className="panel">
                <div className="meta-row" style={{ justifyContent: "space-between" }}>
                  <div className="chips" style={{ marginTop: 0 }}>
                    <span className={`badge ${askResult.status === "blocked" ? "blocked" : "ok"}`}>
                      {devMode ? askResult.status : (askResult.status === "blocked" ? "Blocked" : "Ready")}
                    </span>
                    {devMode && (
                      <>
                        <span className="badge active">{askResult.target || "multi-agent"}</span>
                        {askResult.llm_provider ? (
                          <span className="badge active">
                            LLM: {askResult.llm_provider}/{askResult.llm_model}
                          </span>
                        ) : (
                          <span className="badge planned">Mode: {askResult.generator_mode || "deterministic"}</span>
                        )}
                      </>
                    )}
                    {askResult.trust_report?.total_claims > 0 && (
                      <span
                        className={`badge ${
                          askResult.trust_report.status === "flagged" ? "warn" : "ok"
                        }`}
                      >
                        {devMode ? `Trust: ${askResult.trust_report.trust_score_pct}%` : `Verified: ${askResult.trust_report.trust_score_pct}%`}
                      </span>
                    )}
                    {askResult.followup_used && (
                      <span className="badge active">{devMode ? "FOLLOW-UP MEMORY" : "Follow-Up"}</span>
                    )}
                    {askResult.cache_hit && (
                      <span className="badge ok">{devMode ? "SEMANTIC CACHE HIT" : "Instant Cache"}</span>
                    )}
                    {(askResult.glossary_terms || []).length > 0 && (
                      <span className="badge active">
                        {devMode ? `GLOSSARY (${askResult.glossary_terms.length})` : `Business Rules (${askResult.glossary_terms.length})`}
                      </span>
                    )}
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={handleShareReport}
                      style={{ marginLeft: "auto" }}
                    >
                      Share Report
                    </button>
                    <span className="card-sub" style={{ marginTop: 0 }}>
                      {askResult.execution_ms ?? 0} ms
                    </span>
                    {(askResult.included_sources || []).map((src) => (
                      <span key={src.id} className="badge ok">
                        ✓ {src.display_name || src.name}
                      </span>
                    ))}
                    {(askResult.excluded_sources || [])
                      .filter((src) => devMode || src.exclude_reason !== "NOT_TARGETED")
                      .map((src) => (
                        <span key={src.id} className="badge planned">
                          Skipped: {src.display_name || src.name}{devMode ? ` (${src.exclude_reason})` : ""}
                        </span>
                      ))}
                  </div>
                </div>
                {shareUrl && (
                  <div className="alert ok meta-row" style={{ marginBottom: 10, justifyContent: "space-between" }}>
                    <span>
                      Read-only link (expires in 7 days, copied):{" "}
                      <a href={shareUrl} target="_blank" rel="noreferrer" style={{ color: "#93c5fd" }}>
                        {shareUrl}
                      </a>
                    </span>
                    {shareReportId && (
                      <button type="button" className="btn-danger-mini" onClick={handleRevokeShareReport}>
                        Revoke Link
                      </button>
                    )}
                  </div>
                )}
                {shareError && <div className="alert error">{shareError}</div>}

                <div className="subtabs">
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "overview" ? "active" : ""}`}
                    onClick={() => setAskView("overview")}
                  >
                    {devMode ? "Overview & KPIs" : "Summary & KPIs"}
                  </button>
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "analysis" ? "active" : ""}`}
                    onClick={() => setAskView("analysis")}
                  >
                    {devMode ? "Deep Analysis & Patterns" : "Insights & Decisions"} ({askResult.analytics_summary?.patterns?.length || 0})
                  </button>
                  <button
                    type="button"
                    className={`subtab-btn ${askView === "tables" ? "active" : ""}`}
                    onClick={() => setAskView("tables")}
                  >
                    {devMode ? "Data Tables & Queries" : "Data Tables"} ({askResult.source_results?.length || 0})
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
                    {devMode ? `Cited Sources & Audit Logs (${sectionLogs.length})` : `Cited Sources (${askResult.sources?.length || 0})`}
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
                        <div
                          className={`direct-answer-card ${
                            askResult.trust_report?.flagged_count > 0 ? "flagged" : ""
                          }`}
                        >
                          <div className="topbar" style={{ marginBottom: 6 }}>
                            <div className="direct-answer-label" style={{ marginBottom: 0 }}>
                              Plain-English Answer
                            </div>
                            {askResult.trust_report?.total_claims > 0 && (
                              <span
                                className={`badge ${
                                  askResult.trust_report.flagged_count > 0 ? "warn" : "ok"
                                }`}
                              >
                                {askResult.trust_report.flagged_count > 0
                                  ? `⚠ ${askResult.trust_report.flagged_count} Unsupported Claim(s)`
                                  : `✓ Verified ${askResult.trust_report.trust_score_pct}%`}
                              </span>
                            )}
                          </div>
                          <div className="direct-answer-body">
                            <FormattedAnswer text={executive} />
                          </div>
                        </div>
                      )}

                      {askResult.trust_report?.claims?.length > 0 && (
                        <TrustProofPanel trustReport={askResult.trust_report} />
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

                      {(askResult.analytics_summary?.decisions || []).length > 0 && (
                        <div className="decision-card prio-high">
                          <div className="topbar" style={{ marginBottom: 4 }}>
                            <div className="chips" style={{ marginTop: 0 }}>
                              <span className="badge ok">Top Decision</span>
                              <span className="badge active">
                                {askResult.analytics_summary.decisions[0].category}
                              </span>
                            </div>
                            <button
                              type="button"
                              className="btn-secondary"
                              onClick={() => setAskView("analysis")}
                            >
                              View All Decisions &amp; Patterns →
                            </button>
                          </div>
                          <div className="decision-text">
                            {askResult.analytics_summary.decisions[0].decision}
                          </div>
                        </div>
                      )}

                      {devMode && (
                      <details className="tech-details">
                        <summary>What each tab &amp; metric shows (Platform Feature Guide)</summary>
                        <div className="feature-guide-grid">
                          <div className="feature-guide-item">
                            <strong>Overview &amp; KPIs</strong>
                            <span>
                              Plain-English executive answer + <b>KPIs</b> (Key Performance Indicators: Sum, Average, Median, Min/Max range, Volatility, and Top Leader per database) + <b>Trust Proof</b>.
                            </span>
                          </div>
                          <div className="feature-guide-item">
                            <strong>Deep Analysis &amp; Patterns</strong>
                            <span>
                              Statistical engine computing <b>Recommended Decisions</b>, Pareto concentration (HHI), Outliers (Z-score/IQR), Lead Gaps, Correlations (Pearson r), and Data Completeness.
                            </span>
                          </div>
                          <div className="feature-guide-item">
                            <strong>Data Tables &amp; Queries</strong>
                            <span>
                              Exact read-only <b>SQL / MongoDB pipeline</b> generated per source and the raw rows returned, with source filters, search, and CSV export.
                            </span>
                          </div>
                          <div className="feature-guide-item">
                            <strong>Charts</strong>
                            <span>
                              Interactive charts per database — switch between <b>Bar, Horizontal Bar, Line, Area, and Donut</b>, change metric columns, sort, and adjust Top-N.
                            </span>
                          </div>
                          <div className="feature-guide-item">
                            <strong>Trust Verifier &amp; Audit Logs</strong>
                            <span>
                              Cross-checks numbers in the summary against queried rows (`Trust %`), cites source tables/chunks, and logs every allowed or blocked query in local SQLite.
                            </span>
                          </div>
                        </div>
                      </details>
                      )}

                      {devMode && (details || (askResult.agent_trace && askResult.agent_trace.length > 0)) && (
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

                {askView === "tables" && (() => {
                  const sourceList = askResult.source_results || [];
                  const filteredSources = sourceList.filter(
                    (sr) => tablesSourceFilter === "all" || (sr.source_id || sr.source_name) === tablesSourceFilter
                  );
                  const searchTerm = tablesRowSearch.trim().toLowerCase();
                  const filterRowsBySearch = (rows) => {
                    if (!searchTerm || !Array.isArray(rows)) return rows;
                    return rows.filter((r) =>
                      Object.values(r || {}).some((v) => String(v ?? "").toLowerCase().includes(searchTerm))
                    );
                  };
                  return (
                    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                      {devMode && (
                        <div className="tab-guide-bar">
                          <strong>Data Tables &amp; Queries:</strong> Inspect the exact read-only SQL / MongoDB query generated for each database alongside its returned rows. Filter by database, toggle Table vs Query view, or export CSV.
                        </div>
                      )}
                      {sourceList.length > 0 && (
                        <div className="tables-toolbar">
                          <div className="chips" style={{ marginTop: 0 }}>
                            <button
                              type="button"
                              className={`btn-chip-toggle ${tablesSourceFilter === "all" ? "included" : ""}`}
                              onClick={() => setTablesSourceFilter("all")}
                            >
                              All Sources ({sourceList.length})
                            </button>
                            {sourceList.map((sr, sIdx) => {
                              const sid = sr.source_id || sr.source_name || String(sIdx);
                              return (
                                <button
                                  key={sid}
                                  type="button"
                                  className={`btn-chip-toggle ${tablesSourceFilter === sid ? "included" : ""}`}
                                  onClick={() => setTablesSourceFilter(sid)}
                                >
                                  {sr.source_name || sr.display_name} ({sr.rows?.length || 0})
                                </button>
                              );
                            })}
                          </div>
                          <div className="chips" style={{ marginTop: 0 }}>
                            {devMode && [
                              ["both", "Table + Query"],
                              ["tables", "Tables Only"],
                              ["queries", "Queries Only"],
                            ].map(([m, lbl]) => (
                              <button
                                key={m}
                                type="button"
                                className={`subtab-btn ${tablesViewMode === m ? "active" : ""}`}
                                onClick={() => setTablesViewMode(m)}
                              >
                                {lbl}
                              </button>
                            ))}
                            <input
                              className="ask-input tables-search-input"
                              value={tablesRowSearch}
                              onChange={(e) => setTablesRowSearch(e.target.value)}
                              placeholder="Search rows..."
                            />
                          </div>
                        </div>
                      )}
                      {filteredSources.length > 0 ? (
                        filteredSources.map((sr, sIdx) => {
                          const visibleRows = filterRowsBySearch(sr.rows || []);
                          return (
                            <div key={sr.source_id || sIdx} className="card">
                              <div className="topbar" style={{ marginBottom: 6 }}>
                                <strong style={{ fontSize: "0.9rem" }}>
                                  {sr.display_name || sr.source_name}{devMode ? ` [${sr.source_type}]` : ""}
                                </strong>
                                <span className="card-sub" style={{ marginTop: 0 }}>
                                  {visibleRows.length}/{sr.rows?.length || 0} record(s) · {sr.execution_ms ?? 0} ms
                                </span>
                              </div>
                              {tablesViewMode !== "tables" && sr.sql && (
                                <pre className="code-block">{sr.sql}</pre>
                              )}
                              {tablesViewMode !== "tables" &&
                                sr.query_spec &&
                                Object.keys(sr.query_spec).length > 0 && (
                                  <pre className="code-block">{JSON.stringify(sr.query_spec, null, 2)}</pre>
                                )}
                              {tablesViewMode !== "queries" && (
                                <DataTable
                                  rows={visibleRows}
                                  exportName={`${sr.source_name || "query"}_results`}
                                />
                              )}
                            </div>
                          );
                        })
                      ) : (
                        <>
                          {tablesViewMode !== "tables" && askResult.sql && (
                            <pre className="code-block">{askResult.sql}</pre>
                          )}
                          {tablesViewMode !== "queries" && (
                            <DataTable
                              rows={filterRowsBySearch(askResult.rows)}
                              exportName="query_results"
                            />
                          )}
                        </>
                      )}
                    </div>
                  );
                })()}

                {askView === "charts" && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                    {devMode && (
                      <div className="tab-guide-bar">
                        <strong>Interactive Charts:</strong> Switch each database card between <b>Bar, Horizontal Bar, Line, Area, and Donut</b>, pick any numeric column (`Metric`), sort High→Low, or focus on Top 5/Top 10.
                      </div>
                    )}
                    <div className="split-grid">
                      {chartsList.length > 0 ? (
                        chartsList.map((ch, idx) => (
                          <VisualChartCard
                            key={ch.source_id || idx}
                            chart={ch}
                            rows={findMatchingSourceRows(ch, askResult.source_results)}
                          />
                        ))
                      ) : (
                        <p className="card-sub">
                          No multi-row numeric series returned to chart for this query.
                        </p>
                      )}
                    </div>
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
                    {devMode && (
                      <div>
                        <div className="topbar" style={{ marginBottom: 6 }}>
                          <div className="card-label" style={{ marginBottom: 0 }}>
                            Local Query Audit Logs ({sectionLogs.length})
                          </div>
                          <button className="btn-secondary" onClick={() => loadLogs(effectiveSection)}>
                            Refresh
                          </button>
                        </div>
                        <DataTable rows={sectionLogs} emptyText="No audit logs for this section yet." />
                      </div>
                    )}
                  </div>
                )}
              </section>
            )}
          </>
        )}

        {activeTab === "explorer" && (
          <section className="panel">
            <div className="tab-guide-bar" style={{ marginBottom: 10 }}>
              <strong>{devMode ? "Data Explorer" : "Browse Data"} ({effectiveSection === "all" ? "All Sections" : `${formatSectionLabel(effectiveSection)} Section`}):</strong>{" "}
              Showing only the data sources connected in this section ({structSources.length} SQL, {semiSources.length} Document, {vecSources.length} Knowledge Base).
            </div>
            <div className="subtabs">
              <button
                type="button"
                className={`subtab-btn ${explorerSubTab === "struct_semi" ? "active" : ""}`}
                onClick={() => setExplorerSubTab("struct_semi")}
              >
                {devMode ? "Structured & Semi-Structured" : "Tables & Documents"} ({structSources.length + semiSources.length})
              </button>
              <button
                type="button"
                className={`subtab-btn ${explorerSubTab === "unstructured" ? "active" : ""}`}
                onClick={() => setExplorerSubTab("unstructured")}
              >
                {devMode ? "Unstructured Vector DB" : "Knowledge Base"} ({vecSources.length})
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
            <div className="tab-guide-bar" style={{ marginBottom: 10 }}>
              <strong>{devMode ? "Schema & Logs" : "Data Dictionary & Audit"} ({effectiveSection === "all" ? "All Sections" : `${formatSectionLabel(effectiveSection)} Section`}):</strong>{" "}
              {devMode
                ? "Inspect auto-discovered table schemas, query audit logs for this section, and self-evaluation benchmarks."
                : "Inspect connected tables & fields and review section activity audit logs."}
            </div>
            <div className="subtabs">
              <button
                type="button"
                className={`subtab-btn ${schemaSubTab === "schemas" ? "active" : ""}`}
                onClick={() => setSchemaSubTab("schemas")}
              >
                {devMode ? "Schemas (Structured & Semi-Structured)" : "Data Dictionary"}
              </button>
              <button
                type="button"
                className={`subtab-btn ${schemaSubTab === "logs" ? "active" : ""}`}
                onClick={() => setSchemaSubTab("logs")}
              >
                {devMode ? "Local Audit Logs" : "Activity Log"} ({sectionLogs.length})
              </button>
              {devMode && (
                <button
                  type="button"
                  className={`subtab-btn ${schemaSubTab === "eval" ? "active" : ""}`}
                  onClick={() => setSchemaSubTab("eval")}
                >
                  Self-Eval & Regression ({evalHistory?.runs?.length || 0})
                </button>
              )}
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
            ) : schemaSubTab === "logs" ? (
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
                  <h4 style={{ margin: 0 }}>
                    Local Query Audit Logs — {effectiveSection === "all" ? "All Sections" : formatSectionLabel(effectiveSection)} ({sectionLogs.length})
                  </h4>
                  <button className="btn-secondary" onClick={() => loadLogs(effectiveSection)}>
                    Refresh
                  </button>
                </div>
                <DataTable rows={sectionLogs} emptyText="No audit logs for this section yet." exportName="audit_logs" />
              </div>
            ) : (
              <SelfEvalDashboardPanel
                evalHistory={evalHistory}
                evalRunning={evalRunning}
                evalError={evalError}
                onRunEval={handleRunSelfEval}
              />
            )}
          </section>
        )}
      </main>
    </div>
  );
}
