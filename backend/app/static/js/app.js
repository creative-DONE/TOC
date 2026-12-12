const { useState, useEffect, useMemo, useRef } = React;

// Distinct, high-contrast signature pastel colors for Orders 1 to 9
const ORDER_COLOR_MAP = {
  "1": { bg: "#EEF2FF", text: "#312E81", border: "#C7D2FE", accent: "#4F46E5", label: "Navy Blue" },
  "2": { bg: "#E0F2FE", text: "#0C4A6E", border: "#BAE6FD", accent: "#0284C7", label: "Royal Blue" },
  "3": { bg: "#FFE4E6", text: "#881337", border: "#FECDD3", accent: "#E11D48", label: "Crimson Red" },
  "4": { bg: "#D1FAE5", text: "#064E3B", border: "#A7F3D0", accent: "#059669", label: "Emerald Green" },
  "5": { bg: "#F1F5F9", text: "#0F172A", border: "#CBD5E1", accent: "#334155", label: "Jet Black" },
  "6": { bg: "#FEF3C7", text: "#78350F", border: "#FDE68A", accent: "#D97706", label: "Pure White" },
  "7": { bg: "#EDE9FE", text: "#4C1D95", border: "#DDD6FE", accent: "#7C3AED", label: "Golden Yellow" },
  "8": { bg: "#CCFBF1", text: "#134E4A", border: "#99F6E4", accent: "#0D9488", label: "Sky Blue" },
  "9": { bg: "#FFEDD5", text: "#7C2D12", border: "#FED7AA", accent: "#EA580C", label: "Pastel Pink" }
};

const PALETTE = [
  { bg: "#EEF2FF", text: "#312E81", border: "#C7D2FE" },
  { bg: "#E0F2FE", text: "#0C4A6E", border: "#BAE6FD" },
  { bg: "#FFE4E6", text: "#881337", border: "#FECDD3" },
  { bg: "#D1FAE5", text: "#064E3B", border: "#A7F3D0" },
  { bg: "#F1F5F9", text: "#0F172A", border: "#CBD5E1" },
  { bg: "#FEF3C7", text: "#78350F", border: "#FDE68A" },
  { bg: "#EDE9FE", text: "#4C1D95", border: "#DDD6FE" },
  { bg: "#CCFBF1", text: "#134E4A", border: "#99F6E4" },
  { bg: "#FFEDD5", text: "#7C2D12", border: "#FED7AA" },
  { bg: "#F3E8FF", text: "#6B21A8", border: "#E9D5FF" },
];

function getOrderColor(orderNo) {
  if (!orderNo) return PALETTE[0];
  const clean = String(orderNo).trim();
  if (ORDER_COLOR_MAP[clean]) return ORDER_COLOR_MAP[clean];
  const match = clean.match(/^(?:ORDER\s*|ORD-?|#)?(\d+)$/i);
  if (match && ORDER_COLOR_MAP[match[1]]) {
    return ORDER_COLOR_MAP[match[1]];
  }
  let hash = 0;
  for (let i = 0; i < clean.length; i++) {
    hash = clean.charCodeAt(i) + ((hash << 5) - hash);
  }
  const index = Math.abs(hash) % PALETTE.length;
  return PALETTE[index];
}

// ---- Date helpers (all local time; never let the browser parse these as UTC) ----
const pad2 = (n) => String(n).padStart(2, "0");
// "YYYY-MM-DDTHH:MM" (or "YYYY-MM-DD") -> Date in local time
function parseLocal(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(String(iso || ""));
  if (!m) return null;
  return new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0));
}
// Date -> "YYYY-MM-DDTHH:MM" (value format of <input type="datetime-local">)
function toLocalInput(d) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
// "dd/mm/yyyy" <-> "yyyy-mm-dd" (value format of <input type="date">)
function dmyToIso(dmy) {
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(String(dmy || "").trim());
  return m ? `${m[3]}-${pad2(m[2])}-${pad2(m[1])}` : (/^\d{4}-\d{2}-\d{2}$/.test(dmy || "") ? dmy : "");
}
function isoToDmy(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ""));
  return m ? `${m[3]}/${m[2]}/${m[1]}` : iso;
}
function addDaysIso(days) {
  const d = new Date(); d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}
const fmtDateTime = (d) => d.toLocaleString("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

// Order number label: red (with a hover explanation) when the order's available stock is
// less than its order quantity
function OrderNo({ orderNo, order, className = "" }) {
  const short = order && order.stock_short;
  return (
    <span
      className={`${className} ${short ? "!text-red-600 font-bold" : ""}`}
      title={short ? `Not enough stock: only ${order.stock_available_kg} kg of the shared stock is left for this order, it needs ${order.order_qty} kg (short ${order.stock_short_kg} kg)` : undefined}
    >
      {orderNo}
    </span>
  );
}

// ---- Factory time (Asia/Kolkata, UTC+05:30, no daylight saving) for production tracking ----
const IST_TZ = "Asia/Kolkata";
const IST_OFFSET_MIN = 330;
// Plan day-0 ("YYYY-MM-DDTHH:MM", factory time) as a UTC timestamp in ms
function planStartUtcMs(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(iso || ""));
  if (!m) return null;
  return Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) - IST_OFFSET_MIN * 60000;
}
const fmtISTTime = (ms) => new Date(ms).toLocaleTimeString("en-GB", { timeZone: IST_TZ, hour12: false });
const fmtISTDateTime = (ms) => new Date(ms).toLocaleString("en-GB", {
  timeZone: IST_TZ, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});
function fmtDuration(min) {
  if (min == null || isNaN(min)) return "-";
  const neg = min < 0; let m = Math.round(Math.abs(min));
  const h = Math.floor(m / 60); m = m % 60;
  return `${neg ? "-" : ""}${h ? `${h} h ` : ""}${h ? String(m).padStart(2, "0") : m} m`;
}
const EXEC_STYLE = {
  RUNNING: { dot: "#16A34A", chip: "bg-emerald-50 text-emerald-700 border-emerald-300", label: "Running" },
  PAUSED: { dot: "#EA580C", chip: "bg-orange-50 text-orange-700 border-orange-300", label: "Paused" },
  COMPLETED: { dot: "#2563EB", chip: "bg-blue-50 text-blue-700 border-blue-300", label: "Completed" },
};

// Start / Stop / Restart / Complete controls for one batch's actual execution.
// Independent of the main production clock.
function ExecutionControls({ batch, execution, onAction, busy, compact = false }) {
  const status = execution?.status || "NOT_STARTED";
  const uid = batch?.uid;
  if (!uid) return null;
  const btn = "px-2 py-0.5 rounded border text-[11px] font-semibold disabled:opacity-40 cursor-pointer";
  const start = status === "NOT_STARTED" || status === "PAUSED";
  return (
    <div className={`flex items-center gap-1.5 ${compact ? "" : "flex-wrap"}`} onClick={e => e.stopPropagation()}>
      {status !== "NOT_STARTED" && (
        <span className={`px-1.5 py-0.5 rounded border text-[10px] font-bold ${EXEC_STYLE[status].chip}`}>
          {EXEC_STYLE[status].label.toUpperCase()}
        </span>
      )}
      {start && (
        <button
          type="button"
          disabled={busy}
          onClick={() => onAction(`batch/${uid}/start`, status === "PAUSED"
            ? `${batch.order} on ${batch.vessel} restarted` : `${batch.order} on ${batch.vessel} started`)}
          className={`${btn} bg-emerald-600 hover:bg-emerald-700 text-white border-emerald-700`}
          title={status === "PAUSED" ? "Restart (the pause is recorded as downtime)" : "Start actual production of this batch"}
        >
          ▶ {status === "PAUSED" ? "Restart" : "Start"}
        </button>
      )}
      {status === "RUNNING" && (
        <button
          type="button"
          disabled={busy}
          onClick={() => onAction(`batch/${uid}/stop`, `${batch.order} on ${batch.vessel} paused`)}
          className={`${btn} bg-orange-500 hover:bg-orange-600 text-white border-orange-600`}
          title="Pause this batch only (other vessels keep running)"
        >
          ■ Stop
        </button>
      )}
      {(status === "RUNNING" || status === "PAUSED") && (
        <button
          type="button"
          disabled={busy}
          onClick={() => onAction(`batch/${uid}/complete`, `${batch.order} on ${batch.vessel} completed`)}
          className={`${btn} bg-white hover:bg-blue-50 text-blue-700 border-blue-300`}
          title="Mark this batch as finished"
        >
          ✓ Complete
        </button>
      )}
    </div>
  );
}

// Execution history and figures for one batch (shown in the batch detail / edit windows)
function ExecutionPanel({ batch, execution, onAction, busy }) {
  const m = execution?.metrics;
  return (
    <div className="mt-3 p-3 rounded border border-slate-200 bg-slate-50/60 text-xs">
      <div className="flex items-center justify-between gap-2 mb-2">
        <h4 className="font-bold text-slate-700">Actual production</h4>
        <ExecutionControls batch={batch} execution={execution} onAction={onAction} busy={busy} />
      </div>
      {!execution ? (
        <p className="text-slate-500">Not started yet. Click Start when this batch actually begins on {batch.vessel}.</p>
      ) : (
        <>
          <div className="grid grid-cols-3 gap-2 text-[11px]">
            <div>Running: <b>{fmtDuration(m.running_min)}</b></div>
            <div>Downtime: <b className="text-orange-700">{fmtDuration(m.downtime_min)}</b></div>
            <div>Interruptions: <b>{m.interruptions}</b></div>
            <div>Planned: <b>{fmtDuration(m.planned_min)}</b></div>
            <div>Actual vs planned: <b className={m.variance_min > 0 ? "text-red-600" : ""}>{m.variance_min > 0 ? "+" : ""}{fmtDuration(m.variance_min)}</b></div>
            <div>Progress: <b>{m.progress_pct != null ? `${m.progress_pct}%` : "-"}</b></div>
          </div>
          <div className="mt-2 text-[11px] text-slate-600">
            {execution.completed_at
              ? <>Completed: <b>{fmtISTDateTime(Date.parse(execution.completed_at))}</b></>
              : m.estimated_completion_utc
                ? <>Expected to finish: <b>{fmtISTDateTime(Date.parse(m.estimated_completion_utc))}</b> (if it keeps running)</>
                : <>Paused for {fmtDuration(m.current_pause_min)}</>}
          </div>
          <ol className="mt-2 space-y-0.5 text-[11px] text-slate-600 max-h-28 overflow-y-auto">
            {execution.segments.map((s, i) => (
              <li key={i}>
                {s.is_restart && <span className="text-orange-700">Downtime {fmtDuration(s.downtime_before_min)} → </span>}
                <b>{s.is_restart ? "Restarted" : "Started"}</b> {fmtISTDateTime(Date.parse(s.started_at))}
                {s.stopped_at && <> · <b>{s.stop_reason === "complete" ? "Completed" : "Stopped"}</b> {fmtISTDateTime(Date.parse(s.stopped_at))}</>}
              </li>
            ))}
          </ol>
          <p className="mt-1 text-[10px] text-slate-400">Times in Asia/Kolkata. The planned slot on the Gantt is not changed.</p>
        </>
      )}
    </div>
  );
}

// One-click "Add to Google Calendar" link for a single batch (opens Google's event form)
function googleCalendarUrl(batch) {
  const s = parseLocal(batch.start_iso), e = parseLocal(batch.end_iso);
  if (!s || !e) return null;
  const g = (d) => `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}T${pad2(d.getHours())}${pad2(d.getMinutes())}00`;
  const params = new URLSearchParams({
    action: "TEMPLATE",
    text: `${batch.order} #${batch.batch_no} on ${batch.vessel} (${batch.batch_kg} kg)`,
    dates: `${g(s)}/${g(e)}`,
    details: `Shade: ${batch.shade}\nVessel: ${batch.vessel}\nBatch: ${batch.batch_kg} kg, fill ${batch.fill_pct}%`,
  });
  return `https://calendar.google.com/calendar/render?${params.toString()}`;
}

// In-page replacements for window.confirm / window.alert. Embedded browsers (like the
// desktop app's preview pane) silently block native dialogs: confirm() returns false at
// once, so Delete/Reset buttons did nothing. App registers the real handlers below.
let confirmBridge = null;
let errorBridge = null;
function askConfirm(message) {
  return confirmBridge ? confirmBridge(message) : Promise.resolve(window.confirm(message));
}
function showError(message) {
  if (errorBridge) errorBridge(message); else console.error(message);
}

function ConfirmDialog({ message, onAnswer }) {
  useEffect(() => {
    const onKey = e => { if (e.key === "Escape") onAnswer(false); if (e.key === "Enter") onAnswer(true); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onAnswer]);
  return (
    <div className="fixed inset-0 z-[60] bg-slate-900/50 flex items-center justify-center p-4">
      <div role="alertdialog" className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-sm w-full p-5 text-xs">
        <h3 className="font-bold text-sm text-slate-800 mb-2">Please confirm</h3>
        <p className="text-slate-600">{message}</p>
        <div className="flex justify-end gap-2 mt-4">
          <button onClick={() => onAnswer(false)} className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600">Cancel</button>
          <button autoFocus onClick={() => onAnswer(true)} className="px-4 py-1.5 bg-red-600 hover:bg-red-700 text-white rounded font-medium">Yes, continue</button>
        </div>
      </div>
    </div>
  );
}

// Dropping a batch on another vessel: choose how many kg to transfer, preview, confirm
function TransferDialog({ batch, vessel, targets, send, onClose, onDone }) {
  const span = targets?.partial?.[vessel.code];
  const whole = !targets || targets.valid.includes(vessel.code);
  const [qty, setQty] = useState(String(whole ? batch.batch_kg : span.suggested));
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const kg = Number(qty);
  const left = Math.round((batch.batch_kg - kg) * 100) / 100;
  const pct = (q, cap) => (q >= 0 && cap ? `${(q / cap * 100).toFixed(1)}%` : "-");
  const run = async (apply) => {
    setBusy(true);
    setError("");
    try {
      const out = await send(apply, kg, !!preview?.warnings.length);
      if (apply) onDone(out); else setPreview(out);
    } catch (err) {
      setPreview(null);
      setError(err.message);
    }
    setBusy(false);
  };
  return (
    <div className="fixed inset-0 z-[60] bg-slate-900/50 flex items-center justify-center p-4">
      <div role="dialog" className="transfer-dialog bg-white rounded-lg shadow-xl border border-slate-200 max-w-md w-full p-5 text-xs text-slate-600">
        <h3 className="font-bold text-sm text-slate-800 mb-3">Transfer {batch.order} #{batch.batch_no} to {vessel.code}</h3>
        <label className="flex items-center gap-2 mb-1">
          Quantity to transfer (kg)
          <input type="number" min="1" max={batch.batch_kg} step="1" autoFocus value={qty}
            onChange={e => { setQty(e.target.value); setPreview(null); setError(""); }}
            className="border border-slate-300 rounded px-2 py-1 w-28" />
        </label>
        {span && (
          <p className="text-slate-500 mb-2">
            Part of the batch: {span.min} to {span.max} kg
            {span.balanced_min != null ? `; even filling at ${span.balanced_min} to ${span.balanced_max} kg` : ""}
            {whole ? `; or all ${batch.batch_kg} kg` : ""}.
          </p>
        )}
        <table className="w-full my-2 text-left">
          <thead><tr><th>Vessel</th><th>Capacity</th><th>Quantity after</th><th>Filling</th></tr></thead>
          <tbody>
            <tr><td>{batch.vessel} (source)</td><td>{batch.max_cap} kg</td><td>{left >= 0 ? left : "-"} kg</td>
              <td>{pct(batch.batch_kg, batch.max_cap)} → {pct(left, batch.max_cap)}</td></tr>
            <tr><td>{vessel.code} (destination)</td><td>{vessel.max_cap} kg</td><td>{kg || 0} kg</td><td>{pct(kg, vessel.max_cap)}</td></tr>
          </tbody>
        </table>
        {preview && (
          <div className="border-t border-slate-200 pt-2">
            <p>{preview.quantity} kg on {preview.vessel}, {preview.start} – {preview.end}; {preview.remaining} kg stays on {batch.vessel}.</p>
            <p>{preview.rearranged.length ? `Rearranged: ${preview.rearranged.join("; ")}.` : "No other batch moves."}</p>
            {preview.warnings.map(w => <p key={w} className="text-amber-700 font-medium">Warning: {w}. Confirm to accept.</p>)}
          </div>
        )}
        {error && <p className="text-red-600 font-medium">{error}</p>}
        <div className="flex justify-end gap-2 mt-4">
          <button onClick={onClose} className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50">Cancel</button>
          <button disabled={busy || !(kg > 0)} onClick={() => run(!!preview)}
            className="px-4 py-1.5 bg-red-600 hover:bg-red-700 text-white rounded font-medium disabled:opacity-50">
            {preview ? "Confirm" : "Preview"}
          </button>
        </div>
      </div>
    </div>
  );
}

// "order 1" matches exactly Order 1 (not Order 10/11...); any other text is a substring match
function orderMatches(orderNo, term) {
  if (!orderNo || !term) return false;
  const o = String(orderNo).toLowerCase().replace(/\s+/g, " ").trim();
  const t = term.toLowerCase().replace(/\s+/g, " ").trim();
  return /^order \d+$/.test(t) ? o === t : o.includes(t);
}

// Read FastAPI's {"detail": ...} error body so the user sees the real reason a request failed
async function apiError(res, fallback) {
  try {
    const body = await res.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map(d => d.msg).join("; ");
  } catch (e) { /* non-JSON body */ }
  return `${fallback} (HTTP ${res.status})`;
}

// Numbered pagination with prev/next and a sliding window, so every page stays reachable
function Pagination({ page, totalPages, onChange }) {
  if (totalPages <= 1) return null;
  const windowSize = 10;
  let start = Math.max(1, page - Math.floor(windowSize / 2));
  const end = Math.min(totalPages, start + windowSize - 1);
  start = Math.max(1, end - windowSize + 1);
  const pages = [];
  for (let p = start; p <= end; p++) pages.push(p);
  return (
    <div className="flex items-center justify-center gap-1 mt-2.5">
      <button onClick={() => onChange(Math.max(1, page - 1))} disabled={page === 1} className="pagination-btn disabled:opacity-40" title="Previous page">&lt;</button>
      {pages.map(p => (
        <button key={p} onClick={() => onChange(p)} className={`pagination-btn ${page === p ? "active" : ""}`}>{p}</button>
      ))}
      <button onClick={() => onChange(Math.min(totalPages, page + 1))} disabled={page === totalPages} className="pagination-btn disabled:opacity-40" title="Next page">&gt;</button>
      <span className="text-[11px] text-slate-400 ml-1">of {totalPages}</span>
    </div>
  );
}

function App() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [activeTab, setActiveTab] = useState("planning");
  const [notification, setNotification] = useState(null);

  // Filters & Search
  const [orderSearch, setOrderSearch] = useState("");
  const [appliedOrderSearch, setAppliedOrderSearch] = useState("");
  const [orderPage, setOrderPage] = useState(1);

  const [summaryPage, setSummaryPage] = useState(1);

  const [batchOrderSearch, setBatchOrderSearch] = useState("");
  const [appliedBatchOrderSearch, setAppliedBatchOrderSearch] = useState("");
  const [batchVesselFilter, setBatchVesselFilter] = useState("All vessels");
  const [batchPage, setBatchPage] = useState(1);

  // Gantt state
  const [ganttSearch, setGanttSearch] = useState("");
  const [highlightedOrder, setHighlightedOrder] = useState(null);
  const [colourBy, setColourBy] = useState("Order");
  const [zoomLevel, setZoomLevel] = useState(4); // px per minute: 10 min = 40px, room for "02:10" labels
  const [hoveredBatch, setHoveredBatch] = useState(null);
  const [tooltipPos, setTooltipPos] = useState({ x: 0, y: 0 });

  // Modals
  const [showAddOrder, setShowAddOrder] = useState(false);
  const [showAddVessel, setShowAddVessel] = useState(false);
  const [showAddDowntime, setShowAddDowntime] = useState(false);
  const [selectedBatch, setSelectedBatch] = useState(null);
  const [editingOrder, setEditingOrder] = useState(null);
  const [editingBatch, setEditingBatch] = useState(null);
  const [editingVessel, setEditingVessel] = useState(null);

  // Inline editing state for vessels
  const [editingMinCaps, setEditingMinCaps] = useState({});
  const [editingMaxCaps, setEditingMaxCaps] = useState({});
  const [savingVesselId, setSavingVesselId] = useState(null);
  const [showAllVessels, setShowAllVessels] = useState(false);

  // Form Controls
  const [vesselsFreeFrom, setVesselsFreeFrom] = useState(() => toLocalInput(new Date()));
  const [safetyBufferHrs, setSafetyBufferHrs] = useState(4);
  const [overdueNewDueDays, setOverdueNewDueDays] = useState(0);
  const [materialStock, setMaterialStock] = useState(""); // shared stock pool (kg)
  const [scheduleShown, setScheduleShown] = useState("Optimised (fewest batches)");

  const [loggedAt] = useState(() => new Date().toLocaleString("en-GB", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }).replace(",", ""));
  // ---- Production tracking (main clock + per-batch execution), stored on the server ----
  const [tracking, setTracking] = useState(null);
  const [trackingBusy, setTrackingBusy] = useState(false);
  const clockOffsetRef = useRef(0); // server time minus browser time (ms): never trust the browser clock alone
  const [nowTick, setNowTick] = useState(() => new Date());
  const applyTracking = (json, t0, t1) => {
    if (json && json.server_now_utc) {
      // Correct for network delay by comparing against the middle of the request
      clockOffsetRef.current = Date.parse(json.server_now_utc) - (t0 + t1) / 2;
    }
    setTracking(json);
    setNowTick(new Date(Date.now() + clockOffsetRef.current));
  };
  const fetchTracking = async () => {
    try {
      const t0 = Date.now();
      const res = await fetch("/api/vessel-planning/tracking");
      if (!res.ok) return;
      const json = await res.json();
      applyTracking(json, t0, Date.now());
    } catch (e) { /* keep last known state; next sync retries */ }
  };
  const trackingAction = async (path, okMsg) => {
    if (trackingBusy) return null; // ignore double clicks while a request is in flight
    setTrackingBusy(true);
    try {
      const t0 = Date.now();
      const res = await fetch(`/api/vessel-planning/tracking/${path}`, { method: "POST" });
      if (!res.ok) throw new Error(await apiError(res, "Tracking update failed"));
      const json = await res.json();
      applyTracking(json, t0, Date.now());
      if (okMsg) showToast(okMsg);
      return json;
    } catch (err) {
      showToast(err.message, "error");
      return null;
    } finally {
      setTrackingBusy(false);
    }
  };
  // ONE live timer for the whole page: ticks every second with server-corrected time and
  // re-syncs with the server every 60 s (so the line doesn't drift and other users' changes show)
  useEffect(() => {
    fetchTracking();
    let n = 0;
    const t = setInterval(() => {
      setNowTick(new Date(Date.now() + clockOffsetRef.current));
      if (++n % 60 === 0) fetchTracking();
    }, 1000);
    return () => clearInterval(t);
  }, []);
  const toastTimerRef = useRef(null);
  const ganttScrollRef = useRef(null);
  const showToast = (msg, type = "success") => {
    setNotification({ msg, type });
    // Clear the previous timer so an older toast's timeout doesn't hide a newer toast early
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => setNotification(null), type === "error" ? 7000 : 4000);
  };

  const [confirmState, setConfirmState] = useState(null);
  confirmBridge = (message) => new Promise(resolve => setConfirmState({ message, resolve }));
  errorBridge = (message) => showToast(message, "error");
  const answerConfirm = (yes) => {
    setConfirmState(prev => { if (prev) prev.resolve(yes); return null; });
  };

  const stockFocusedRef = useRef(false);
  // Auto-save the stock box a moment after typing stops (Enter / clicking away saves at once)
  useEffect(() => {
    if (!data) return;
    const val = parseFloat(materialStock);
    if (isNaN(val) || val < 0 || val === Number(data?.config?.material_stock_kg ?? 0)) return;
    const t = setTimeout(() => { handleSaveStock(); }, 800);
    return () => clearTimeout(t);
  }, [materialStock]);

  // Save the shared stock pool; every order's stock updates
  const handleSaveStock = async () => {
    const val = parseFloat(materialStock);
    const current = Number(data?.config?.material_stock_kg ?? 0);
    if (isNaN(val) || val < 0) {
      showToast("Available stock must be 0 kg or more", "error");
      setMaterialStock(String(current));
      return;
    }
    if (val === current) return;
    try {
      const res = await fetch("/api/vessel-planning/stock", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ material_stock_kg: val })
      });
      if (!res.ok) throw new Error(await apiError(res, "Failed to update stock"));
      const body = await res.json();
      showToast(body.message || "Available stock updated");
      await fetchData();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  const fetchData = async () => {
    try {
      setLoading(true);
      const res = await fetch("/api/vessel-planning/state");
      const json = await res.json();
      setData(json);
      if (json.config) {
        setVesselsFreeFrom(json.config.vessels_free_from || toLocalInput(new Date()));
        // ?? (not ||) so a deliberate 0 is not replaced by the default
        setSafetyBufferHrs(json.config.safety_buffer_hrs ?? 4);
        setOverdueNewDueDays(json.config.overdue_new_due_days ?? 0);
        setScheduleShown(json.config.schedule_shown || "Optimised (fewest batches)");
        // Don't overwrite the stock box while the user is typing in it
        if (!stockFocusedRef.current) setMaterialStock(String(json.config.material_stock_kg ?? 0));
      }
    } catch (err) {
      console.error("Failed to load vessel planning data:", err);
      showToast("Error loading planning data: " + err.message, "error");
    } finally {
      setLoading(false);
      setTimeout(() => { if (window.lucide) window.lucide.createIcons(); }, 100);
    }
  };

  useEffect(() => {
    fetchData();
  }, []);

  const handleMinCapChange = (vesselId, val) => {
    setEditingMinCaps(prev => ({ ...prev, [vesselId]: val }));
  };

  const handleMaxCapChange = (vesselId, val) => {
    setEditingMaxCaps(prev => ({ ...prev, [vesselId]: val }));
  };

  const handleSaveMinCap = async (vessel) => {
    const rawVal = editingMinCaps[vessel.id];
    if (rawVal === undefined) return;
    const val = parseFloat(rawVal);
    if (isNaN(val) || val < 0 || val > Number(vessel.max_cap)) {
      showToast(`Min capacity must be between 0 and the max capacity (${vessel.max_cap} kg)`, "error");
      setEditingMinCaps(prev => {
        const next = { ...prev };
        delete next[vessel.id];
        return next;
      });
      return;
    }
    if (val === Number(vessel.min_cap)) {
      setEditingMinCaps(prev => {
        const next = { ...prev };
        delete next[vessel.id];
        return next;
      });
      return;
    }

    setSavingVesselId(vessel.id);
    try {
      const res = await fetch(`/api/vessel-planning/vessel/${vessel.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ min_cap: val })
      });
      if (!res.ok) throw new Error(await apiError(res, "Failed to update min capacity"));
      
      setData(prev => {
        if (!prev) return prev;
        const updatedVessels = (prev.vessels || []).map(v => v.id === vessel.id ? { ...v, min_cap: val } : v);
        const updatedBatches = (prev.batches || []).map(b => b.vessel === vessel.code ? { ...b, min_cap: val } : b);
        return { ...prev, vessels: updatedVessels, batches: updatedBatches };
      });

      setEditingMinCaps(prev => {
        const next = { ...prev };
        delete next[vessel.id];
        return next;
      });
      showToast(`✓ Vessel ${vessel.code} min capacity updated to ${val} kg!`);
      fetchData(); // capacity change re-plans the batches on the server
    } catch (err) {
      showToast("Error updating min capacity: " + err.message, "error");
    } finally {
      setSavingVesselId(null);
    }
  };

  const handleSaveMaxCap = async (vessel) => {
    const rawVal = editingMaxCaps[vessel.id];
    if (rawVal === undefined) return;
    const val = parseFloat(rawVal);
    if (isNaN(val) || val <= 0 || val < Number(vessel.min_cap)) {
      showToast(`Max capacity must be > 0 and at least the min capacity (${vessel.min_cap} kg)`, "error");
      setEditingMaxCaps(prev => {
        const next = { ...prev };
        delete next[vessel.id];
        return next;
      });
      return;
    }
    if (val === Number(vessel.max_cap)) {
      setEditingMaxCaps(prev => {
        const next = { ...prev };
        delete next[vessel.id];
        return next;
      });
      return;
    }

    setSavingVesselId(vessel.id);
    try {
      const res = await fetch(`/api/vessel-planning/vessel/${vessel.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ max_cap: val })
      });
      if (!res.ok) throw new Error(await apiError(res, "Failed to update max capacity"));
      
      setData(prev => {
        if (!prev) return prev;
        const updatedVessels = (prev.vessels || []).map(v => v.id === vessel.id ? { ...v, max_cap: val } : v);
        const updatedBatches = (prev.batches || []).map(b => {
          if (b.vessel === vessel.code) {
            const fillPct = Math.min(100, Math.round(((b.batch_kg || 0) / val) * 100));
            return { ...b, max_cap: val, fill_pct: fillPct };
          }
          return b;
        });
        return { ...prev, vessels: updatedVessels, batches: updatedBatches };
      });

      setEditingMaxCaps(prev => {
        const next = { ...prev };
        delete next[vessel.id];
        return next;
      });
      showToast(`✓ Vessel ${vessel.code} max capacity updated to ${val} kg!`);
      fetchData(); // capacity change re-plans the batches on the server
    } catch (err) {
      showToast("Error updating max capacity: " + err.message, "error");
    } finally {
      setSavingVesselId(null);
    }
  };

  const handleBuildSchedule = async () => {
    try {
      const res = await fetch("/api/vessel-planning/build", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          vessels_free_from: vesselsFreeFrom,
          safety_buffer_hrs: Number(safetyBufferHrs),
          overdue_new_due_days: Number(overdueNewDueDays),
          schedule_shown: scheduleShown
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Build failed"));
      const resJson = await res.json();
      showToast(resJson.message || "Schedule built successfully!");
      await fetchData();
    } catch (err) {
      showToast("Build schedule failed: " + err.message, "error");
    }
  };

  const handleSavePlan = async () => {
    try {
      const res = await fetch("/api/vessel-planning/save", { method: "POST" });
      if (!res.ok) throw new Error(await apiError(res, "Save failed"));
      const resJson = await res.json();
      showToast(resJson.message || "Plan fixed and saved!");
      await fetchData();
    } catch (err) {
      showToast("Failed to save plan: " + err.message, "error");
    }
  };

  const handleReset = async () => {
    // Reset throws away every order/vessel/downtime edit and the fixed plan, so ask first
    if (!(await askConfirm("Reset discards all edits, downtimes and the fixed plan, and restores the default data. Continue?"))) return;
    try {
      const res = await fetch("/api/vessel-planning/reset", { method: "POST" });
      if (!res.ok) throw new Error(await apiError(res, "Reset failed"));
      const resJson = await res.json();
      showToast(resJson.message || "Reset to defaults");
      await fetchData();
    } catch (err) {
      showToast("Reset failed: " + err.message, "error");
    }
  };

  // Orders with their share of the stock pool recalculated from the value in the stock box,
  // so every order's available stock updates while you type (same rule as the server:
  // Order 1 takes what it needs first, each next order gets what is left).
  const liveOrders = useMemo(() => {
    const orders = data?.orders || [];
    const typed = parseFloat(materialStock);
    if (isNaN(typed) || typed < 0) return orders;
    let pool = Math.round(typed * 100) / 100;
    return orders.map(o => {
      const need = Math.max(0, Number(o.order_qty) || 0);
      const used = Math.min(need, pool);
      const available = pool;
      pool = Math.round((pool - used) * 100) / 100;
      const short = Math.round((need - used) * 100) / 100;
      return { ...o, stock_available_kg: available, stock_used_kg: Math.round(used * 100) / 100,
               stock_left_kg: pool, stock_short_kg: short, stock_short: short > 0 };
    });
  }, [data, materialStock]);

  // Filtered orders for Orders table
  const filteredOrders = useMemo(() => {
    if (!data || !data.orders) return [];
    if (!appliedOrderSearch.trim()) return liveOrders;
    const term = appliedOrderSearch.toLowerCase();
    return liveOrders.filter(o =>
      orderMatches(o.order_no, term) ||
      (o.shade && o.shade.toLowerCase().includes(term))
    );
  }, [data, liveOrders, appliedOrderSearch]);

  // Paginated orders (10 per page)
  const ordersPerPage = 10;
  const totalOrderPages = Math.max(1, Math.ceil(filteredOrders.length / ordersPerPage));
  const currentOrdersPageData = useMemo(() => {
    const start = (orderPage - 1) * ordersPerPage;
    return filteredOrders.slice(start, start + ordersPerPage);
  }, [filteredOrders, orderPage]);

  // Paginated order summary (10 per page)
  const totalSummaryPages = Math.max(1, Math.ceil((data?.orders?.length || 0) / ordersPerPage));
  const currentSummaryPageData = useMemo(() => {
    if (!data || !data.orders) return [];
    const start = (summaryPage - 1) * ordersPerPage;
    return liveOrders.slice(start, start + ordersPerPage);
  }, [data, liveOrders, summaryPage]);

  // Filtered batches for Batch Schedule table
  const filteredBatches = useMemo(() => {
    if (!data || !data.batches) return [];
    let list = data.batches;
    if (activeTab === "fixed") {
      list = list.filter(b => b.is_fixed);
    }
    if (batchVesselFilter && batchVesselFilter !== "All vessels") {
      list = list.filter(b => b.vessel === batchVesselFilter);
    }
    if (appliedBatchOrderSearch.trim()) {
      const term = appliedBatchOrderSearch.toLowerCase();
      list = list.filter(b =>
        orderMatches(b.order, term) ||
        (b.shade && b.shade.toLowerCase().includes(term))
      );
    }
    return list;
  }, [data, activeTab, batchVesselFilter, appliedBatchOrderSearch]);

  const batchesPerPage = 10;
  const totalBatchPages = Math.max(1, Math.ceil(filteredBatches.length / batchesPerPage));
  const currentBatchPageData = useMemo(() => {
    const start = (batchPage - 1) * batchesPerPage;
    return filteredBatches.slice(start, start + batchesPerPage);
  }, [filteredBatches, batchPage]);

  // Keep page numbers valid when the underlying list shrinks (delete, filter, tab switch)
  useEffect(() => { if (orderPage > totalOrderPages) setOrderPage(totalOrderPages); }, [orderPage, totalOrderPages]);
  useEffect(() => { if (summaryPage > totalSummaryPages) setSummaryPage(totalSummaryPages); }, [summaryPage, totalSummaryPages]);
  useEffect(() => { if (batchPage > totalBatchPages) setBatchPage(totalBatchPages); }, [batchPage, totalBatchPages]);

  // Gantt spans whole days, long enough for the last batch (batches can run past midnight)
  // Day 0 of the plan comes from the server, so dates on the Gantt are real calendar dates
  const PLAN_START = parseLocal(data?.plan_start) || (() => { const d = new Date(); d.setHours(0, 0, 0, 0); return d; })();
  const minutesFromPlanStart = (d) => Math.round((d.getTime() - PLAN_START.getTime()) / 60000);
  const lastBatchEndMin = Math.max(0, ...((data?.batches || []).map(b => (b.start_minutes || 0) + (b.duration_minutes || 0))));
  // The timeline also reaches the current time and every recorded execution, so the
  // production line and actual-run strips are never cut off (even if the plan is older)
  const _planStartUtc = planStartUtcMs(data?.plan_start);
  const _trackingEndMin = _planStartUtc == null ? 0 : Math.max(
    (nowTick.getTime() - _planStartUtc) / 60000 + 60,
    ...((tracking?.executions || []).flatMap(ex => ex.segments.map(s =>
      ((s.stopped_at ? Date.parse(s.stopped_at) : nowTick.getTime()) - _planStartUtc) / 60000)))
  );
  const ganttDays = Math.max(1, Math.ceil(Math.max(lastBatchEndMin, _trackingEndMin) / 1440));
  const totalTimelineMinutes = ganttDays * 1440;
  const dayLabels = Array.from({ length: ganttDays }, (_, d) => {
    const dt = new Date(PLAN_START.getTime() + d * 86400000);
    return dt.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
  });
  // zoomLevel = pixels per minute. Everything (bars, ticks, gridlines) is positioned in exact
  // pixels from it, so a bar's left edge and width match the time scale to the minute.
  const pxPerMin = zoomLevel || 1;
  const timelinePixelWidth = Math.round(totalTimelineMinutes * pxPerMin);
  const ZOOM_MIN = 0.1, ZOOM_MAX = 8;
  // Label spacing adapts to zoom: 10-minute labels (02:00, 02:10, ...) when there is room
  const labelStep = [10, 15, 30, 60, 120, 240, 360].find(s => s * pxPerMin >= 38) || 720;
  const minorStep = 10 * pxPerMin >= 6 ? 10 : labelStep;
  const fmtClock = (min) => {
    const m = ((min % 1440) + 1440) % 1440;
    return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
  };
  const timeTicks = [];
  for (let m = 0; m < totalTimelineMinutes; m += labelStep) {
    timeTicks.push({ key: m, left: m * pxPerMin, label: fmtClock(m), hour: m % 60 === 0 });
  }
  // Gridlines drawn with CSS gradients at exact minute spacing (cheap, no extra DOM)
  const gridStyle = {
    backgroundImage:
      "linear-gradient(to right, #CBD5E1 1px, transparent 1px), linear-gradient(to right, #EEF2F7 1px, transparent 1px)",
    backgroundSize: `${60 * pxPerMin}px 100%, ${minorStep * pxPerMin}px 100%`,
  };
  // Tracking line positions. Plan times are factory time (Asia/Kolkata); tracking
  // timestamps are UTC from the server, converted here so both share one time axis.
  const planStartUtc = planStartUtcMs(data?.plan_start) ?? PLAN_START.getTime();
  const minFromUtc = (ms) => (ms - planStartUtc) / 60000;
  const nowMs = nowTick.getTime();
  const nowMin = minFromUtc(nowMs);                         // real current time (grey line)
  const showNow = nowMin >= 0 && nowMin <= totalTimelineMinutes;
  const clock = tracking?.clock || null;
  const clockRunning = clock?.status === "RUNNING";
  // Main production clock: live while RUNNING, frozen at the stop time when STOPPED
  const trackMs = clockRunning ? nowMs : (clock?.stopped_at ? Date.parse(clock.stopped_at) : null);
  const trackMin = trackMs != null ? minFromUtc(trackMs) : null;
  const showTrack = trackMin != null && trackMin >= 0 && trackMin <= totalTimelineMinutes;
  const execByUid = {};
  (tracking?.executions || []).forEach(ex => { execByUid[ex.batch_uid] = ex; });
  // When the production clock (re)starts or stops, bring its line into view
  useEffect(() => {
    const el = ganttScrollRef.current;
    if (el && trackMin != null) el.scrollLeft = Math.max(0, trackMin * pxPerMin - el.clientWidth / 2);
  }, [clock?.session_id, clock?.status]);
  // Due date (end of the due day) of the clicked/highlighted order
  const highlightedOrderObj = highlightedOrder ? (data?.orders || []).find(o => o.order_no === highlightedOrder) : null;
  const highlightedDue = highlightedOrderObj ? parseLocal(highlightedOrderObj.due_iso) : null;
  const dueMin = highlightedDue ? minutesFromPlanStart(new Date(highlightedDue.getTime() + 86400000)) : null;
  const dueInView = dueMin !== null && dueMin >= 0 && dueMin <= totalTimelineMinutes;
  const setZoom = (z) => setZoomLevel(Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, Math.round(z * 1000) / 1000)));
  const handleZoomFit = () => {
    const el = ganttScrollRef.current;
    const avail = el ? el.clientWidth - 142 : 1200;
    setZoom(avail / totalTimelineMinutes);
  };
  // Scroll the chart so the plan's start (vessels free from) is in view on load and on zoom
  const freeFromMin = (() => { const d = parseLocal(data?.config?.vessels_free_from); return d ? minutesFromPlanStart(d) : 0; })();
  useEffect(() => {
    const el = ganttScrollRef.current;
    if (el) el.scrollLeft = Math.max(0, freeFromMin * pxPerMin - 30);
  }, [data?.plan_start, data?.config?.vessels_free_from, pxPerMin]);
  const handleZoomOneDay = () => {
    const el = ganttScrollRef.current;
    const avail = el ? el.clientWidth - 142 : 1200;
    setZoom(avail / 1440);
  };

  // Drag and drop of unstarted batches. The server decides what is allowed.
  const [dragTargets, setDragTargets] = useState(null); // { valid, partial, refused } while dragging
  const [transfer, setTransfer] = useState(null); // dialog after a drop on another vessel
  const dragRef = useRef(null);
  const canDrag = (b) => !(b.is_fixed || b.execution_started || b.execution_status || execByUid[b.uid]);
  const moveError = async (res) => {
    const msg = await apiError(res, "Cannot move this batch");
    // an older server that is still running does not have these requests yet
    return msg === "Not Found" || res.status === 405 ? "Moving batches needs the server to be restarted first" : msg;
  };
  const startDrag = (e, b) => {
    dragRef.current = { batch: b, grabPx: e.clientX - e.currentTarget.getBoundingClientRect().left };
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(b.id));
    setHoveredBatch(null);
    fetch(`/api/vessel-planning/move-targets/${b.id}`).then(async res => {
      if (!res.ok) throw new Error(await moveError(res));
      const targets = await res.json();
      if (dragRef.current?.batch.id === b.id) { dragRef.current.targets = targets; setDragTargets(targets); }
    }).catch(err => showToast(err.message, "error"));
  };
  const endDrag = () => { dragRef.current = null; setDragTargets(null); };
  const dropBatch = async (e, vesselCode) => {
    e.preventDefault();
    const drag = dragRef.current;
    if (!drag) return;
    const x = e.clientX - e.currentTarget.getBoundingClientRect().left;
    endDrag();
    const b = drag.batch;
    const pointerMin = x / pxPerMin;
    const start = Math.max(0, Math.round((x - drag.grabPx) / pxPerMin / 5) * 5);
    // dropped on another batch: go before its first half, after its second half
    const over = (data?.batches || []).find(o => o.vessel === vesselCode && o.id !== b.id &&
      pointerMin >= o.start_minutes && pointerMin < o.start_minutes + o.duration_minutes);
    if (!over && vesselCode === b.vessel && start === b.start_minutes) return;
    const payload = { batch_id: b.id, uid: b.uid, target_vessel: vesselCode, target_start_min: start };
    if (over) {
      payload.ref_batch_id = over.id;
      payload.side = pointerMin < over.start_minutes + over.duration_minutes / 2 ? "before" : "after";
    }
    const send = async (url, extra) => {
      const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...payload, ...extra }) });
      if (!res.ok) throw new Error(await moveError(res));
      const out = await res.json();
      // a server still running the previous version would ignore the quantity: stop at the preview
      if (url.endsWith("/preview") && !out.warnings) throw new Error("Moving batches needs the server to be restarted first");
      return out;
    };
    try {
      if (vesselCode !== b.vessel) {
        const res = drag.targets ? null : await fetch(`/api/vessel-planning/move-targets/${b.id}`);
        if (res && !res.ok) throw new Error(await moveError(res));
        const targets = drag.targets || await res.json();
        if (targets.valid.includes(vesselCode) || targets.partial?.[vesselCode]) {
          const vessel = data.vessels.find(v => v.code === vesselCode);
          setTransfer({ batch: b, vessel, targets, send: (apply, quantity, accept) =>
            send(`/api/vessel-planning/move-batch${apply ? "" : "/preview"}`, { quantity, accept_fill_difference: accept }) });
          return;
        }
      }
      const p = await send("/api/vessel-planning/move-batch/preview");
      const others = (p.rearranged.length ? ` Rearranged: ${p.rearranged.join("; ")}.` : " No other batch moves.")
        + p.warnings.map(w => ` Warning: ${w}.`).join("");
      const yes = await askConfirm(`Move ${b.order} #${b.batch_no} (${b.batch_kg} kg) from ${b.vessel}, ${b.start} to ${p.vessel}, ${p.start} – ${p.end}?${others}`);
      if (!yes) return;
      await send("/api/vessel-planning/move-batch", { accept_fill_difference: p.warnings.length > 0 });
      showToast(`${b.order} #${b.batch_no} moved to ${p.vessel}, ${p.start}`);
      await fetchData();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  const shadeColors = useMemo(() => {
    const map = {};
    (data?.batches || []).forEach(b => { if (b.shade && !map[b.shade]) map[b.shade] = getOrderColor(b.shade); });
    return map;
  }, [data]);
  // Order lookup by number (for the red "not enough stock" order labels)
  const orderByNo = useMemo(() => {
    const map = {};
    liveOrders.forEach(o => { map[o.order_no] = o; });
    return map;
  }, [liveOrders]);
  const shortStockCount = liveOrders.filter(o => o.stock_short).length;

  // Next free "Order N" number, used to pre-fill the Add order form
  const nextOrderNo = useMemo(() => {
    const nums = (data?.orders || [])
      .map(o => /^order\s+(\d+)$/i.exec(String(o.order_no || "").trim()))
      .filter(Boolean)
      .map(m => parseInt(m[1], 10));
    return `Order ${(nums.length ? Math.max(...nums) : 0) + 1}`;
  }, [data]);

  const batchColor = (b) => {
    if (colourBy === "Shade") return shadeColors[b.shade] || getOrderColor(b.shade);
    if (colourBy === "Vessel") return getOrderColor("V-" + b.vessel);
    return getOrderColor(b.order);
  };

  const proposedNew = data?.proposed_summary?.new_batches ?? 0;
  const proposedOrders = data?.proposed_summary?.total_orders ?? 0;
  const planBannerText = proposedNew > 0
    ? <>Proposed plan: <span className="font-semibold">{proposedNew} new batch(es)</span> for <span className="font-semibold">{proposedOrders} order(s)</span>. Click Save at the top of the page to fix it. Fixed batches are locked: orders that arrive later are planned around them, new batches can be added anytime.</>
    : <>All batches are fixed. Orders that arrive later are planned around them; new batches can be added anytime.</>;
  const ganttHours = Math.round(lastBatchEndMin / 60);

  const handleDeleteDowntime = async (dt) => {
    if (!(await askConfirm(`Remove downtime for ${dt.vessel} (${dt.start_time} → ${dt.end_time})?`))) return;
    try {
      const res = await fetch(`/api/vessel-planning/downtime/${dt.id}`, { method: "DELETE" });
      if (!res.ok) throw new Error(await apiError(res, "Failed to remove downtime"));
      showToast("Downtime removed.");
      await fetchData();
    } catch (err) {
      showToast(err.message, "error");
    }
  };

  if (loading && !data) {
    return (
      <div className="flex flex-col items-center justify-center min-h-screen bg-white text-slate-800">
        <div className="w-9 h-9 border-3 border-blue-600 border-t-transparent rounded-full animate-spin mb-3"></div>
        <h2 className="text-base font-semibold text-slate-800">Loading Prime AI - Vessel Planning...</h2>
      </div>
    );
  }

  // Neutral placeholders if the API call failed — never show made-up numbers
  const kpis = data?.kpis || {
    orders_to_dye: "-",
    batches: "-",
    total_to_dye_kg: "-",
    orders_late: "-",
    already_overdue: "-",
    avg_vessel_fill: "-"
  };

  const fixedCount = data?.config?.fixed_plan_count || 0;

  return (
    <div className="min-h-screen bg-white text-slate-800 font-sans pb-16">
      {confirmState && <ConfirmDialog message={confirmState.message} onAnswer={answerConfirm} />}
      {transfer && (
        <TransferDialog {...transfer} onClose={() => setTransfer(null)} onDone={async (out) => {
          setTransfer(null);
          showToast(`${out.quantity} kg of ${transfer.batch.order} moved to ${out.vessel}, ${out.start}`);
          await fetchData();
        }} />
      )}

      {/* Toast Notification */}
      {notification && (
        <div className={`fixed top-4 right-4 z-[70] px-4 py-2.5 rounded shadow-lg text-xs font-semibold flex items-center gap-2 border ${
          notification.type === "error"
            ? "bg-rose-50 border-rose-300 text-rose-700"
            : "bg-emerald-50 border-emerald-300 text-emerald-800"
        }`}>
          <span>{notification.msg}</span>
        </div>
      )}

      {/* Main Container */}
      <div className="max-w-[1440px] mx-auto px-4 sm:px-6 pt-3">
        {/* Top Header Row matching screenshot */}
        <div className="flex flex-col sm:flex-row sm:items-center justify-between pb-2 border-b border-slate-200">
          <div>
            <div className="text-slate-400 font-semibold text-sm tracking-tight">Prime ERP</div>
            <div className="flex items-center gap-1.5 mt-0.5">
              <span className="text-blue-600 text-xs font-medium cursor-pointer hover:underline">
                Vessel Planning
              </span>
              <span className="text-slate-300 text-xs">|</span>
            </div>
            <h1 className="text-2xl font-bold text-slate-900 tracking-tight mt-1">
              Vessel Planning
            </h1>
          </div>

          <div className="text-right mt-2 sm:mt-0 text-[11px] text-slate-400 space-y-0.5">
            <div>Welcome <span className="font-medium text-slate-600">Administrator</span></div>
            <div>Logged at : {loggedAt}</div>
            <div className="font-semibold text-slate-500">Prime AI</div>
            <div className="pt-1">
              <button
                onClick={handleSavePlan}
                className="px-3 py-1 bg-blue-600 hover:bg-blue-700 text-white rounded text-xs font-medium shadow-xs transition-colors"
                title="Click Save at the top of the page to fix proposed batches"
              >
                Save Plan
              </button>
            </div>
          </div>
        </div>

        {/* Tab Navigation: Planning / Fixed plan */}
        <div className="flex items-center gap-6 mt-3 border-b border-slate-200 text-sm">
          <button
            onClick={() => setActiveTab("planning")}
            className={`pb-2.5 font-medium transition-all relative ${
              activeTab === "planning"
                ? "text-blue-600 font-bold border-b-2 border-blue-600"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            Planning
          </button>
          <button
            onClick={() => setActiveTab("fixed")}
            className={`pb-2.5 font-medium transition-all flex items-center gap-1.5 relative ${
              activeTab === "fixed"
                ? "text-blue-600 font-bold border-b-2 border-blue-600"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <span>Fixed plan</span>
            <span className="text-xs text-slate-500 font-semibold">{fixedCount}</span>
          </button>
        </div>

        {/* Proposed Plan Banner */}
        <div className="plan-banner mt-3 flex items-center justify-between">
          <div>{planBannerText}</div>
        </div>

        {/* Form Controls Row */}
        <div className="mt-4 p-4 border border-slate-200 rounded bg-white">
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <div>
              <label className="block text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1">
                VESSELS FREE FROM
              </label>
              <input
                type="datetime-local"
                step="600"
                value={vesselsFreeFrom}
                onChange={e => setVesselsFreeFrom(e.target.value)}
                title="Pick the date and time the vessels become free, then click Build Schedule"
                className="w-full text-xs font-mono"
              />
            </div>

            <div>
              <label className="block text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1">
                SAFETY BUFFER (HRS)
              </label>
              <input
                type="number"
                value={safetyBufferHrs}
                onChange={e => setSafetyBufferHrs(e.target.value)}
                className="w-full text-xs"
              />
            </div>

            <div>
              <label className="block text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1">
                OVERDUE ORDERS: NEW DUE DATE (DAYS FROM START)
              </label>
              <input
                type="number"
                value={overdueNewDueDays}
                onChange={e => setOverdueNewDueDays(e.target.value)}
                className="w-full text-xs"
              />
            </div>

            <div>
              <label className="block text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1">
                SCHEDULE SHOWN
              </label>
              <select
                value={scheduleShown}
                onChange={e => setScheduleShown(e.target.value)}
                className="w-full text-xs"
              >
                <option value="Optimised (fewest batches)">Optimised (fewest batches)</option>
                <option value="Basic (earliest due date)">Basic (earliest due date)</option>
                <option value="Minimise changeover">Minimise changeover</option>
              </select>
            </div>
          </div>

          {/* Shared stock pool: one amount of material for all orders, used Order 1 first */}
          <div className="mt-4 pt-3 border-t border-slate-100 flex flex-wrap items-end gap-3">
            <div>
              <label className="block text-[11px] font-semibold text-slate-500 uppercase tracking-wider mb-1">
                AVAILABLE STOCK (KG) — SHARED BY ALL ORDERS
              </label>
              <input
                type="number"
                min="0"
                step="1"
                value={materialStock}
                onChange={e => setMaterialStock(e.target.value)}
                onFocus={() => { stockFocusedRef.current = true; }}
                onBlur={() => { stockFocusedRef.current = false; handleSaveStock(); }}
                onKeyDown={e => { if (e.key === "Enter") e.currentTarget.blur(); }}
                className="w-40 text-xs font-semibold"
                title="Orders update as you type; saved automatically"
              />
            </div>
            <p className="text-[11px] text-slate-500 pb-1">
              Used in order sequence: Order 1 takes what it needs first, the next order gets what is left.
              {data?.orders?.length > 0 && (
                <> Left after all orders: <span className="font-semibold">{liveOrders[liveOrders.length - 1].stock_left_kg} kg</span>.</>
              )}
              {shortStockCount > 0 && (
                <span className="text-red-600 font-semibold"> {shortStockCount} order(s) don't have enough.</span>
              )}
            </p>
          </div>

          <div className="flex justify-end items-center gap-2 mt-4 pt-3 border-t border-slate-100">
            <button
              onClick={handleReset}
              className="px-3.5 py-1.5 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs font-medium rounded transition-colors"
            >
              Reset
            </button>
            <button
              onClick={handleBuildSchedule}
              className="px-3.5 py-1.5 bg-white border border-slate-300 hover:bg-slate-50 text-slate-800 text-xs font-semibold rounded shadow-2xs transition-colors"
            >
              Build Schedule
            </button>
          </div>
        </div>

        {/* SECTION 1: Orders Table */}
        <div className="mt-8">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-2">
            <div className="flex items-center gap-2">
              <h2 className="text-base font-bold text-slate-900">Orders</h2>
              <span className="text-blue-600 text-xs font-medium">
                {filteredOrders.length} orders
              </span>
              {shortStockCount > 0 && (
                <span className="text-red-600 text-xs font-semibold" title="Order numbers in red have less stock available than the order quantity">
                  {shortStockCount} with not enough stock
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                placeholder="Filter by order no or shade"
                value={orderSearch}
                onChange={e => setOrderSearch(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') { setAppliedOrderSearch(orderSearch); setOrderPage(1); } }}
                className="text-xs py-1 px-2.5 w-48 sm:w-56"
              />
              <button
                onClick={() => { setAppliedOrderSearch(orderSearch); setOrderPage(1); }}
                className="px-2.5 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Filter
              </button>
              <button
                onClick={() => { setOrderSearch(""); setAppliedOrderSearch(""); setOrderPage(1); }}
                className="px-2.5 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Clear
              </button>

              <div className="h-4 w-[1px] bg-slate-300 mx-1 hidden sm:block"></div>

              <button
                onClick={() => setShowAddOrder(true)}
                className="px-3 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Add order
              </button>
              <button
                onClick={fetchData}
                className="px-3 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Reload from ERP
              </button>
            </div>
          </div>

          <div className="overflow-x-auto border border-slate-200 rounded">
            <table className="erp-table">
              <thead>
                <tr>
                  <th className="w-10">#</th>
                  <th>ORDER NO</th>
                  <th>SHADE</th>
                  <th className="num-col">ORDER QTY (KG)</th>
                  <th className="num-col">AVAILABLE STOCK (KG)</th>
                  <th className="num-col">MINS / BATCH</th>
                  <th>DUE DATE</th>
                  <th className="num-col">PRIORITY</th>
                  <th className="num-col">WASH MINS AFTER SHADE</th>
                  <th className="w-16 text-center">ACTION</th>
                </tr>
              </thead>
              <tbody>
                {currentOrdersPageData.map((ord, idx) => (
                  <tr key={ord.id}>
                    <td className="text-slate-400">{(orderPage - 1) * ordersPerPage + idx + 1}</td>
                    <td className="font-semibold text-slate-800"><OrderNo orderNo={ord.order_no} order={ord} /></td>
                    <td className="text-slate-600">{ord.shade}</td>
                    <td className="num-col font-medium">{ord.order_qty}</td>
                    <td
                      className={`num-col ${ord.stock_short ? "text-red-600 font-semibold" : "text-slate-600"}`}
                      title={`Shared stock left when this order's turn comes: ${ord.stock_available_kg} kg. It uses ${ord.stock_used_kg} kg, leaving ${ord.stock_left_kg} kg.`}
                    >
                      {ord.stock_available_kg}
                      <span className="block text-[10px] text-slate-400 font-normal">→ {ord.stock_left_kg} left</span>
                    </td>
                    <td className="num-col text-slate-600">{ord.mins_per_batch}</td>
                    <td className="text-slate-600">{ord.due_date}</td>
                    <td className="num-col text-slate-600">{ord.priority}</td>
                    <td className="num-col text-slate-600">{ord.wash_mins}</td>
                    <td className="text-center">
                      <button
                        onClick={() => setEditingOrder(ord)}
                        className="px-2.5 py-0.5 text-xs font-semibold text-blue-600 hover:text-blue-800 bg-blue-50/70 hover:bg-blue-100 border border-blue-200 rounded transition-colors cursor-pointer"
                        title={`Edit order ${ord.order_no}`}
                      >
                        Edit
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Orders Pagination */}
          <Pagination page={orderPage} totalPages={totalOrderPages} onChange={setOrderPage} />
        </div>

        {/* SECTION 2: Vessels Table */}
        <div className="mt-8">
          <div className="flex items-center justify-between mb-2">
            <div className="flex items-center gap-2">
              <h2 className="text-base font-bold text-slate-900">Vessels</h2>
              <span className="text-blue-600 text-xs font-medium">
                {data?.vessels?.length ?? 0} vessels
              </span>
              {(data?.vessels?.length || 0) > 7 && (
                <button
                  onClick={() => setShowAllVessels(prev => !prev)}
                  className="text-xs text-blue-600 hover:text-blue-800 font-medium underline ml-2 cursor-pointer"
                >
                  {showAllVessels ? "Show fewer (7)" : `View all (${data.vessels.length})`}
                </button>
              )}
            </div>

            <div className="flex items-center gap-2">
              <button
                onClick={() => setShowAddVessel(true)}
                className="px-3 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Add vessel
              </button>
              <button
                onClick={fetchData}
                className="px-3 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Reload from ERP
              </button>
            </div>
          </div>

          <div className="overflow-x-auto border border-slate-200 rounded">
            <table className="erp-table">
              <thead>
                <tr>
                  <th className="w-10">#</th>
                  <th>VESSEL NO</th>
                  <th className="num-col">MIN CAPACITY (KG)</th>
                  <th className="num-col">MAX CAPACITY (KG)</th>
                  <th className="w-16 text-center">ACTION</th>
                </tr>
              </thead>
              <tbody>
                {(showAllVessels ? (data?.vessels || []) : (data?.vessels || []).slice(0, 7)).map((v, idx) => {
                  const currentMinVal = editingMinCaps[v.id] !== undefined ? editingMinCaps[v.id] : (v.min_cap ?? 0);
                  const isMinChanged = editingMinCaps[v.id] !== undefined && Number(editingMinCaps[v.id]) !== Number(v.min_cap);
                  const currentMaxVal = editingMaxCaps[v.id] !== undefined ? editingMaxCaps[v.id] : (v.max_cap ?? 0);
                  const isMaxChanged = editingMaxCaps[v.id] !== undefined && Number(editingMaxCaps[v.id]) !== Number(v.max_cap);

                  return (
                    <tr key={v.id}>
                      <td className="text-slate-400">{idx + 1}</td>
                      <td className="font-semibold text-slate-800">{v.code}</td>
                      <td className="num-col">
                        <div className="inline-flex items-center justify-end gap-1">
                          <input
                            type="number"
                            min="0"
                            step="1"
                            value={currentMinVal}
                            onChange={e => handleMinCapChange(v.id, e.target.value)}
                            onBlur={() => handleSaveMinCap(v)}
                            onKeyDown={e => { if (e.key === 'Enter') handleSaveMinCap(v); }}
                            className="w-20 text-right px-2 py-0.5 text-xs font-semibold text-slate-800 bg-white border border-slate-300 rounded focus:border-blue-600 focus:ring-1 focus:ring-blue-200 shadow-2xs"
                            title="Modify Minimum Capacity manually (Press Enter or click away to save)"
                          />
                          {isMinChanged && (
                            <button
                              onMouseDown={e => e.preventDefault() /* keep focus so input blur doesn't save twice */}
                              onClick={() => handleSaveMinCap(v)}
                              disabled={savingVesselId === v.id}
                              className="px-1.5 py-0.5 bg-blue-600 hover:bg-blue-700 text-white rounded text-[10px] font-bold shadow-xs cursor-pointer"
                              title="Save Minimum Capacity"
                            >
                              {savingVesselId === v.id ? '...' : '✓'}
                            </button>
                          )}
                        </div>
                      </td>
                      <td className="num-col font-medium">
                        <div className="inline-flex items-center justify-end gap-1">
                          <input
                            type="number"
                            min="1"
                            step="1"
                            value={currentMaxVal}
                            onChange={e => handleMaxCapChange(v.id, e.target.value)}
                            onBlur={() => handleSaveMaxCap(v)}
                            onKeyDown={e => { if (e.key === 'Enter') handleSaveMaxCap(v); }}
                            className="w-20 text-right px-2 py-0.5 text-xs font-semibold text-slate-800 bg-white border border-slate-300 rounded focus:border-blue-600 focus:ring-1 focus:ring-blue-200 shadow-2xs"
                            title="Modify Maximum Capacity manually (Press Enter or click away to save)"
                          />
                          {isMaxChanged && (
                            <button
                              onMouseDown={e => e.preventDefault() /* keep focus so input blur doesn't save twice */}
                              onClick={() => handleSaveMaxCap(v)}
                              disabled={savingVesselId === v.id}
                              className="px-1.5 py-0.5 bg-blue-600 hover:bg-blue-700 text-white rounded text-[10px] font-bold shadow-xs cursor-pointer"
                              title="Save Maximum Capacity"
                            >
                              {savingVesselId === v.id ? '...' : '✓'}
                            </button>
                          )}
                        </div>
                      </td>
                      <td className="text-center">
                        <button
                          onClick={() => setEditingVessel(v)}
                          className="px-2.5 py-0.5 text-xs font-semibold text-blue-600 hover:text-blue-800 bg-blue-50/70 hover:bg-blue-100 border border-blue-200 rounded transition-colors cursor-pointer"
                          title={`Edit vessel ${v.code}`}
                        >
                          Edit
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>

        {/* SECTION 3: Breakdowns and Holidays */}
        <div className="mt-8">
          <div className="flex items-center justify-between mb-2">
            <h2 className="text-base font-bold text-slate-900">Breakdowns and holidays</h2>
            <button
              onClick={() => setShowAddDowntime(true)}
              className="px-3 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
            >
              Add downtime
            </button>
          </div>

          <div className="border border-slate-200 rounded p-6 text-center bg-white">
            {(!data?.breakdowns || data.breakdowns.length === 0) ? (
              <div>
                <p className="text-xs text-slate-600 font-medium">No breakdowns or holidays entered</p>
                <p className="text-[11px] text-slate-400 mt-1">
                  Leave the vessel no blank for a production holiday that applies to every vessel.
                </p>
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="erp-table">
                  <thead>
                    <tr>
                      <th>VESSEL</th>
                      <th>START TIME</th>
                      <th>END TIME</th>
                      <th>REASON</th>
                      <th className="w-16 text-center">ACTION</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.breakdowns.map(b => (
                      <tr key={b.id}>
                        <td>{b.vessel}</td>
                        <td>{b.start_time}</td>
                        <td>{b.end_time}</td>
                        <td>{b.reason}</td>
                        <td className="text-center">
                          <button
                            onClick={() => handleDeleteDowntime(b)}
                            className="px-2.5 py-0.5 text-xs font-semibold text-red-600 hover:bg-red-50 border border-red-200 rounded cursor-pointer"
                          >
                            Remove
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>

        {/* Repeat Proposed Plan Banner */}
        <div className="plan-banner mt-6">{planBannerText}</div>

        {/* SECTION 4: 6 Stat KPI Cards matching Page 1 bottom */}
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3 mt-4">
          <div className="kpi-card kpi-card-blue">
            <div className="text-2xl font-bold text-slate-900 tracking-tight">{kpis.orders_to_dye}</div>
            <div className="text-xs text-slate-500 mt-0.5">Orders to dye</div>
          </div>

          <div className="kpi-card kpi-card-blue">
            <div className="text-2xl font-bold text-slate-900 tracking-tight">{kpis.batches}</div>
            <div className="text-xs text-slate-500 mt-0.5">Batches</div>
          </div>

          <div className="kpi-card kpi-card-blue">
            <div className="text-2xl font-bold text-slate-900 tracking-tight">{kpis.total_to_dye_kg}</div>
            <div className="text-xs text-slate-500 mt-0.5">Total to dye (kg)</div>
          </div>

          <div className="kpi-card kpi-card-red">
            <div className="text-2xl font-bold text-slate-900 tracking-tight">{kpis.orders_late}</div>
            <div className="text-xs text-slate-500 mt-0.5">Orders late</div>
          </div>

          <div className="kpi-card kpi-card-amber">
            <div className="text-2xl font-bold text-slate-900 tracking-tight">{kpis.already_overdue}</div>
            <div className="text-xs text-slate-500 mt-0.5">Already overdue at start</div>
          </div>

          <div className="kpi-card kpi-card-blue">
            <div className="text-2xl font-bold text-slate-900 tracking-tight">{kpis.avg_vessel_fill}</div>
            <div className="text-xs text-slate-500 mt-0.5">Average vessel fill</div>
          </div>
        </div>

        {/* SECTION 5: Gantt Chart (Page 2) */}
        <div className="mt-8">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-2">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-bold text-slate-900">Gantt chart</h2>
                {/* Overall production clock: independent of the individual vessels */}
                <div className="flex items-center gap-1.5 ml-1">
                  <button
                    onClick={() => trackingAction("clock/start", "Production clock started")}
                    disabled={clockRunning || trackingBusy || !tracking}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-bold text-white bg-emerald-600 hover:bg-emerald-700 disabled:opacity-40 disabled:cursor-not-allowed shadow-xs"
                    title="Start the live production line from the exact current time"
                  >
                    ▶ START
                  </button>
                  <button
                    onClick={() => trackingAction("clock/stop", "Production clock stopped")}
                    disabled={!clockRunning || trackingBusy || !tracking}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-bold text-white bg-red-600 hover:bg-red-700 disabled:opacity-40 disabled:cursor-not-allowed shadow-xs"
                    title="Stop and freeze the production line at the exact current time"
                  >
                    ■ STOP
                  </button>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[10px] font-bold border ${
                      clockRunning ? "bg-emerald-50 text-emerald-700 border-emerald-300" : "bg-slate-100 text-slate-600 border-slate-300"
                    }`}
                  >
                    {clockRunning && <span className="inline-block w-1.5 h-1.5 rounded-full bg-emerald-500 mr-1 animate-pulse align-middle"></span>}
                    {clockRunning ? "RUNNING" : "STOPPED"}
                  </span>
                  {trackMs != null && (
                    <span className="text-[11px] font-mono text-slate-600" title="Production clock (Asia/Kolkata)">
                      {clockRunning ? "since " + fmtISTDateTime(Date.parse(clock.started_at)) : "stopped at " + fmtISTDateTime(trackMs)}
                    </span>
                  )}
                </div>
              </div>
              <p className="text-xs text-slate-500">
                {data?.batches?.length ?? 0} batches ({fixedCount} fixed) on {data?.vessels?.length ?? 0} vessels, {ganttHours} h
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="flex items-center border border-slate-300 rounded overflow-hidden">
                <button
                  onClick={() => setZoom(zoomLevel * 1.5)}
                  disabled={zoomLevel >= ZOOM_MAX}
                  className="px-2 py-0.5 bg-white hover:bg-slate-50 text-xs border-r border-slate-300 disabled:opacity-40"
                  title="Zoom In"
                >
                  +
                </button>
                <button
                  onClick={() => setZoom(zoomLevel / 1.5)}
                  disabled={zoomLevel <= ZOOM_MIN}
                  className="px-2 py-0.5 bg-white hover:bg-slate-50 text-xs border-r border-slate-300 disabled:opacity-40"
                  title="Zoom Out"
                >
                  -
                </button>
                <button
                  onClick={handleZoomFit}
                  className="px-2.5 py-0.5 bg-white hover:bg-slate-50 text-xs border-r border-slate-300"
                  title="Fit the whole plan into the visible width"
                >
                  Fit
                </button>
                <button
                  onClick={handleZoomOneDay}
                  className="px-2.5 py-0.5 bg-white hover:bg-slate-50 text-xs border-r border-slate-300"
                  title="Show one full day across the visible width"
                >
                  1 day
                </button>
                <button
                  onClick={() => setZoom(4)}
                  className="px-2.5 py-0.5 bg-white hover:bg-slate-50 text-xs"
                  title="10-minute time scale"
                >
                  10 min
                </button>
              </div>

              <div className="flex items-center gap-1.5 text-xs text-slate-600">
                <span>Colour by</span>
                <select
                  value={colourBy}
                  onChange={e => setColourBy(e.target.value)}
                  className="text-xs py-0.5 px-2"
                >
                  <option value="Order">Order</option>
                  <option value="Shade">Shade</option>
                  <option value="Vessel">Vessel</option>
                </select>
              </div>

              <input
                type="text"
                placeholder="Find order (e.g. Order 5) or shade"
                value={ganttSearch}
                onChange={e => setGanttSearch(e.target.value)}
                className="text-xs py-1 px-2.5 w-44"
              />
              <button
                onClick={() => { setGanttSearch(""); setHighlightedOrder(null); }}
                className="px-2.5 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Clear
              </button>
              <a
                href="/api/vessel-planning/calendar.ics"
                download="vessel-planning.ics"
                className="px-2.5 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
                title="Download every batch, due date and downtime as a calendar file. In Google Calendar: Settings → Import & export → Import."
              >
                📅 Export to Google Calendar
              </a>
            </div>
          </div>
          <p className="text-[11px] text-slate-400 mb-2">
            Plan starts {fmtDateTime(PLAN_START)} · Now: <span className="font-mono">{fmtISTDateTime(nowMs)}</span> IST
            {tracking?.time && (
              <span title={`Clock offset ${tracking.time.offset_ms} ms${tracking.time.last_sync_utc ? `, last checked ${tracking.time.last_sync_utc}` : ""}`}>
                {" "}({tracking.time.source === "google" ? "synced with Google time" : "server time"})
              </span>
            )}
            {highlightedOrderObj && (
              <> · <span className="text-red-600 font-medium">
                {highlightedOrderObj.order_no} due {highlightedOrderObj.due_date}
                {highlightedOrderObj.completes && highlightedOrderObj.completes !== "-" ? `, completes ${highlightedOrderObj.completes}` : ""}
                {dueMin !== null && dueMin < 0 ? " (already overdue)" : ""}
              </span></>
            )}
          </p>

          {/* Gantt Timeline View */}
          <div ref={ganttScrollRef} className="gantt-container rounded border border-slate-200">
            {/* Header Row: Vessel title & Time ticks */}
            <div className="flex border-b border-slate-200 bg-slate-50 text-[11px] font-semibold text-slate-600">
              <div className="w-[140px] min-w-[140px] p-2 border-r border-slate-200 sticky left-0 bg-slate-50 z-20">
                VESSEL
              </div>
              <div
                className="flex flex-col relative"
                style={{ width: `${timelinePixelWidth}px`, minWidth: `${timelinePixelWidth}px` }}
              >
                <div className="relative h-[24px] border-b border-slate-200">
                  {dayLabels.map((label, d) => (
                    <div
                      key={label}
                      style={{ left: `${d * 1440 * pxPerMin}px`, width: `${1440 * pxPerMin}px` }}
                      className="absolute top-0 bottom-0 px-2 py-1 text-slate-500 font-bold border-l border-slate-300 truncate"
                    >
                      <span className="sticky left-[148px]">{label}</span>
                    </div>
                  ))}
                  {showNow && !clockRunning && (
                    <div className="absolute top-0 bottom-0 w-px bg-slate-400 z-[14]" style={{ left: `${nowMin * pxPerMin}px` }}>
                      <span className="absolute top-[4px] left-[3px] text-slate-500 text-[9px] font-semibold whitespace-nowrap">now</span>
                    </div>
                  )}
                  {showTrack && (
                    <div className="absolute top-0 bottom-0 w-[2px] bg-red-600 z-[16]" style={{ left: `${trackMin * pxPerMin}px` }}>
                      <span className="absolute top-[4px] left-[4px] bg-red-600 text-white text-[9px] font-bold px-1 rounded-sm whitespace-nowrap font-mono">
                        {clockRunning ? "▶ " : "■ "}{fmtISTTime(trackMs)}
                      </span>
                    </div>
                  )}
                </div>
                <div className="relative h-[22px]" style={gridStyle}>
                  {timeTicks.map(tick => (
                    <div
                      key={tick.key}
                      style={{ left: `${tick.left}px` }}
                      className={`absolute top-0 bottom-0 pl-1 pt-1 font-mono text-[10px] whitespace-nowrap ${
                        tick.hour ? "text-slate-600 font-semibold" : "text-slate-400"
                      }`}
                    >
                      {tick.label}
                    </div>
                  ))}
                  {showNow && !clockRunning && (
                    <div className="absolute top-0 bottom-0 w-px bg-slate-400 z-[14]" style={{ left: `${nowMin * pxPerMin}px` }} />
                  )}
                  {showTrack && (
                    <div className="absolute top-0 bottom-0 w-[2px] bg-red-600 z-[16]" style={{ left: `${trackMin * pxPerMin}px` }} />
                  )}
                </div>
              </div>
            </div>

            {/* Vessel Rows */}
            <div className="divide-y divide-slate-100">
              {(data?.vessels || []).map(v => {
                const vesselBatches = (data?.batches || []).filter(b => b.vessel === v.code);
                const vesselExecutions = (tracking?.executions || []).filter(ex => ex.vessel === v.code);
                return (
                  <div key={v.code} className={`gantt-row ${vesselExecutions.length ? "gantt-row-exec" : ""}`}>
                    {/* Left Vessel Header Cell */}
                    <div className="gantt-vessel-cell">
                      <div>
                        <div className="font-bold text-slate-800">{v.code}</div>
                        <div className="text-[10px] text-slate-400">{v.min_cap} - {v.max_cap} kg</div>
                      </div>
                      <div className="text-[11px] font-medium text-slate-500">
                        {v.fill_pct}%
                      </div>
                    </div>

                    {/* Timeline Area with Batches */}
                    <div
                      className={`gantt-timeline-area ${dragTargets ? (dragTargets.valid.includes(v.code) ? "gantt-drop-valid" : dragTargets.partial?.[v.code] ? "gantt-drop-partial" : "gantt-drop-refused") : ""}`}
                      style={{ width: `${timelinePixelWidth}px`, minWidth: `${timelinePixelWidth}px`, ...gridStyle }}
                      data-vessel={v.code}
                      onDragOver={e => { if (dragRef.current) e.preventDefault(); }}
                      onDrop={e => dropBatch(e, v.code)}
                      title={dragTargets?.refused[v.code] || undefined}
                      data-drop={dragTargets?.partial?.[v.code] ? "partial" : undefined}
                    >
                      {showNow && !clockRunning && (
                        <div className="absolute top-0 bottom-0 w-px bg-slate-400 z-[14] pointer-events-none" style={{ left: `${nowMin * pxPerMin}px` }} />
                      )}
                      {showTrack && (
                        <div className="absolute top-0 bottom-0 w-[2px] bg-red-600 z-[16] pointer-events-none" style={{ left: `${trackMin * pxPerMin}px` }} />
                      )}
                      {/* Actual execution on this vessel: one labelled box per run period and per
                          downtime period, in a lane below the planned blocks (plan untouched).
                          Box colour follows the status: running green, paused orange, completed blue. */}
                      {vesselExecutions.map(ex => {
                        const parts = [];
                        ex.segments.forEach((s, i) => {
                          const sMs = Date.parse(s.started_at);
                          const eMs = s.stopped_at ? Date.parse(s.stopped_at) : nowMs;
                          if (i > 0 && ex.segments[i - 1].stopped_at) {
                            parts.push({ kind: "down", from: Date.parse(ex.segments[i - 1].stopped_at), to: sMs });
                          }
                          parts.push({ kind: "run", from: sMs, to: eMs, restart: s.is_restart, open: !s.stopped_at });
                        });
                        const last = ex.segments[ex.segments.length - 1];
                        if (ex.status === "PAUSED" && last?.stopped_at) {
                          parts.push({ kind: "down", from: Date.parse(last.stopped_at), to: nowMs, open: true });
                        }
                        return parts.map((p, i) => {
                          const l = minFromUtc(p.from) * pxPerMin;
                          const w = Math.max(2, (p.to - p.from) / 60000 * pxPerMin);
                          const dur = fmtDuration((p.to - p.from) / 60000);
                          let tone, statusText;
                          if (p.kind === "down") {
                            tone = "paused";
                            statusText = p.open ? `Paused · ${dur}` : `Paused ${dur}`;
                          } else if (ex.status === "COMPLETED") {
                            tone = "completed";
                            statusText = `Completed · ${dur}`;
                          } else if (p.open) {
                            tone = "running";
                            statusText = `${p.restart ? "Running (restarted)" : "Running"} · ${dur}`;
                          } else {
                            tone = "running";
                            statusText = `Ran ${dur}`;
                          }
                          const showText = w >= 44;
                          return (
                            <div
                              key={`${ex.batch_uid}-${i}`}
                              className={`gantt-exec-box gantt-exec-${tone} ${p.open ? "gantt-exec-open" : ""}`}
                              style={{ left: `${l}px`, width: `${w}px`, padding: showText ? undefined : 0 }}
                              title={`${ex.order_no} #${ex.batch_no} on ${ex.vessel} — ${statusText} · ${fmtISTTime(p.from)} – ${p.open ? "now" : fmtISTTime(p.to)}`}
                            >
                              {showText && (
                                <>
                                  <span className="exec-order">{ex.order_no}</span>
                                  <span className="exec-status">{statusText}</span>
                                </>
                              )}
                            </div>
                          );
                        });
                      })}
                      {dueInView && (
                        <div className="absolute top-0 bottom-0 border-l-2 border-dashed border-red-600 z-[15] pointer-events-none" style={{ left: `${dueMin * pxPerMin}px` }} />
                      )}
                      {/* Batches on this vessel: exact pixels, no minimum width */}
                      {vesselBatches.map(b => {
                        const leftPx = (b.start_minutes || 0) * pxPerMin;
                        const widthPx = (b.duration_minutes || 0) * pxPerMin;
                        const startClock = fmtClock(b.start_minutes || 0);
                        const endClock = fmtClock((b.start_minutes || 0) + (b.duration_minutes || 0));
                        const colors = batchColor(b);
                        const belowMin = (b.batch_kg || 0) < (Number(b.min_cap) || 0);

                        const term = ganttSearch.trim().toLowerCase();
                        const isSearchMatch = term && (
                          orderMatches(b.order, term) ||
                          (b.shade && b.shade.toLowerCase().includes(term))
                        );

                        const isHighlighted = highlightedOrder && b.order === highlightedOrder;

                        return (
                          <div
                            key={b.id}
                            data-batch={b.id}
                            draggable={canDrag(b)}
                            onDragStart={e => startDrag(e, b)}
                            onDragEnd={endDrag}
                            onClick={() => setHighlightedOrder(b.order === highlightedOrder ? null : b.order)}
                            onDoubleClick={() => setEditingBatch(b)}
                            onMouseEnter={e => {
                              const rect = e.currentTarget.getBoundingClientRect();
                              setTooltipPos({ x: Math.min(rect.left, window.innerWidth - 290), y: rect.bottom + 6 });
                              setHoveredBatch(b);
                            }}
                            onMouseLeave={() => setHoveredBatch(null)}
                            style={{
                              left: `${leftPx}px`,
                              width: `${widthPx}px`,
                              backgroundColor: colors.bg,
                              color: colors.text,
                              borderColor: colors.border
                            }}
                            className={`gantt-batch-block border ${
                              isHighlighted ? "gantt-batch-highlighted ring-2 ring-blue-600" : ""
                            } ${isSearchMatch ? "ring-2 ring-amber-500 font-bold" : ""} ${
                              b.is_fixed ? "gantt-batch-locked" : ""
                            } ${b.moved_by_hand && !isHighlighted && !isSearchMatch ? "ring-2 ring-amber-400" : ""} ${
                              belowMin ? "border-dashed" : ""
                            }`}
                            title={`${b.order} • ${b.shade} (${b.batch_kg} kg) • ${startClock}–${endClock} (${b.duration_minutes} min)${execByUid[b.uid] ? ` • ${EXEC_STYLE[execByUid[b.uid].status].label}` : ""} — double-click to edit / start / stop${canDrag(b) ? "; drag to move" : ""}`}
                          >
                            <div className="flex items-center justify-between gap-1 w-full overflow-hidden px-1 pointer-events-none">
                              <span className="font-bold truncate text-[11px] tracking-tight">
                                {execByUid[b.uid] && (
                                  <span
                                    className={`inline-block w-2 h-2 rounded-full mr-1 align-middle ${execByUid[b.uid].status === "RUNNING" ? "animate-pulse" : ""}`}
                                    style={{ backgroundColor: EXEC_STYLE[execByUid[b.uid].status].dot }}
                                  />
                                )}
                                <OrderNo orderNo={b.order} order={orderByNo[b.order]} />
                                {orderByNo[b.order]?.stock_short && <span className="text-red-600" title="Not enough stock"> ⚠</span>}
                                {widthPx >= 170 && (
                                  <span className="font-mono font-normal text-[10px] opacity-75"> · {startClock}–{endClock}</span>
                                )}
                              </span>
                              {widthPx >= 90 && (
                                <span className="font-semibold text-[10px] opacity-90 shrink-0">
                                  {b.batch_kg}kg
                                </span>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Floating Tooltip */}
          {hoveredBatch && (
            <div
              className="batch-tooltip"
              style={{ left: `${tooltipPos.x}px`, top: `${tooltipPos.y}px` }}
            >
              <div className="flex items-center justify-between gap-3 border-b border-slate-700 pb-1.5 mb-1.5">
                <div className="font-bold text-white text-xs">
                  {orderByNo[hoveredBatch.order]?.stock_short
                    ? <span className="text-red-400">{hoveredBatch.order} · not enough stock (short {orderByNo[hoveredBatch.order].stock_short_kg} kg)</span>
                    : hoveredBatch.order}
                </div>
                <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-blue-600/70 text-blue-100">
                  Batch #{hoveredBatch.batch_no}
                </span>
              </div>
              <div className="text-slate-300 font-medium text-[11px] mb-2">{hoveredBatch.shade}</div>
              <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[10px]">
                <div>Vessel: <span className="text-white font-semibold">{hoveredBatch.vessel}</span></div>
                <div>Weight: <span className="text-white font-semibold">{hoveredBatch.batch_kg} kg</span></div>
                <div>Capacity Fill: <span className="text-emerald-400 font-semibold">{hoveredBatch.fill_pct}%</span></div>
                <div>Wash Before: <span className="text-slate-300">{hoveredBatch.wash_before || "-"}</span></div>
                <div>Start: <span className="text-white font-mono">{hoveredBatch.start}</span></div>
                <div>End: <span className="text-white font-mono">{hoveredBatch.end}</span></div>
              </div>
              <div className="mt-2 pt-1.5 border-t border-slate-700/80 text-[10px] text-slate-400 flex items-center justify-between">
                <span>Status: <strong className={hoveredBatch.is_fixed ? "text-amber-400" : "text-emerald-400"}>{hoveredBatch.is_fixed ? "Fixed (Locked)" : "Active Plan"}</strong></span>
                <span className="italic text-slate-500">Double-click to edit</span>
              </div>
            </div>
          )}

          {/* Gantt Legend matching screenshot */}
          <div className="mt-3 text-xs text-slate-500 space-y-1.5 border-t border-slate-100 pt-3">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px]">
              <div className="flex items-center gap-1.5">
                <span className="w-3 h-3 rounded-xs bg-indigo-100 border border-indigo-300"></span>
                <span>Each {colourBy.toLowerCase()} has its own colour (colours repeat)</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-3 h-3 rounded-xs bg-slate-100 border border-slate-500"></span>
                <span>Fixed plan (locked)</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="border-b-2 border-amber-500 px-1 font-mono text-[10px]">-</span>
                <span>Amber underline = not a preferred vessel</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-3 h-3 border border-dashed border-slate-400"></span>
                <span>Dashed outline = below the vessel minimum</span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5 ml-auto">
                <span className="font-bold text-slate-700 text-[11px] mr-1">Orders:</span>
                {(data?.orders || []).map(o => {
                  const col = getOrderColor(o.order_no);
                  return (
                    <span
                      key={o.id}
                      onClick={() => setHighlightedOrder(highlightedOrder === o.order_no ? null : o.order_no)}
                      style={{ backgroundColor: col.bg, color: col.text, borderColor: col.border }}
                      className={`px-2 py-0.5 rounded text-[10px] font-bold border cursor-pointer transition-all ${
                        highlightedOrder === o.order_no ? "ring-2 ring-blue-600 scale-105" : "hover:opacity-80"
                      }`}
                      title={`Click to highlight ${o.order_no} (${o.shade})${o.stock_short ? ` — not enough stock, short ${o.stock_short_kg} kg` : ""}`}
                    >
                      <OrderNo orderNo={o.order_no} order={o} />
                    </span>
                  );
                })}
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-3 h-3 rounded-xs ring-2 ring-amber-400"></span>
                <span>Amber ring = moved by hand</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-3 h-3 bg-slate-200"></span>
                <span>Holiday</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-[2px] h-3 bg-red-600"></span>
                <span>Production clock (live when RUNNING, frozen when STOPPED)</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-px h-3 bg-slate-400"></span>
                <span>Now (when the clock is stopped)</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-2 h-2 rounded-full" style={{ backgroundColor: EXEC_STYLE.RUNNING.dot }}></span>
                <span className="w-2 h-2 rounded-full" style={{ backgroundColor: EXEC_STYLE.PAUSED.dot }}></span>
                <span className="w-2 h-2 rounded-full" style={{ backgroundColor: EXEC_STYLE.COMPLETED.dot }}></span>
                <span>Batch running / paused / completed</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="w-5 h-3 rounded border gantt-exec-running"></span>
                <span className="w-5 h-3 rounded border gantt-exec-paused"></span>
                <span className="w-5 h-3 rounded border gantt-exec-completed"></span>
                <span>Actual production boxes: running / paused (downtime) / completed — dashed edge = still in progress</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="text-red-600 font-bold">Order N ⚠</span>
                <span>Red order number = not enough stock</span>
              </div>
              <div className="flex items-center gap-1.5">
                <span className="h-3 border-l-2 border-dashed border-red-600"></span>
                <span>Due date of the clicked order</span>
              </div>
            </div>

            <p className="text-[11px] text-slate-400">
              Hover a batch for details. Click a batch to highlight every batch of that order. Type in the box to find an order or shade. Double-click a batch (or use Edit in the batch schedule) to change it or move it to another vessel or time; click a batch schedule row for details and an "Add to Google Calendar" link. Fixed plan batches cannot be moved.
            </p>
          </div>
        </div>

        {/* SECTION 6: Order Summary Table (Page 2) */}
        <div className="mt-8">
          <div className="flex items-center justify-between mb-2">
            <div className="flex items-center gap-2">
              <h2 className="text-base font-bold text-slate-900">Order summary</h2>
              <span className="text-blue-600 text-xs font-medium">
                {data?.orders?.length ?? 0} orders
              </span>
            </div>
          </div>

          <div className="overflow-x-auto border border-slate-200 rounded">
            <table className="erp-table">
              <thead>
                <tr>
                  <th>ORDER</th>
                  <th className="num-col">PRIORITY</th>
                  <th>SHADE</th>
                  <th className="num-col">ORDER KG</th>
                  <th className="num-col">STOCK USED KG</th>
                  <th className="num-col">ALREADY FIXED KG</th>
                  <th className="num-col">TO DYE KG</th>
                  <th className="num-col">BATCHES</th>
                  <th>COMPLETES</th>
                </tr>
              </thead>
              <tbody>
                {currentSummaryPageData.map(ord => (
                  <tr key={ord.id}>
                    <td className="font-semibold text-slate-800"><OrderNo orderNo={ord.order_no} order={ord} /></td>
                    <td className="num-col text-slate-600">{ord.priority}</td>
                    <td className="text-slate-600">{ord.shade}</td>
                    <td className="num-col font-medium">{ord.order_qty}</td>
                    <td className={`num-col ${ord.stock_short ? "text-red-600 font-semibold" : "text-slate-600"}`} title={`Uses ${ord.stock_used_kg} kg of shared stock${ord.stock_short ? `, short ${ord.stock_short_kg} kg` : ""}`}>{ord.stock_used_kg}</td>
                    <td className="num-col text-slate-600">{ord.already_fixed_kg || 0}</td>
                    <td className="num-col font-medium">{ord.to_dye_kg}</td>
                    <td className="num-col text-slate-600">{ord.batches_count ?? 0}</td>
                    <td className="text-slate-600">{ord.completes || "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Order Summary Pagination */}
          <Pagination page={summaryPage} totalPages={totalSummaryPages} onChange={setSummaryPage} />
        </div>

        {/* SECTION 7: Batch Schedule Table (Page 2 & 3) */}
        <div className="mt-8">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-2">
            <div className="flex items-center gap-2">
              <h2 className="text-base font-bold text-slate-900">Batch schedule</h2>
              <span className="text-blue-600 text-xs font-medium">
                {filteredBatches.length} batches
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                placeholder="Filter by order no"
                value={batchOrderSearch}
                onChange={e => setBatchOrderSearch(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') { setAppliedBatchOrderSearch(batchOrderSearch); setBatchPage(1); } }}
                className="text-xs py-1 px-2.5 w-44"
              />
              <select
                value={batchVesselFilter}
                onChange={e => { setBatchVesselFilter(e.target.value); setBatchPage(1); }}
                className="text-xs py-1 px-2"
              >
                <option value="All vessels">All vessels</option>
                {(data?.vessels || []).map(v => (
                  <option key={v.code} value={v.code}>{v.code}</option>
                ))}
              </select>
              <button
                onClick={() => { setAppliedBatchOrderSearch(batchOrderSearch); setBatchPage(1); }}
                className="px-2.5 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Filter
              </button>
              <button
                onClick={() => {
                  setBatchOrderSearch("");
                  setAppliedBatchOrderSearch("");
                  setBatchVesselFilter("All vessels");
                  setBatchPage(1);
                }}
                className="px-2.5 py-1 bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 text-xs rounded"
              >
                Clear
              </button>
            </div>
          </div>

          <div className="overflow-x-auto border border-slate-200 rounded">
            <table className="erp-table">
              <thead>
                <tr>
                  <th>ORDER</th>
                  <th>SHADE</th>
                  <th className="num-col">BATCH</th>
                  <th>PLAN</th>
                  <th>VESSEL</th>
                  <th className="num-col">MIN CAP</th>
                  <th className="num-col">MAX CAP</th>
                  <th className="num-col">BATCH KG</th>
                  <th className="num-col">FILL</th>
                  <th>WASH BEFORE</th>
                  <th>START</th>
                  <th>EXECUTION</th>
                <th className="w-16 text-center">ACTION</th>
                </tr>
              </thead>
              <tbody>
                {currentBatchPageData.map(b => (
                  <tr key={b.id} className="cursor-pointer" onClick={() => setSelectedBatch(b)}>
                    <td className="font-semibold text-slate-800"><OrderNo orderNo={b.order} order={orderByNo[b.order]} /></td>
                    <td className="text-slate-600">{b.shade}</td>
                    <td className="num-col text-slate-600">{b.batch_no}</td>
                    <td className="text-slate-600">{b.plan}</td>
                    <td className="font-semibold text-slate-800">{b.vessel}</td>
                    <td className="num-col text-slate-600">{b.min_cap}</td>
                    <td className="num-col text-slate-600">{b.max_cap}</td>
                    <td className="num-col font-medium">{b.batch_kg}</td>
                    <td className="num-col text-slate-600">{b.fill_pct}%</td>
                    <td className="text-slate-600">{b.wash_before || "-"}</td>
                    <td className="text-slate-600 font-mono text-[11px]">{b.start}</td>
                    <td onClick={e => e.stopPropagation()}>
                      <ExecutionControls batch={b} execution={execByUid[b.uid]} onAction={trackingAction} busy={trackingBusy} compact />
                    </td>
                    <td className="text-center" onClick={e => e.stopPropagation()}>
                      <button
                        onClick={() => setEditingBatch(b)}
                        className="px-2.5 py-0.5 text-xs font-semibold text-blue-600 hover:text-blue-800 bg-blue-50/70 hover:bg-blue-100 border border-blue-200 rounded transition-colors cursor-pointer"
                        title={`Edit batch #${b.batch_no} (${b.order})`}
                      >
                        Edit
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Batch Schedule Pagination */}
          <Pagination page={batchPage} totalPages={totalBatchPages} onChange={setBatchPage} />
        </div>

        {/* SECTION 7b: Production tracking — actual execution figures per vessel */}
        <div className="mt-10">
          <div className="flex flex-wrap items-baseline justify-between gap-2 mb-2">
            <h2 className="text-base font-bold text-slate-900">Production tracking</h2>
            <span className="text-[11px] text-slate-500">
              From recorded start / stop / restart times · Asia/Kolkata · machine running time, not wall-clock time
            </span>
          </div>
          {(tracking?.vessel_metrics || []).length === 0 ? (
            <div className="border border-slate-200 rounded p-4 text-xs text-slate-500 bg-white">
              No batch has been started yet. Use <b>▶ Start</b> in the batch schedule's Execution column, or double-click a batch on the Gantt chart.
            </div>
          ) : (
            <div className="overflow-x-auto border border-slate-200 rounded">
              <table className="erp-table">
                <thead>
                  <tr>
                    <th>VESSEL</th>
                    <th>STATUS</th>
                    <th className="num-col">RUNNING TIME</th>
                    <th className="num-col">DOWNTIME</th>
                    <th className="num-col">INTERRUPTIONS</th>
                    <th className="num-col">PLANNED</th>
                    <th className="num-col">ACTUAL VS PLANNED</th>
                    <th>LAST COMPLETED</th>
                    <th className="num-col">UTILIZATION</th>
                  </tr>
                </thead>
                <tbody>
                  {tracking.vessel_metrics.map(vm => (
                    <tr key={vm.vessel}>
                      <td className="font-semibold text-slate-800">{vm.vessel}</td>
                      <td className="text-[11px]">
                        {vm.running > 0 && <span className="mr-1 px-1.5 py-0.5 rounded border bg-emerald-50 text-emerald-700 border-emerald-300">{vm.running} running</span>}
                        {vm.paused > 0 && <span className="mr-1 px-1.5 py-0.5 rounded border bg-orange-50 text-orange-700 border-orange-300">{vm.paused} paused</span>}
                        {vm.completed > 0 && <span className="px-1.5 py-0.5 rounded border bg-blue-50 text-blue-700 border-blue-300">{vm.completed} done</span>}
                      </td>
                      <td className="num-col font-medium">{fmtDuration(vm.running_min)}</td>
                      <td className="num-col text-orange-700">{fmtDuration(vm.downtime_min)}</td>
                      <td className="num-col">{vm.interruptions}</td>
                      <td className="num-col text-slate-600">{fmtDuration(vm.planned_min)}</td>
                      <td className={`num-col ${vm.variance_min > 0 ? "text-red-600" : "text-slate-600"}`}>
                        {vm.variance_min > 0 ? "+" : ""}{fmtDuration(vm.variance_min)}
                      </td>
                      <td className="text-slate-600 font-mono text-[11px]">{vm.last_completed_at ? fmtISTDateTime(Date.parse(vm.last_completed_at)) : "-"}</td>
                      <td className="num-col font-semibold">{vm.utilization_pct != null ? `${vm.utilization_pct}%` : "-"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {(tracking?.clock?.sessions || []).length > 0 && (
            <details className="mt-2 text-[11px] text-slate-600">
              <summary className="cursor-pointer select-none">Production clock history ({tracking.clock.sessions.length})</summary>
              <ul className="mt-1 space-y-0.5 font-mono">
                {tracking.clock.sessions.map(s => (
                  <li key={s.id}>
                    ▶ {fmtISTDateTime(Date.parse(s.started_at))} → {s.stopped_at ? `■ ${fmtISTDateTime(Date.parse(s.stopped_at))} (${fmtDuration((Date.parse(s.stopped_at) - Date.parse(s.started_at)) / 60000)})` : "running"}
                    {s.time_source === "google" ? "  · Google time" : ""}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>

        {/* SECTION 8: Schedule Effectiveness Table (Page 3) */}
        <div className="mt-10">
          <h2 className="text-base font-bold text-slate-900 mb-2">Schedule effectiveness</h2>

          <div className="overflow-x-auto border border-slate-200 rounded">
            <table className="erp-table">
              <thead>
                <tr>
                  <th>MEASURE</th>
                  <th className="num-col">BASIC</th>
                  <th className="num-col">OPTIMISED</th>
                  <th>WHAT IT TELLS YOU</th>
                </tr>
              </thead>
              <tbody>
                {(data?.schedule_effectiveness || []).map((row, idx) => (
                  <tr key={idx}>
                    <td className="font-medium text-slate-800">{row.measure}</td>
                    <td className="num-col text-slate-600 font-mono">{row.basic}</td>
                    <td className="num-col text-slate-900 font-bold font-mono">{row.optimised}</td>
                    <td className="text-slate-500 text-xs">{row.what_it_tells_you}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <p className="text-[11px] text-slate-400 mt-2">
            Green marks the better value. The optimised schedule is shown below.
          </p>
        </div>

        {/* Footer URL matching screenshot */}
        <div className="mt-12 pt-4 border-t border-slate-200 text-slate-400 text-[11px] font-mono flex items-center justify-between">
          <span>localhost:58272/AIT/Transactions/FT_vessel_planning.aspx?timestamp=1793182352501</span>
          <span>1/3 &bull; 2/3 &bull; 3/3</span>
        </div>
      </div>

      {/* Modal: Add Order */}
      {showAddOrder && (
        <AddOrderModal
          defaultOrderNo={nextOrderNo}
          onClose={() => setShowAddOrder(false)}
          onSuccess={(msg) => { setShowAddOrder(false); fetchData(); showToast(msg || "Order added successfully!"); }}
        />
      )}

      {/* Modal: Add Vessel */}
      {showAddVessel && (
        <AddVesselModal
          onClose={() => setShowAddVessel(false)}
          onSuccess={(msg) => { setShowAddVessel(false); fetchData(); showToast(msg || "Vessel added successfully!"); }}
        />
      )}

      {/* Modal: Add Downtime */}
      {showAddDowntime && (
        <AddDowntimeModal
          vessels={data?.vessels || []}
          defaultStart={data?.config?.vessels_free_from}
          onClose={() => setShowAddDowntime(false)}
          onSuccess={(msg) => { setShowAddDowntime(false); fetchData(); showToast(msg || "Downtime registered!"); }}
        />
      )}

      {/* Modal: Batch Detail / Move */}
      {selectedBatch && (
        <BatchDetailModal
          batch={selectedBatch}
          vessels={data?.vessels || []}
          planStart={data?.plan_start}
          execution={execByUid[selectedBatch.uid]}
          onTrack={trackingAction}
          trackBusy={trackingBusy}
          onClose={() => setSelectedBatch(null)}
          onMoveSuccess={(msg) => { setSelectedBatch(null); fetchData(); showToast(msg || "Batch moved successfully!"); }}
        />
      )}

            {/* Modal: Edit Batch */}
      {editingBatch && (
        <EditBatchModal
          batch={editingBatch}
          vessels={data?.vessels || []}
          orders={data?.orders || []}
          planStart={data?.plan_start}
          execution={execByUid[editingBatch.uid]}
          onTrack={trackingAction}
          trackBusy={trackingBusy}
          onClose={() => setEditingBatch(null)}
          onSuccess={(msg) => { setEditingBatch(null); fetchData(); showToast(msg || "Batch updated successfully!"); }}
          onDelete={(msg) => { setEditingBatch(null); fetchData(); showToast(msg || "Batch deleted.", "info"); }}
        />
      )}

      {/* Modal: Edit Order */}
      {editingOrder && (
        <EditOrderModal
          order={editingOrder}
          onClose={() => setEditingOrder(null)}
          onSuccess={(msg) => { setEditingOrder(null); fetchData(); showToast(msg || "Order updated successfully!"); }}
          onDelete={(msg) => { setEditingOrder(null); fetchData(); showToast(msg || "Order deleted.", "info"); }}
        />
      )}

      {/* Modal: Edit Vessel */}
      {editingVessel && (
        <EditVesselModal
          vessel={editingVessel}
          onClose={() => setEditingVessel(null)}
          onSuccess={(msg) => { setEditingVessel(null); fetchData(); showToast(msg || "Vessel updated successfully!"); }}
          onDelete={(msg) => { setEditingVessel(null); fetchData(); showToast(msg || "Vessel deleted.", "info"); }}
        />
      )}
    </div>
  );
}

// Add Order Modal
function AddOrderModal({ defaultOrderNo, onClose, onSuccess }) {
  const [orderNo, setOrderNo] = useState(defaultOrderNo || "");
  const [shade, setShade] = useState("");
  const [orderQty, setOrderQty] = useState(100);
  const [minsPerBatch, setMinsPerBatch] = useState(60);
  const [dueDate, setDueDate] = useState(() => addDaysIso(7)); // yyyy-mm-dd for the date picker
  const [priority, setPriority] = useState(2);
  const [washMins, setWashMins] = useState(30);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!orderNo.trim() || !shade.trim()) return;
    try {
      setSubmitting(true);
      const res = await fetch("/api/vessel-planning/order", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          order_no: orderNo,
          shade,
          order_qty: Number(orderQty),
          mins_per_batch: Number(minsPerBatch),
          due_date: dueDate, // yyyy-mm-dd from the date picker; server stores dd/mm/yyyy
          priority: Number(priority),
          wash_mins: Number(washMins)
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      const okBody = await res.json().catch(() => ({}));
      onSuccess(okBody.message);
    } catch (err) {
      showError("Failed to create order: " + err.message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-md w-full p-5">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <h3 className="font-bold text-sm text-slate-800">Add Customer Order</h3>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">&times;</button>
        </div>
        <form onSubmit={handleSubmit} className="mt-4 space-y-3 text-xs">
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Order No</label>
            <input
              type="text"
              required
              placeholder="e.g. Order 11"
              value={orderNo}
              onChange={e => setOrderNo(e.target.value)}
              className="w-full font-mono"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Shade / Colour</label>
            <input
              type="text"
              required
              placeholder="e.g. NAVY EXTRA DARK"
              value={shade}
              onChange={e => setShade(e.target.value)}
              className="w-full uppercase"
            />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Order Qty (kg)</label>
              <input
                type="number"
                step="0.01"
                required
                value={orderQty}
                onChange={e => setOrderQty(e.target.value)}
                className="w-full"
              />
            </div>
            <div className="text-[11px] text-slate-500 self-end pb-1">
              Stock comes from the shared <b>Available stock</b> at the top of the page.
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Mins / Batch</label>
              <input
                type="number"
                value={minsPerBatch}
                onChange={e => setMinsPerBatch(e.target.value)}
                className="w-full"
              />
            </div>
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Wash Mins</label>
              <input
                type="number"
                value={washMins}
                onChange={e => setWashMins(e.target.value)}
                className="w-full"
              />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Due Date</label>
              <input
                type="date"
                required
                value={dueDate}
                onChange={e => setDueDate(e.target.value)}
                className="w-full"
              />
            </div>
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Priority</label>
              <select
                value={priority}
                onChange={e => setPriority(e.target.value)}
                className="w-full"
              >
                <option value={1}>1 (Urgent)</option>
                <option value={2}>2 (Standard)</option>
                <option value={3}>3 (Flexible)</option>
              </select>
            </div>
          </div>
          <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded font-medium shadow-xs"
            >
              {submitting ? "Saving..." : "Create Order"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

// Edit Order Modal
function EditOrderModal({ order, onClose, onSuccess, onDelete }) {
  const [orderNo, setOrderNo] = useState(order.order_no || "");
  const [shade, setShade] = useState(order.shade || "");
  const [orderQty, setOrderQty] = useState(order.order_qty || 100);
  const [minsPerBatch, setMinsPerBatch] = useState(order.mins_per_batch || 60);
  const [dueDate, setDueDate] = useState(dmyToIso(order.due_date) || addDaysIso(7)); // yyyy-mm-dd
  const [priority, setPriority] = useState(order.priority || 2);
  const [washMins, setWashMins] = useState(order.wash_mins || 30);
  const [submitting, setSubmitting] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!orderNo.trim() || !shade.trim()) return;
    try {
      setSubmitting(true);
      const res = await fetch(`/api/vessel-planning/order/${order.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          order_no: orderNo,
          shade,
          order_qty: Number(orderQty),
          mins_per_batch: Number(minsPerBatch),
          due_date: dueDate, // yyyy-mm-dd from the date picker; server stores dd/mm/yyyy
          priority: Number(priority),
          wash_mins: Number(washMins)
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      onSuccess(`✓ ${orderNo} updated — schedule reorganised`);
    } catch (err) {
      showError("Failed to update order: " + err.message);
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async () => {
    if (!(await askConfirm(`Are you sure you want to delete ${order.order_no}? Its batches are removed and the schedule is reorganised.`))) return;
    try {
      setDeleting(true);
      const res = await fetch(`/api/vessel-planning/order/${order.id}`, {
        method: "DELETE"
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      onDelete(`${order.order_no} deleted — schedule reorganised`);
    } catch (err) {
      showError("Failed to delete order: " + err.message);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-md w-full p-5">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <div>
            <h3 className="font-bold text-sm text-slate-800">Edit Customer Order</h3>
            <span className="text-[11px] text-slate-400 font-mono">ID: #{order.id} • {order.order_no}</span>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600 text-lg leading-none">&times;</button>
        </div>
        <form onSubmit={handleSubmit} className="mt-4 space-y-3 text-xs">
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Order No</label>
            <input
              type="text"
              required
              value={orderNo}
              onChange={e => setOrderNo(e.target.value)}
              className="w-full font-mono"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Shade / Colour</label>
            <input
              type="text"
              required
              value={shade}
              onChange={e => setShade(e.target.value)}
              className="w-full uppercase"
            />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Order Qty (kg)</label>
              <input
                type="number"
                step="0.01"
                required
                value={orderQty}
                onChange={e => setOrderQty(e.target.value)}
                className="w-full"
              />
            </div>
            <div className="text-[11px] text-slate-500 self-end pb-1">
              Stock comes from the shared <b>Available stock</b> at the top of the page.
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Mins / Batch</label>
              <input
                type="number"
                value={minsPerBatch}
                onChange={e => setMinsPerBatch(e.target.value)}
                className="w-full"
              />
            </div>
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Wash Mins</label>
              <input
                type="number"
                value={washMins}
                onChange={e => setWashMins(e.target.value)}
                className="w-full"
              />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Due Date</label>
              <input
                type="date"
                required
                value={dueDate}
                onChange={e => setDueDate(e.target.value)}
                className="w-full"
              />
            </div>
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Priority</label>
              <select
                value={priority}
                onChange={e => setPriority(e.target.value)}
                className="w-full"
              >
                <option value={1}>1 (Urgent)</option>
                <option value={2}>2 (Standard)</option>
                <option value={3}>3 (Flexible)</option>
              </select>
            </div>
          </div>
          <div className="flex items-center justify-between pt-3 border-t border-slate-100">
            <button
              type="button"
              onClick={handleDelete}
              disabled={deleting}
              className="px-3 py-1.5 border border-red-200 text-red-600 rounded hover:bg-red-50 text-xs font-medium cursor-pointer"
            >
              {deleting ? "Deleting..." : "Delete Order"}
            </button>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded font-medium shadow-xs"
              >
                {submitting ? "Saving..." : "Save Changes"}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}

// Add Vessel Modal
function AddVesselModal({ onClose, onSuccess }) {
  const [code, setCode] = useState("");
  const [minCap, setMinCap] = useState(0);
  const [maxCap, setMaxCap] = useState(500);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!code.trim()) return;
    try {
      setSubmitting(true);
      const res = await fetch("/api/vessel-planning/vessel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code,
          min_cap: Number(minCap),
          max_cap: Number(maxCap)
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      const okBody = await res.json().catch(() => ({}));
      onSuccess(okBody.message);
    } catch (err) {
      showError("Failed to create vessel: " + err.message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-sm w-full p-5">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <h3 className="font-bold text-sm text-slate-800">Add Production Vessel</h3>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">&times;</button>
        </div>
        <form onSubmit={handleSubmit} className="mt-4 space-y-3 text-xs">
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Vessel No / Code</label>
            <input
              type="text"
              required
              placeholder="e.g. B14"
              value={code}
              onChange={e => setCode(e.target.value)}
              className="w-full uppercase font-mono"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Min Capacity (kg)</label>
            <input
              type="number"
              value={minCap}
              onChange={e => setMinCap(e.target.value)}
              className="w-full"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Max Capacity (kg)</label>
            <input
              type="number"
              required
              value={maxCap}
              onChange={e => setMaxCap(e.target.value)}
              className="w-full"
            />
          </div>
          <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded font-medium shadow-xs"
            >
              {submitting ? "Saving..." : "Add Vessel"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

// Edit Vessel Modal
function EditVesselModal({ vessel, onClose, onSuccess, onDelete }) {
  const [code, setCode] = useState(vessel.code || "");
  const [minCap, setMinCap] = useState(vessel.min_cap !== undefined ? vessel.min_cap : 0);
  const [maxCap, setMaxCap] = useState(vessel.max_cap || 500);
  const [submitting, setSubmitting] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!code.trim()) return;
    try {
      setSubmitting(true);
      const res = await fetch(`/api/vessel-planning/vessel/${vessel.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code,
          min_cap: Number(minCap),
          max_cap: Number(maxCap)
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      onSuccess(`✓ Vessel ${code} updated successfully!`);
    } catch (err) {
      showError("Failed to update vessel: " + err.message);
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async () => {
    if (!(await askConfirm(`Are you sure you want to delete vessel ${vessel.code}?`))) return;
    try {
      setDeleting(true);
      const res = await fetch(`/api/vessel-planning/vessel/${vessel.id}`, {
        method: "DELETE"
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      onDelete(`Vessel ${vessel.code} deleted successfully.`);
    } catch (err) {
      showError("Failed to delete vessel: " + err.message);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-sm w-full p-5">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <div>
            <h3 className="font-bold text-sm text-slate-800">Edit Production Vessel</h3>
            <span className="text-[11px] text-slate-400 font-mono">ID: #{vessel.id} • {vessel.code}</span>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600 text-lg leading-none">&times;</button>
        </div>
        <form onSubmit={handleSubmit} className="mt-4 space-y-3 text-xs">
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Vessel No / Code</label>
            <input
              type="text"
              required
              value={code}
              onChange={e => setCode(e.target.value)}
              className="w-full uppercase font-mono"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Min Capacity (kg) - Modifiable</label>
            <input
              type="number"
              min="0"
              value={minCap}
              onChange={e => setMinCap(e.target.value)}
              className="w-full"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Max Capacity (kg)</label>
            <input
              type="number"
              min="1"
              required
              value={maxCap}
              onChange={e => setMaxCap(e.target.value)}
              className="w-full"
            />
          </div>
          <div className="flex items-center justify-between pt-3 border-t border-slate-100">
            <button
              type="button"
              onClick={handleDelete}
              disabled={deleting}
              className="px-3 py-1.5 border border-red-200 text-red-600 rounded hover:bg-red-50 text-xs font-medium cursor-pointer"
            >
              {deleting ? "Deleting..." : "Delete Vessel"}
            </button>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded font-medium shadow-xs"
              >
                {submitting ? "Saving..." : "Save Changes"}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}

// Add Downtime Modal
function AddDowntimeModal({ vessels, defaultStart, onClose, onSuccess }) {
  const [vessel, setVessel] = useState("");
  const initialStart = parseLocal(defaultStart) || new Date();
  const [startTime, setStartTime] = useState(() => toLocalInput(initialStart));
  const [endTime, setEndTime] = useState(() => toLocalInput(new Date(initialStart.getTime() + 4 * 3600000)));
  const [reason, setReason] = useState("Preventive Maintenance");
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    try {
      setSubmitting(true);
      const res = await fetch("/api/vessel-planning/downtime", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          vessel,
          start_time: startTime,
          end_time: endTime,
          reason
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      const okBody = await res.json().catch(() => ({}));
      onSuccess(okBody.message);
    } catch (err) {
      showError("Failed to add downtime: " + err.message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-sm w-full p-5">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <h3 className="font-bold text-sm text-slate-800">Add Breakdown / Downtime</h3>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">&times;</button>
        </div>
        <form onSubmit={handleSubmit} className="mt-4 space-y-3 text-xs">
          <div>
            <label className="block text-slate-500 font-semibold mb-1">
              Vessel (Leave blank for factory-wide)
            </label>
            <select
              value={vessel}
              onChange={e => setVessel(e.target.value)}
              className="w-full"
            >
              <option value="">-- All Vessels (Factory Holiday) --</option>
              {vessels.map(v => (
                <option key={v.code} value={v.code}>{v.code}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Start Time</label>
            <input
              type="datetime-local"
              step="600"
              required
              value={startTime}
              onChange={e => setStartTime(e.target.value)}
              className="w-full font-mono"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">End Time</label>
            <input
              type="datetime-local"
              step="600"
              required
              min={startTime}
              value={endTime}
              onChange={e => setEndTime(e.target.value)}
              className="w-full font-mono"
            />
          </div>
          <div>
            <label className="block text-slate-500 font-semibold mb-1">Reason</label>
            <input
              type="text"
              value={reason}
              onChange={e => setReason(e.target.value)}
              className="w-full"
            />
          </div>
          <div className="flex justify-end gap-2 pt-3 border-t border-slate-100">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded font-medium shadow-xs"
            >
              {submitting ? "Saving..." : "Add Downtime"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

// Batch Details & Move Modal
function BatchDetailModal({ batch, vessels, planStart, execution, onTrack, trackBusy, onClose, onMoveSuccess }) {
  const [targetVessel, setTargetVessel] = useState(batch.vessel);
  // Pick a real date & time; converted to minutes from the plan's day 0 for the server
  const [startAt, setStartAt] = useState(batch.start_iso || "");
  const [moving, setMoving] = useState(false);
  const gcalUrl = googleCalendarUrl(batch);

  const handleMove = async () => {
    const day0 = parseLocal(planStart);
    const picked = parseLocal(startAt);
    if (!day0 || !picked) { showError("Pick a valid start date and time"); return; }
    const startMin = Math.round((picked.getTime() - day0.getTime()) / 60000);
    if (startMin < 0) { showError("The start time can't be before the plan starts (" + fmtDateTime(day0) + ")"); return; }
    try {
      setMoving(true);
      const res = await fetch("/api/vessel-planning/move-batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          batch_id: batch.id,
          target_vessel: targetVessel,
          target_start_min: startMin
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      const okBody = await res.json().catch(() => ({}));
      onMoveSuccess(okBody.message);
    } catch (err) {
      showError("Failed to move batch: " + err.message);
    } finally {
      setMoving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-md w-full p-5 text-xs">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <div>
            <h3 className="font-bold text-sm text-slate-800">Batch Details: #{batch.batch_no}</h3>
            <span className="text-[11px] text-slate-500">{batch.order}</span>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">&times;</button>
        </div>

        <div className="mt-3 grid grid-cols-2 gap-3 p-3 bg-slate-50 rounded border border-slate-100">
          <div>
            <span className="text-slate-400 block text-[10px]">Shade</span>
            <span className="font-semibold text-slate-800">{batch.shade}</span>
          </div>
          <div>
            <span className="text-slate-400 block text-[10px]">Weight</span>
            <span className="font-semibold text-slate-800">{batch.batch_kg} kg</span>
          </div>
          <div>
            <span className="text-slate-400 block text-[10px]">Vessel Fill</span>
            <span className="font-semibold text-slate-800">{batch.fill_pct}%</span>
          </div>
          <div>
            <span className="text-slate-400 block text-[10px]">Current Plan</span>
            <span className="font-semibold text-slate-800">{batch.plan}</span>
          </div>
          <div>
            <span className="text-slate-400 block text-[10px]">Start Time</span>
            <span className="font-mono text-slate-800">{batch.start}</span>
          </div>
          <div>
            <span className="text-slate-400 block text-[10px]">End Time</span>
            <span className="font-mono text-slate-800">{batch.end}</span>
          </div>
        </div>

        {gcalUrl && (
          <a
            href={gcalUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-3 inline-flex items-center gap-1.5 px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-700 font-medium"
            title="Opens Google Calendar with this batch filled in — click Save there"
          >
            📅 Add to Google Calendar
          </a>
        )}

        {onTrack && <ExecutionPanel batch={batch} execution={execution} onAction={onTrack} busy={trackBusy} />}

        {!batch.is_fixed && (
          <div className="mt-4 pt-3 border-t border-slate-100">
            <h4 className="font-bold text-slate-700 mb-2">Reschedule / Move Batch</h4>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-slate-500 font-semibold mb-1">Target Vessel</label>
                <select
                  value={targetVessel}
                  onChange={e => setTargetVessel(e.target.value)}
                  className="w-full"
                >
                  {vessels.map(v => (
                    <option key={v.code} value={v.code}>{v.code}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-slate-500 font-semibold mb-1">Start date &amp; time</label>
                <input
                  type="datetime-local"
                  step="600"
                  min={planStart}
                  value={startAt}
                  onChange={e => setStartAt(e.target.value)}
                  className="w-full"
                />
              </div>
            </div>
            <div className="flex justify-end gap-2 mt-4">
              <button
                type="button"
                onClick={onClose}
                className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600"
              >
                Close
              </button>
              <button
                type="button"
                onClick={handleMove}
                disabled={moving}
                className="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded font-medium shadow-xs"
              >
                {moving ? "Moving..." : "Save Move"}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

// Render root
const rootElement = document.getElementById("root");
if (rootElement) {
  const root = ReactDOM.createRoot(rootElement);
  root.render(<App />);
}


// Batch Edit Modal (Full CRUD like Vessels and Orders)
function EditBatchModal({ batch, vessels, orders, planStart, execution, onTrack, trackBusy, onClose, onSuccess, onDelete }) {
  const [order, setOrder] = useState(batch.order || "");
  const [shade, setShade] = useState(batch.shade || "");
  const [vessel, setVessel] = useState(batch.vessel || "");
  const [batchNo, setBatchNo] = useState(batch.batch_no || 1);
  const [batchKg, setBatchKg] = useState(batch.batch_kg || 100);
  // Real date & time picker; converted to minutes from the plan's day 0 when saving
  const [startAt, setStartAt] = useState(batch.start_iso || "");
  const [durMin, setDurMin] = useState(batch.duration_minutes || 60);
  const [washBefore, setWashBefore] = useState(batch.wash_before || "-");
  const [isFixed, setIsFixed] = useState(Boolean(batch.is_fixed));
  const [submitting, setSubmitting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const gcalUrl = googleCalendarUrl(batch);
  const startDate = parseLocal(startAt);
  const endLabel = startDate ? fmtDateTime(new Date(startDate.getTime() + Number(durMin || 0) * 60000)) : "-";

  const handleOrderChange = (newOrder) => {
    setOrder(newOrder);
    const ordObj = (orders || []).find(o => String(o.order_no) === String(newOrder));
    if (ordObj && ordObj.shade) {
      setShade(ordObj.shade);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    const day0 = parseLocal(planStart);
    if (!day0 || !startDate) { showError("Pick a valid start date and time"); return; }
    const startMin = Math.round((startDate.getTime() - day0.getTime()) / 60000);
    if (startMin < 0) { showError("The start can't be before the plan starts (" + fmtDateTime(day0) + ")"); return; }
    try {
      setSubmitting(true);
      const res = await fetch(`/api/vessel-planning/batch/${batch.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          order: order.trim(),
          shade: shade.trim(),
          vessel: vessel.trim(),
          batch_no: Number(batchNo),
          batch_kg: Number(batchKg),
          start_minutes: startMin,
          duration_minutes: Number(durMin),
          wash_before: washBefore,
          is_fixed: Boolean(isFixed)
        })
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      const okBody = await res.json().catch(() => ({}));
      onSuccess(okBody.message || `Batch #${batchNo} updated successfully!`);
    } catch (err) {
      showError("Error updating batch: " + err.message);
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async () => {
    if (!(await askConfirm(`Delete batch #${batch.batch_no} of ${batch.order}?`))) return;
    try {
      setDeleting(true);
      const res = await fetch(`/api/vessel-planning/batch/${batch.id}`, {
        method: "DELETE"
      });
      if (!res.ok) throw new Error(await apiError(res, "Request rejected"));
      const okBody = await res.json().catch(() => ({}));
      onDelete(okBody.message || `Batch #${batch.batch_no} deleted.`);
    } catch (err) {
      showError("Error deleting batch: " + err.message);
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-xs flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-xl border border-slate-200 max-w-lg w-full p-5 text-xs">
        <div className="flex items-center justify-between pb-3 border-b border-slate-100">
          <div>
            <h3 className="font-bold text-sm text-slate-800">Edit Batch #{batch.batch_no}</h3>
            <span className="text-[11px] text-slate-400 font-mono">ID: #{batch.id} • {batch.order}</span>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600 text-base">&times;</button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Order</label>
              <select
                required
                value={order}
                onChange={e => handleOrderChange(e.target.value)}
                className="w-full font-bold"
              >
                {(orders || []).map(o => (
                  <option key={o.id} value={o.order_no}>{o.order_no} — {o.shade}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Batch Number</label>
              <input
                type="number"
                min="1"
                required
                value={batchNo}
                onChange={e => setBatchNo(e.target.value)}
                className="w-full"
              />
            </div>
          </div>

          <div>
            <label className="block text-slate-500 font-semibold mb-1">Shade / Color</label>
            <input
              type="text"
              required
              value={shade}
              onChange={e => setShade(e.target.value)}
              className="w-full uppercase"
            />
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Assigned Vessel</label>
              <select
                value={vessel}
                onChange={e => setVessel(e.target.value)}
                className="w-full font-medium"
              >
                {vessels.map(v => (
                  <option key={v.code} value={v.code}>{v.code} (Cap: {v.min_cap} - {v.max_cap} kg)</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Batch Weight (kg)</label>
              <input
                type="number"
                min="1"
                step="0.1"
                required
                value={batchKg}
                onChange={e => setBatchKg(e.target.value)}
                className="w-full font-semibold"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Start date &amp; time</label>
              <input
                type="datetime-local"
                step="600"
                min={planStart}
                required
                value={startAt}
                onChange={e => setStartAt(e.target.value)}
                className="w-full font-mono"
              />
            </div>
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Duration (minutes)</label>
              <input
                type="number"
                min="10"
                step="10"
                required
                value={durMin}
                onChange={e => setDurMin(e.target.value)}
                className="w-full font-mono"
              />
              <span className="text-[10px] text-slate-400">Ends {endLabel}</span>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-slate-500 font-semibold mb-1">Wash Time Before</label>
              <select
                value={washBefore}
                onChange={e => setWashBefore(e.target.value)}
                className="w-full"
              >
                <option value="-">- (No wash)</option>
                <option value="15 min">15 min</option>
                <option value="30 min">30 min</option>
                <option value="45 min">45 min</option>
              </select>
            </div>
            <div className="flex items-center pt-5">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={isFixed}
                  onChange={e => setIsFixed(e.target.checked)}
                  className="rounded text-blue-600 focus:ring-blue-500"
                />
                <span className="font-semibold text-slate-700">Lock / Fix Batch (Locked Plan)</span>
              </label>
            </div>
          </div>

          {gcalUrl && (
            <a
              href={gcalUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-700 font-medium"
              title="Opens Google Calendar with this batch filled in — click Save there"
            >
              📅 Add to Google Calendar
            </a>
          )}

          {onTrack && <ExecutionPanel batch={batch} execution={execution} onAction={onTrack} busy={trackBusy} />}

          <div className="flex items-center justify-between pt-4 border-t border-slate-100 mt-4">
            <button
              type="button"
              onClick={handleDelete}
              disabled={deleting}
              className="px-3 py-1.5 text-xs font-semibold text-rose-600 hover:text-rose-800 bg-rose-50 hover:bg-rose-100 border border-rose-200 rounded transition-colors"
            >
              {deleting ? "Deleting..." : "Delete Batch"}
            </button>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="px-3 py-1.5 border border-slate-300 rounded hover:bg-slate-50 text-slate-600 font-medium"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded font-semibold shadow-xs transition-colors"
              >
                {submitting ? "Saving..." : "Save Changes"}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
