(function () {
  "use strict";

  var selectedJobId = null;
  var stream = null;
  var nextLogSeq = 0;

  function byId(id) {
    return document.getElementById(id);
  }

  function statusBadge(status) {
    return '<span class="status">' + escapeHtml(status || "") + "</span>";
  }

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function api(path, options) {
    var response = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, options || {}));
    var isJson = (response.headers.get("content-type") || "").includes("application/json");
    var body = isJson ? await response.json() : {};
    if (!response.ok) {
      var message = body.error || ("HTTP " + response.status);
      throw new Error(message);
    }
    return body;
  }

  function renderJobs(items) {
    var body = byId("jobs-body");
    body.innerHTML = "";
    if (!items.length) {
      body.innerHTML = '<tr><td colspan="6">No jobs</td></tr>';
      return;
    }
    items.forEach(function (job) {
      var tr = document.createElement("tr");
      tr.innerHTML =
        "<td><button class=\"secondary\" data-job-id=\"" + escapeHtml(job.job_id) + "\">" + escapeHtml(job.job_id.slice(0, 8)) + "</button></td>" +
        "<td>" + statusBadge(job.status) + "</td>" +
        "<td>" + escapeHtml(job.target_branch) + "</td>" +
        "<td>" + escapeHtml(job.assigned_server || "-") + "</td>" +
        "<td>" + escapeHtml(job.project_path) + "</td>" +
        "<td>" + escapeHtml(job.created_at) + "</td>";
      body.appendChild(tr);
    });

    body.querySelectorAll("button[data-job-id]").forEach(function (button) {
      button.addEventListener("click", function () {
        openJob(button.getAttribute("data-job-id"));
      });
    });
  }

  async function refreshJobs() {
    var branch = byId("filter-branch").value.trim();
    var status = byId("filter-status").value.trim();
    var params = new URLSearchParams();
    if (branch) params.set("branch", branch);
    if (status) params.set("status", status);
    var result = await api("/api/v1/jobs?" + params.toString(), { method: "GET", headers: {} });
    renderJobs(result.items || []);
  }

  function renderMeta(job) {
    var meta = byId("job-meta");
    var rows = [
      ["Job", job.job_id],
      ["Status", job.status],
      ["Branch", job.target_branch],
      ["Requested server", job.requested_server],
      ["Assigned server", job.assigned_server || "-"],
      ["Assigned slot", job.assigned_slot_id || "-"],
      ["Provider", job.provider],
      ["Project path", job.project_path],
      ["MR IID", job.mr_iid],
      ["Created", job.created_at]
    ];
    meta.innerHTML = rows
      .map(function (pair) {
        return "<div class=\"meta-key\">" + escapeHtml(pair[0]) + "</div><div class=\"meta-value\">" + escapeHtml(pair[1]) + "</div>";
      })
      .join("");
  }

  function renderSteps(steps) {
    var body = byId("steps-body");
    body.innerHTML = "";
    if (!steps || !steps.length) {
      body.innerHTML = '<tr><td colspan="4">No steps yet</td></tr>';
      return;
    }
    steps.forEach(function (step) {
      var tr = document.createElement("tr");
      tr.innerHTML =
        "<td>" + escapeHtml(step.seq) + "</td>" +
        "<td>" + escapeHtml(step.name) + "</td>" +
        "<td>" + statusBadge(step.status) + "</td>" +
        "<td>" + escapeHtml(step.duration_ms == null ? "-" : step.duration_ms + " ms") + "</td>";
      body.appendChild(tr);
    });
  }

  function clearLog() {
    byId("log-view").textContent = "";
    nextLogSeq = 0;
  }

  function appendLog(line) {
    var log = byId("log-view");
    log.textContent += line;
    log.scrollTop = log.scrollHeight;
  }

  async function loadLogSnapshot(jobId) {
    var logs = await api("/api/v1/jobs/" + encodeURIComponent(jobId) + "/logs?from_seq=0&limit=1000", { method: "GET", headers: {} });
    (logs.items || []).forEach(function (chunk) {
      appendLog("[" + chunk.stream + "] " + chunk.text + "\n");
      nextLogSeq = Math.max(nextLogSeq, Number(chunk.chunk_seq) + 1);
    });
  }

  function closeStream() {
    if (stream) {
      stream.close();
      stream = null;
    }
  }

  function startStream(jobId) {
    closeStream();
    stream = new EventSource("/api/v1/jobs/" + encodeURIComponent(jobId) + "/logs/stream?from_seq=" + nextLogSeq + "&follow=true");

    stream.addEventListener("log.chunk", function (event) {
      var payload = JSON.parse(event.data);
      appendLog("[" + payload.stream + "] " + payload.text + "\n");
      nextLogSeq = Math.max(nextLogSeq, Number(payload.chunk_seq) + 1);
    });

    stream.addEventListener("job.status", function (event) {
      var payload = JSON.parse(event.data);
      appendLog("[status] " + payload.status + "\n");
    });

    stream.addEventListener("job.event", function (event) {
      var payload = JSON.parse(event.data);
      appendLog("[event] " + payload.event_type + " " + payload.payload_json + "\n");
    });

    stream.addEventListener("job.finished", function (event) {
      var payload = JSON.parse(event.data);
      appendLog("[finished] " + payload.status + "\n");
      closeStream();
    });
  }

  async function openJob(jobId) {
    selectedJobId = jobId;
    clearLog();
    var job = await api("/api/v1/jobs/" + encodeURIComponent(jobId), { method: "GET", headers: {} });
    renderMeta(job);
    renderSteps(job.steps || []);
    await loadLogSnapshot(jobId);
    startStream(jobId);
  }

  async function startJob() {
    var message = byId("submit-msg");
    message.textContent = "";
    try {
      var result = await api("/api/v1/jobs", {
        method: "POST",
        body: JSON.stringify({
          pr_url: byId("pr-url").value.trim(),
          requested_server: byId("server").value
        })
      });
      message.textContent = "Created job " + result.job_id;
      await refreshJobs();
      await openJob(result.job_id);
    } catch (error) {
      message.textContent = String(error.message || error);
    }
  }

  async function dispatchTick() {
    var message = byId("submit-msg");
    try {
      var result = await api("/api/v1/admin/scheduler/dispatch", { method: "POST", body: "{}" });
      message.textContent = result.dispatched
        ? "Assigned " + result.assignment.job_id + " to " + result.assignment.server_name
        : "No dispatch candidate";
      await refreshJobs();
      if (selectedJobId) await openJob(selectedJobId);
    } catch (error) {
      message.textContent = String(error.message || error);
    }
  }

  async function cancelCurrentJob() {
    if (!selectedJobId) return;
    await api("/api/v1/jobs/" + encodeURIComponent(selectedJobId) + "/cancel", { method: "POST", body: "{}" });
    await openJob(selectedJobId);
    await refreshJobs();
  }

  async function retryCurrentJob() {
    if (!selectedJobId) return;
    var result = await api("/api/v1/jobs/" + encodeURIComponent(selectedJobId) + "/retry", { method: "POST", body: "{}" });
    await refreshJobs();
    await openJob(result.job_id);
  }

  byId("start-btn").addEventListener("click", function () { startJob(); });
  byId("dispatch-btn").addEventListener("click", function () { dispatchTick(); });
  byId("refresh-btn").addEventListener("click", function () { refreshJobs(); });
  byId("cancel-btn").addEventListener("click", function () { cancelCurrentJob(); });
  byId("retry-btn").addEventListener("click", function () { retryCurrentJob(); });
  byId("filter-branch").addEventListener("change", function () { refreshJobs(); });
  byId("filter-status").addEventListener("change", function () { refreshJobs(); });

  refreshJobs().catch(function (error) {
    byId("submit-msg").textContent = String(error.message || error);
  });
})();
