const SAMPLE_LOGCAT = `12-20 12:15:29.801  1042  1042 I ActivityManager: Start proc 2480:com.example.shopapp/u0a152 for top-activity
12-20 12:15:30.120  2480  2480 D MainActivity: Loading user profile screen
12-20 12:15:30.245  2480  2480 E AndroidRuntime: FATAL EXCEPTION: main
12-20 12:15:30.245  2480  2480 E AndroidRuntime: Process: com.example.shopapp, PID: 2480
12-20 12:15:30.245  2480  2480 E AndroidRuntime: java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String com.example.shopapp.User.getName()' on a null object reference
12-20 12:15:30.245  2480  2480 E AndroidRuntime:     at com.example.shopapp.MainActivity.onCreate(MainActivity.java:42)
12-20 12:15:30.245  2480  2480 E AndroidRuntime:     at android.app.Activity.performCreate(Activity.java:8595)
12-20 12:15:31.010  2480  2512 E ImageLoader: java.lang.OutOfMemoryError: Failed to allocate a 16777232 byte allocation
12-20 12:15:32.500  1042  1105 E ActivityManager: ANR in com.example.shopapp (com.example.shopapp/.CheckoutActivity)
12-20 12:15:32.500  1042  1105 E ActivityManager: Reason: Input dispatching timed out (Waiting because no window has focus)
12-20 12:15:33.112  2480  2480 W FragmentManager: java.lang.IllegalStateException: Can not perform this action after onSaveInstanceState
12-20 12:15:34.004  2480  2480 E LocationHelper: java.lang.SecurityException: uid 10152 does not have android.permission.ACCESS_FINE_LOCATION.
12-20 12:15:34.450  2480  2480 E AndroidRuntime: Error reporting crash to system server`;

const MAX_UPLOAD_BYTES = 2 * 1024 * 1024;
const HISTORY_PAGE_SIZE = 5;

let lastErrors = [];
let activeSeverity = "all";

const historyState = {
  offset: 0,
  total: 0,
  totalSaved: 0,
  search: "",
  severity: "all",
  activeReportId: null,
};

async function loadHealthStatus() {
  const backendEl = document.getElementById("backend-status");
  const adbEl = document.getElementById("adb-status");
  const geminiEl = document.getElementById("gemini-status");
  const dbPathEl = document.getElementById("db-path");
  const adbMsgEl = document.getElementById("adb-message");

  try {
    const response = await fetch("/api/health");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();

    backendEl.textContent = `${data.status.toUpperCase()} (v${data.version})`;
    backendEl.className = "value ok";

    if (data.adb.available) {
      adbEl.textContent = "Available";
      adbEl.className = "value ok";
    } else {
      adbEl.textContent = "Not Found";
      adbEl.className = "value warn";
    }
    adbMsgEl.textContent = data.adb.version
      ? `${data.adb.message} (${data.adb.version})`
      : data.adb.message;

    if (data.gemini_configured) {
      geminiEl.textContent = "Configured";
      geminiEl.className = "value ok";
    } else {
      geminiEl.textContent = "Not Configured";
      geminiEl.className = "value warn";
    }

    dbPathEl.textContent = data.database_path;
    dbPathEl.className = "value";
  } catch (err) {
    backendEl.textContent = `Error (${err.message})`;
    backendEl.className = "value err";
    adbEl.textContent = "Unknown";
    adbEl.className = "value muted";
    geminiEl.textContent = "Unknown";
    geminiEl.className = "value muted";
    adbMsgEl.textContent = "Could not reach /api/health.";
  }
}

function showInputError(message) {
  const errorBox = document.getElementById("input-error");
  errorBox.textContent = message;
  errorBox.classList.remove("hidden");
}

function clearInputError() {
  const errorBox = document.getElementById("input-error");
  errorBox.textContent = "";
  errorBox.classList.add("hidden");
}

function showHistoryAlert(message, type = "error") {
  const errBox = document.getElementById("history-error");
  const okBox = document.getElementById("history-feedback");
  errBox.classList.add("hidden");
  okBox.classList.add("hidden");
  if (!message) return;

  const target = type === "success" ? okBox : errBox;
  target.textContent = message;
  target.classList.remove("hidden");
}

function formatDateTime(isoString) {
  if (!isoString) return "-";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return date.toLocaleString();
}

function updateFileUi() {
  const fileInput = document.getElementById("log-file");
  const fileInfo = document.getElementById("file-info");
  const clearFileBtn = document.getElementById("clear-file-btn");

  const file = fileInput.files[0];
  if (!file) {
    fileInfo.textContent =
      "Max file size: 2 MB (.txt plain text only). Reports save automatically without raw log contents.";
    clearFileBtn.classList.add("hidden");
    return;
  }

  const sizeKb = (file.size / 1024).toFixed(1);
  fileInfo.textContent = `Selected file: ${file.name} (${sizeKb} KB). Clicking Analyse Logs will scan this file.`;
  clearFileBtn.classList.remove("hidden");
}

function buildErrorCardElement(item, options = {}) {
  const { expandDetails = false, preferStackTrace = false } = options;

  const card = document.createElement("article");
  card.className = `error-card sev-${item.severity}`;

  const header = document.createElement("div");
  header.className = "error-card-header";

  const titleGroup = document.createElement("div");
  titleGroup.className = "error-title-group";

  const badge = document.createElement("span");
  badge.className = `sev-badge ${item.severity}`;
  badge.textContent = item.severity;

  const typeEl = document.createElement("span");
  typeEl.className = "error-type";
  typeEl.textContent = item.error_type;

  titleGroup.appendChild(badge);
  titleGroup.appendChild(typeEl);

  const metaParts = [`Line ${item.line_number}`];
  if (item.timestamp) metaParts.push(item.timestamp);
  if (item.tag) metaParts.push(item.tag);

  const metaEl = document.createElement("span");
  metaEl.className = "error-meta";
  metaEl.textContent = metaParts.join(" · ");

  header.appendChild(titleGroup);
  header.appendChild(metaEl);

  const msgEl = document.createElement("p");
  msgEl.className = "error-message";
  msgEl.textContent = item.message;

  card.appendChild(header);
  card.appendChild(msgEl);

  const detailItems = [];
  if (item.process_name) detailItems.push(`Process: ${item.process_name}`);
  if (item.exception_class) detailItems.push(`Exception: ${item.exception_class}`);
  if (item.location) detailItems.push(`Location: ${item.location}`);

  if (detailItems.length > 0) {
    const locEl = document.createElement("div");
    locEl.className = "error-location";
    for (const detailText of detailItems) {
      const chip = document.createElement("span");
      chip.className = "detail-chip";
      chip.textContent = detailText;
      locEl.appendChild(chip);
    }
    card.appendChild(locEl);
  }

  const lines = preferStackTrace
    ? Array.isArray(item.stack_trace)
      ? item.stack_trace
      : []
    : Array.isArray(item.context_lines) && item.context_lines.length > 0
      ? item.context_lines
      : Array.isArray(item.stack_trace)
        ? item.stack_trace
        : [];

  if (lines.length > 0) {
    const details = document.createElement("details");
    details.className = "context-details";
    details.open = expandDetails;

    const summary = document.createElement("summary");
    const count = lines.length;
    const label = preferStackTrace ? "Stack trace" : "Relevant log details";
    summary.textContent = `${label} (${count} ${count === 1 ? "line" : "lines"})`;

    const pre = document.createElement("pre");
    pre.className = "context-pre";
    pre.textContent = lines.join("\n");

    details.appendChild(summary);
    details.appendChild(pre);
    card.appendChild(details);
  }

  return card;
}

function renderErrorCards() {
  const listEl = document.getElementById("error-list");
  listEl.innerHTML = "";

  const filtered =
    activeSeverity === "all"
      ? lastErrors
      : lastErrors.filter((item) => item.severity === activeSeverity);

  if (filtered.length === 0) {
    const empty = document.createElement("p");
    empty.className = "note";
    empty.textContent = "No errors match the selected severity filter.";
    listEl.appendChild(empty);
    return;
  }

  const expand = filtered.length <= 5;
  for (const item of filtered) {
    listEl.appendChild(buildErrorCardElement(item, { expandDetails: expand }));
  }
}

function renderResults(data) {
  const section = document.getElementById("results-section");
  const metaEl = document.getElementById("results-meta");
  const noErrorsBanner = document.getElementById("no-errors-banner");
  const toolbar = document.getElementById("errors-toolbar");
  const pillsEl = document.getElementById("type-pills");

  const { summary, errors, source, filename, message, report_id: reportId } = data;
  lastErrors = errors || [];
  activeSeverity = "all";

  document.querySelectorAll(".filter-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.severity === "all");
  });

  const sourceLabel = source === "upload" ? `Uploaded file: ${filename || "log.txt"}` : "Pasted text";
  const savedLabel = reportId ? ` · Saved as Report #${reportId}` : "";
  metaEl.textContent = `${sourceLabel}${savedLabel} · ${message}`;

  document.getElementById("sum-lines").textContent = String(summary.total_lines);
  document.getElementById("sum-total").textContent = String(summary.total_errors);
  document.getElementById("sum-critical").textContent = String(summary.critical_count);
  document.getElementById("sum-high").textContent = String(summary.high_count);
  document.getElementById("sum-medium").textContent = String(summary.medium_count);

  pillsEl.innerHTML = "";

  if (!summary.has_errors) {
    noErrorsBanner.textContent = message;
    noErrorsBanner.classList.remove("hidden");
    toolbar.classList.add("hidden");
    document.getElementById("error-list").innerHTML = "";
  } else {
    noErrorsBanner.classList.add("hidden");
    toolbar.classList.remove("hidden");

    for (const [errorType, count] of Object.entries(summary.counts_by_type || {})) {
      const pill = document.createElement("span");
      pill.className = "type-pill";
      pill.textContent = `${errorType}: ${count}`;
      pillsEl.appendChild(pill);
    }

    renderErrorCards();
  }

  section.classList.remove("hidden");
  section.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function readErrorMessage(response) {
  let rawText = "";
  try {
    rawText = await response.text();
  } catch {
    return `Server returned HTTP ${response.status} ${response.statusText || ""}`.trim();
  }

  if (!rawText) {
    return `Server returned HTTP ${response.status} ${response.statusText || ""}`.trim();
  }

  try {
    const parsed = JSON.parse(rawText);
    if (typeof parsed.detail === "string" && parsed.detail.trim()) {
      return parsed.detail;
    }
    if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
      return parsed.detail.map((item) => item.msg || JSON.stringify(item)).join("; ");
    }
    if (typeof parsed.message === "string" && parsed.message.trim()) {
      return parsed.message;
    }
  } catch {
    // Non-JSON response body (for example, a plain-text 500 error from the server).
  }

  const snippet = rawText.replace(/\s+/g, " ").trim().slice(0, 180);
  return `Server returned HTTP ${response.status}: ${snippet}`;
}

async function isBackendReachable() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 3000);
  try {
    const res = await fetch("/api/health", { cache: "no-store", signal: controller.signal });
    return res.ok;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

async function formatRequestError(err, isUpload) {
  if (err && err.name === "TypeError") {
    const reachable = await isBackendReachable();
    if (!reachable) {
      return (
        "Cannot reach the FastAPI backend. Make sure `uvicorn app.main:app --reload` " +
        "is running from your .venv and open http://127.0.0.1:8000 in the browser."
      );
    }
    if (isUpload) {
      return (
        "The file upload failed before the server responded. Please re-select the .txt file " +
        "(make sure it is saved locally and not still syncing or locked), then try again. " +
        "If it happens again, check the uvicorn terminal for errors."
      );
    }
    return "The request failed before the server responded. Please refresh the page and try again.";
  }

  return (err && err.message) || "Failed to analyse logs.";
}

async function readSelectedFileAsBlob(file) {
  try {
    const buffer = await file.arrayBuffer();
    if (buffer.byteLength === 0) {
      throw new Error("The selected .txt file is empty.");
    }
    if (buffer.byteLength > MAX_UPLOAD_BYTES) {
      throw new Error("Uploaded file exceeds the 2 MB limit.");
    }
    return new Blob([buffer], { type: "text/plain" });
  } catch (err) {
    if (
      err instanceof Error &&
      (err.message.includes("empty") || err.message.includes("2 MB limit"))
    ) {
      throw err;
    }
    throw new Error(
      "Could not read the selected file from your computer. It may have been edited, moved, " +
        "deleted, locked, or still syncing (e.g. OneDrive). Please re-select the .txt file and try again."
    );
  }
}

async function analyseLogs() {
  clearInputError();

  const analyseBtn = document.getElementById("analyse-btn");
  const logInput = document.getElementById("log-input");
  const fileInput = document.getElementById("log-file");
  const selectedFile = fileInput.files[0];
  const isUpload = Boolean(selectedFile);

  analyseBtn.disabled = true;
  analyseBtn.textContent = "Analysing...";

  try {
    let response;

    if (selectedFile) {
      if (!selectedFile.name.toLowerCase().endsWith(".txt")) {
        throw new Error("Only .txt logcat files are supported.");
      }
      if (selectedFile.size > MAX_UPLOAD_BYTES) {
        throw new Error("Uploaded file exceeds the 2 MB limit.");
      }

      const fileBlob = await readSelectedFileAsBlob(selectedFile);
      const formData = new FormData();
      formData.append("file", fileBlob, selectedFile.name);

      response = await fetch("/api/logs/upload", {
        method: "POST",
        body: formData,
      });
    } else {
      const logText = logInput.value;
      if (!logText.trim()) {
        throw new Error("Please paste logcat logs or upload a .txt file first.");
      }

      response = await fetch("/api/logs/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ log_text: logText }),
      });
    }

    if (!response.ok) {
      throw new Error(await readErrorMessage(response));
    }

    let payload;
    try {
      payload = await response.json();
    } catch {
      throw new Error("Server returned an unexpected non-JSON response. Check the uvicorn terminal.");
    }

    renderResults(payload);
    historyState.offset = 0;
    await loadReportHistory();
  } catch (err) {
    const friendlyMessage = await formatRequestError(err, isUpload);
    showInputError(friendlyMessage);
  } finally {
    analyseBtn.disabled = false;
    analyseBtn.textContent = "Analyse Logs";
  }
}

async function loadReportHistory() {
  const totalBadge = document.getElementById("history-total-badge");
  const emptyEl = document.getElementById("history-empty");
  const tableWrap = document.getElementById("history-table-wrap");
  const tbody = document.getElementById("history-tbody");
  const paginationBar = document.getElementById("history-pagination");
  const pageInfo = document.getElementById("history-page-info");
  const pageLabel = document.getElementById("history-page-label");
  const prevBtn = document.getElementById("history-prev-btn");
  const nextBtn = document.getElementById("history-next-btn");

  const params = new URLSearchParams({
    limit: String(HISTORY_PAGE_SIZE),
    offset: String(historyState.offset),
    severity: historyState.severity,
  });
  if (historyState.search.trim()) {
    params.set("search", historyState.search.trim());
  }

  try {
    const response = await fetch(`/api/reports?${params.toString()}`, { cache: "no-store" });
    if (!response.ok) {
      throw new Error(await readErrorMessage(response));
    }
    const data = await response.json();

    historyState.total = data.total;
    historyState.totalSaved = data.total_saved;

    totalBadge.textContent = `${data.total_saved} saved`;
    tbody.innerHTML = "";

    // If deleting the last item on a page left offset past the end, step back one page.
    if (data.items.length === 0 && data.total > 0 && historyState.offset > 0) {
      historyState.offset = Math.max(0, historyState.offset - HISTORY_PAGE_SIZE);
      await loadReportHistory();
      return;
    }

    if (data.items.length === 0) {
      tableWrap.classList.add("hidden");
      paginationBar.classList.add("hidden");
      emptyEl.textContent =
        data.total_saved === 0
          ? "No diagnostic reports saved yet. Run an analysis above to save your first report."
          : "No saved reports match your current search or severity filter.";
      emptyEl.classList.remove("hidden");
      return;
    }

    emptyEl.classList.add("hidden");
    tableWrap.classList.remove("hidden");

    for (const item of data.items) {
      const tr = document.createElement("tr");

      const idTd = document.createElement("td");
      idTd.className = "mono";
      idTd.textContent = `#${item.id}`;

      const dateTd = document.createElement("td");
      dateTd.textContent = formatDateTime(item.created_at);

      const sourceTd = document.createElement("td");
      sourceTd.className = "source-cell";
      const srcTag = document.createElement("span");
      srcTag.className = "source-tag";
      srcTag.textContent = item.source;
      const srcText = document.createElement("span");
      srcText.textContent = item.filename || "Pasted text";
      sourceTd.appendChild(srcTag);
      sourceTd.appendChild(srcText);
      if (item.has_ai_diagnosis) {
        const aiBadge = document.createElement("span");
        aiBadge.className = "ai-badge";
        aiBadge.textContent = "AI";
        aiBadge.title = "Saved Gemini AI diagnosis available";
        sourceTd.appendChild(aiBadge);
      }

      const errorsTd = document.createElement("td");
      errorsTd.className = "mono";
      errorsTd.textContent = String(item.total_errors);

      const countsTd = document.createElement("td");
      countsTd.className = "counts-inline";
      const cSpan = document.createElement("span");
      cSpan.className = "sev-critical-text";
      cSpan.textContent = `${item.critical_count}`;
      const hSpan = document.createElement("span");
      hSpan.className = "sev-high-text";
      hSpan.textContent = `${item.high_count}`;
      const mSpan = document.createElement("span");
      mSpan.className = "sev-medium-text";
      mSpan.textContent = `${item.medium_count}`;
      countsTd.appendChild(cSpan);
      countsTd.appendChild(document.createTextNode(" / "));
      countsTd.appendChild(hSpan);
      countsTd.appendChild(document.createTextNode(" / "));
      countsTd.appendChild(mSpan);

      const actionsTd = document.createElement("td");
      const actions = document.createElement("div");
      actions.className = "action-group";

      const viewBtn = document.createElement("button");
      viewBtn.type = "button";
      viewBtn.className = "btn-secondary btn-sm";
      viewBtn.textContent = "View Details";
      viewBtn.addEventListener("click", () => openReportModal(item.id));

      const exportBtn = document.createElement("button");
      exportBtn.type = "button";
      exportBtn.className = "btn-secondary btn-sm";
      exportBtn.textContent = "Export JSON";
      exportBtn.addEventListener("click", () => exportReport(item.id));

      const deleteBtn = document.createElement("button");
      deleteBtn.type = "button";
      deleteBtn.className = "btn-danger btn-sm";
      deleteBtn.textContent = "Delete";
      deleteBtn.addEventListener("click", () => confirmAndDeleteReport(item.id));

      actions.appendChild(viewBtn);
      actions.appendChild(exportBtn);
      actions.appendChild(deleteBtn);
      actionsTd.appendChild(actions);

      tr.appendChild(idTd);
      tr.appendChild(dateTd);
      tr.appendChild(sourceTd);
      tr.appendChild(errorsTd);
      tr.appendChild(countsTd);
      tr.appendChild(actionsTd);
      tbody.appendChild(tr);
    }

    const start = historyState.offset + 1;
    const end = Math.min(historyState.offset + data.items.length, data.total);
    const totalPages = Math.max(1, Math.ceil(data.total / HISTORY_PAGE_SIZE));
    const currentPage = Math.floor(historyState.offset / HISTORY_PAGE_SIZE) + 1;

    pageInfo.textContent = `Showing ${start}–${end} of ${data.total}`;
    pageLabel.textContent = `Page ${currentPage} of ${totalPages}`;
    prevBtn.disabled = historyState.offset <= 0;
    nextBtn.disabled = historyState.offset + HISTORY_PAGE_SIZE >= data.total;
    paginationBar.classList.remove("hidden");
  } catch (err) {
    showHistoryAlert(err.message || "Could not load diagnostic report history.", "error");
  }
}

function resetAiPanel() {
  document.getElementById("ai-loading").classList.add("hidden");
  document.getElementById("ai-error").classList.add("hidden");
  document.getElementById("ai-success").classList.add("hidden");
  document.getElementById("ai-results").classList.add("hidden");
  document.getElementById("ai-diagnosis-list").innerHTML = "";
  const aiBtn = document.getElementById("modal-ai-btn");
  aiBtn.disabled = true;
  aiBtn.textContent = "Explain with AI";
}

function appendAiField(container, label, text) {
  if (!text) return;
  const p = document.createElement("p");
  p.className = "ai-field";
  const strong = document.createElement("strong");
  strong.textContent = `${label}: `;
  p.appendChild(strong);
  p.appendChild(document.createTextNode(text));
  container.appendChild(p);
}

function appendAiList(container, label, items) {
  if (!Array.isArray(items) || items.length === 0) return;
  const wrap = document.createElement("div");
  wrap.className = "ai-field";
  const strong = document.createElement("strong");
  strong.textContent = `${label}:`;
  const ul = document.createElement("ul");
  for (const item of items) {
    const li = document.createElement("li");
    li.textContent = String(item);
    ul.appendChild(li);
  }
  wrap.appendChild(strong);
  wrap.appendChild(ul);
  container.appendChild(wrap);
}

function renderAiDiagnosis(diagnosis) {
  const resultsEl = document.getElementById("ai-results");
  const metaEl = document.getElementById("ai-meta");
  const overallEl = document.getElementById("ai-overall-summary");
  const listEl = document.getElementById("ai-diagnosis-list");
  const aiBtn = document.getElementById("modal-ai-btn");

  const metaParts = [
    `Model: ${diagnosis.model}`,
    `Generated: ${formatDateTime(diagnosis.generated_at)}`,
    `Errors analysed: ${diagnosis.analyzed_error_count}`,
  ];
  if (diagnosis.redacted_items_count > 0) {
    metaParts.push(`${diagnosis.redacted_items_count} sensitive item(s) redacted`);
  }
  if (diagnosis.truncated_errors) {
    metaParts.push("capped to first 20 errors");
  }
  metaEl.textContent = metaParts.join(" · ");
  overallEl.textContent = diagnosis.overall_summary || "";
  listEl.innerHTML = "";

  for (const item of diagnosis.diagnoses || []) {
    const card = document.createElement("article");
    card.className = "ai-error-card";

    const header = document.createElement("div");
    header.className = "ai-error-header";

    const title = document.createElement("span");
    title.className = "error-type";
    title.textContent = `Error #${item.error_id}: ${item.error_type}`;

    const badges = document.createElement("div");
    badges.className = "ai-badge-group";

    const sevBadge = document.createElement("span");
    sevBadge.className = `sev-badge ${item.severity}`;
    sevBadge.textContent = `Severity: ${item.severity}`;

    const confBadge = document.createElement("span");
    confBadge.className = "conf-badge";
    confBadge.textContent = `Confidence: ${item.confidence}`;

    badges.appendChild(sevBadge);
    badges.appendChild(confBadge);
    header.appendChild(title);
    header.appendChild(badges);
    card.appendChild(header);

    appendAiField(card, "Plain-English Explanation", item.plain_english_explanation);
    appendAiField(card, "Likely Root Cause", item.likely_root_cause);
    appendAiField(card, "Severity Note", item.severity_explanation);
    appendAiField(card, "Confidence Note", item.confidence_explanation);
    appendAiList(card, "Suggested Code-Level Fixes", item.suggested_fixes);
    appendAiList(card, "Prevention Recommendations", item.prevention_tips);

    listEl.appendChild(card);
  }

  aiBtn.textContent = "Re-run AI Diagnosis";
  resultsEl.classList.remove("hidden");
}

async function requestAiDiagnosis() {
  const reportId = historyState.activeReportId;
  if (!reportId) return;

  const aiBtn = document.getElementById("modal-ai-btn");
  const loadingEl = document.getElementById("ai-loading");
  const errorEl = document.getElementById("ai-error");
  const successEl = document.getElementById("ai-success");

  errorEl.classList.add("hidden");
  successEl.classList.add("hidden");
  loadingEl.classList.remove("hidden");
  aiBtn.disabled = true;
  const previousLabel = aiBtn.textContent;
  aiBtn.textContent = "Diagnosing...";

  try {
    const response = await fetch(`/api/reports/${reportId}/diagnose`, {
      method: "POST",
    });

    if (!response.ok) {
      throw new Error(await readErrorMessage(response));
    }

    let payload;
    try {
      payload = await response.json();
    } catch {
      throw new Error("Server returned an unexpected non-JSON response.");
    }

    if (historyState.activeReportId !== reportId) return;

    renderAiDiagnosis(payload.diagnosis);
    successEl.textContent = payload.message || "AI diagnosis saved to SQLite.";
    successEl.classList.remove("hidden");
    await loadReportHistory();
  } catch (err) {
    if (historyState.activeReportId !== reportId) return;
    const msg =
      err && err.name === "TypeError"
        ? "Could not reach the FastAPI backend to request AI diagnosis."
        : (err && err.message) || "AI diagnosis failed.";
    errorEl.textContent = msg;
    errorEl.classList.remove("hidden");
    aiBtn.textContent = previousLabel;
  } finally {
    loadingEl.classList.add("hidden");
    aiBtn.disabled = false;
  }
}

async function openReportModal(reportId) {
  const modal = document.getElementById("report-modal");
  const titleEl = document.getElementById("modal-title");
  const metaEl = document.getElementById("modal-meta");
  const modalErr = document.getElementById("modal-error");
  const modalContent = document.getElementById("modal-content");
  const modalNoErrors = document.getElementById("modal-no-errors");
  const modalErrorList = document.getElementById("modal-error-list");
  const exportBtn = document.getElementById("modal-export-btn");
  const deleteBtn = document.getElementById("modal-delete-btn");
  const aiBtn = document.getElementById("modal-ai-btn");

  historyState.activeReportId = reportId;
  titleEl.textContent = `Report #${reportId}`;
  metaEl.textContent = "Loading saved report...";
  modalErr.classList.add("hidden");
  modalContent.classList.add("hidden");
  modalNoErrors.classList.add("hidden");
  modalErrorList.innerHTML = "";
  resetAiPanel();
  exportBtn.disabled = true;
  deleteBtn.disabled = true;
  modal.classList.remove("hidden");

  try {
    const response = await fetch(`/api/reports/${reportId}`, { cache: "no-store" });
    if (!response.ok) {
      throw new Error(await readErrorMessage(response));
    }
    const report = await response.json();

    const sourceLabel = report.filename ? `${report.source}: ${report.filename}` : report.source;
    metaEl.textContent = `${formatDateTime(report.created_at)} · ${sourceLabel}`;

    document.getElementById("modal-lines").textContent = String(report.total_lines);
    document.getElementById("modal-total").textContent = String(report.total_errors);
    document.getElementById("modal-critical").textContent = String(report.critical_count);
    document.getElementById("modal-high").textContent = String(report.high_count);
    document.getElementById("modal-medium").textContent = String(report.medium_count);
    document.getElementById("modal-summary-box").textContent = report.summary;

    if (!Array.isArray(report.errors) || report.errors.length === 0) {
      modalNoErrors.textContent = "No errors were recorded in this diagnostic report.";
      modalNoErrors.classList.remove("hidden");
      aiBtn.disabled = true;
      aiBtn.title = "No errors detected to explain with AI.";
    } else {
      aiBtn.disabled = false;
      aiBtn.title = "Send redacted error summaries to Gemini for explanation.";
      const expand = report.errors.length <= 5;
      for (const item of report.errors) {
        modalErrorList.appendChild(
          buildErrorCardElement(item, { expandDetails: expand, preferStackTrace: true })
        );
      }
    }

    if (report.ai_diagnosis) {
      renderAiDiagnosis(report.ai_diagnosis);
    }

    exportBtn.disabled = false;
    deleteBtn.disabled = false;
    modalContent.classList.remove("hidden");
  } catch (err) {
    metaEl.textContent = "Could not load report.";
    modalErr.textContent = err.message || "Failed to fetch report details.";
    modalErr.classList.remove("hidden");
  }
}

function closeReportModal() {
  document.getElementById("report-modal").classList.add("hidden");
  historyState.activeReportId = null;
}

function exportReport(reportId) {
  if (!reportId) return;
  const link = document.createElement("a");
  link.href = `/api/reports/${reportId}/export`;
  link.download = `android-app-doctor-report-${reportId}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
}

async function confirmAndDeleteReport(reportId) {
  if (!reportId) return;
  const confirmed = window.confirm(
    `Delete diagnostic report #${reportId}? This action cannot be undone.`
  );
  if (!confirmed) return;

  showHistoryAlert("");
  try {
    const response = await fetch(`/api/reports/${reportId}`, { method: "DELETE" });
    if (!response.ok) {
      throw new Error(await readErrorMessage(response));
    }
    const payload = await response.json();

    if (historyState.activeReportId === reportId) {
      closeReportModal();
    }
    showHistoryAlert(payload.message || `Report #${reportId} deleted.`, "success");
    await loadReportHistory();
  } catch (err) {
    showHistoryAlert(err.message || `Could not delete report #${reportId}.`, "error");
  }
}

document.getElementById("refresh-btn").addEventListener("click", loadHealthStatus);

document.getElementById("sample-btn").addEventListener("click", () => {
  clearInputError();
  document.getElementById("log-file").value = "";
  updateFileUi();
  document.getElementById("log-input").value = SAMPLE_LOGCAT;
});

document.getElementById("clear-btn").addEventListener("click", () => {
  clearInputError();
  document.getElementById("log-input").value = "";
  document.getElementById("log-file").value = "";
  updateFileUi();
  document.getElementById("results-section").classList.add("hidden");
  lastErrors = [];
});

document.getElementById("log-file").addEventListener("change", () => {
  clearInputError();
  updateFileUi();
});

document.getElementById("clear-file-btn").addEventListener("click", () => {
  clearInputError();
  document.getElementById("log-file").value = "";
  updateFileUi();
});

document.getElementById("analyse-btn").addEventListener("click", analyseLogs);

document.querySelectorAll(".filter-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    activeSeverity = btn.dataset.severity;
    document.querySelectorAll(".filter-btn").forEach((other) => {
      other.classList.toggle("active", other === btn);
    });
    renderErrorCards();
  });
});

document.getElementById("history-refresh-btn").addEventListener("click", () => {
  showHistoryAlert("");
  loadReportHistory();
});

function triggerHistorySearch() {
  showHistoryAlert("");
  historyState.search = document.getElementById("history-search").value;
  historyState.offset = 0;
  loadReportHistory();
}

document.getElementById("history-search-btn").addEventListener("click", triggerHistorySearch);
document.getElementById("history-search").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    triggerHistorySearch();
  }
});
document.getElementById("history-search").addEventListener("search", triggerHistorySearch);

document.getElementById("history-severity").addEventListener("change", (event) => {
  showHistoryAlert("");
  historyState.severity = event.target.value;
  historyState.offset = 0;
  loadReportHistory();
});

document.getElementById("history-prev-btn").addEventListener("click", () => {
  historyState.offset = Math.max(0, historyState.offset - HISTORY_PAGE_SIZE);
  loadReportHistory();
});

document.getElementById("history-next-btn").addEventListener("click", () => {
  if (historyState.offset + HISTORY_PAGE_SIZE < historyState.total) {
    historyState.offset += HISTORY_PAGE_SIZE;
    loadReportHistory();
  }
});

document.getElementById("modal-close-btn").addEventListener("click", closeReportModal);
document.getElementById("report-modal").addEventListener("click", (event) => {
  if (event.target.id === "report-modal") {
    closeReportModal();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !document.getElementById("report-modal").classList.contains("hidden")) {
    closeReportModal();
  }
});
document.getElementById("modal-ai-btn").addEventListener("click", requestAiDiagnosis);
document.getElementById("modal-export-btn").addEventListener("click", () => {
  exportReport(historyState.activeReportId);
});
document.getElementById("modal-delete-btn").addEventListener("click", () => {
  confirmAndDeleteReport(historyState.activeReportId);
});

loadHealthStatus();
loadReportHistory();
