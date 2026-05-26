const ACTIVE_JOB_STATUSES = new Set([
  "pending",
  "resolving_channel",
  "enumerating_videos",
  "fetching_transcripts",
  "summarizing",
]);

const JOB_STATUS_LABELS = {
  pending: "等待中",
  resolving_channel: "解析频道",
  enumerating_videos: "读取视频",
  fetching_transcripts: "抓取字幕",
  summarizing: "生成整理",
  completed: "已完成",
  partial: "部分完成",
  interrupted: "已中断",
  failed: "失败",
};

const VIDEO_STATUS_LABELS = {
  pending: "等待中",
  running: "处理中",
  done: "已整理",
  transcript_done: "待整理",
  transcript_failed: "字幕失败",
  summary_failed: "整理失败",
  skipped: "已跳过",
};

const FIELD_STATUS_LABELS = {
  pending: "等待",
  running: "处理中",
  done: "完成",
  failed: "失败",
  skipped: "跳过",
};

const HANDBOOK_STATUS_LABELS = {
  not_started: "未生成",
  queued: "排队中",
  running: "生成中",
  completed: "已生成",
  failed: "失败",
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function setMessage(node, message, visible) {
  if (!node) return;
  node.textContent = message || "";
  node.hidden = !visible;
}

function isJobActive(status) {
  return ACTIVE_JOB_STATUSES.has(status);
}

function statusLabel(labels, value) {
  if (!value) return "未知";
  return labels[value] || String(value).replaceAll("_", " ");
}

function outputFileLabel(path) {
  const text = String(path || "");
  if (text.endsWith(".md")) return "MD";
  if (text.endsWith(".json")) return "JSON";
  return "RAW";
}

function renderOutputPath(path) {
  return `<span><span class="file-kind">${outputFileLabel(path)}</span><code>${escapeHtml(path)}</code></span>`;
}

function compactErrorMessage(message) {
  const text = String(message || "").replace(/\s+/g, " ").trim();
  if (!text) return "无错误详情";
  const videoMatch = text.match(/watch\?v=([A-Za-z0-9_-]+)/);
  const causeMatch = text.match(/This is most likely caused by:\s*(.*?)(?:There are two things|Ways to work around|If you are sure|$)/i);
  const cause = causeMatch?.[1]?.trim().replace(/\s*-\s*/g, " ");
  const compact = [videoMatch ? `视频 ${videoMatch[1]}` : null, cause].filter(Boolean).join("：");
  if (compact) return compact.slice(0, 240);
  return text.length > 240 ? `${text.slice(0, 240)}...` : text;
}

function hasRetryableFailures(job) {
  return (
    job.status === "failed" ||
    (job.counts?.transcript_failed ?? 0) > 0 ||
    (job.counts?.summary_failed ?? 0) > 0
  );
}

function syncJobSubmitAvailability(configured) {
  const button = document.getElementById("submit-job");
  if (!button) return;
  button.disabled = !configured;
  button.textContent = configured ? "开始提取" : "先保存 OpenAI 配置";
}

function updateOpenAISettingsUI(settings) {
  const statusChip = document.getElementById("openai-status-chip");
  const missingNode = document.getElementById("openai-missing-fields");
  const savedApiKey = document.getElementById("saved-api-key");
  const savedModel = document.getElementById("saved-model");
  const savedBaseUrl = document.getElementById("saved-base-url");
  const savedSummaryWorkers = document.getElementById("saved-summary-workers");
  const apiKeyInput = document.getElementById("openai-api-key");
  const modelInput = document.getElementById("openai-model");
  const baseUrlInput = document.getElementById("openai-base-url");
  const summaryWorkersInput = document.getElementById("summary-workers");
  const clearApiKey = document.getElementById("clear-api-key");

  if (statusChip) {
    statusChip.textContent = settings.configured ? "已就绪" : "缺少配置";
    statusChip.classList.toggle("is-ok", settings.configured);
    statusChip.classList.toggle("is-warn", !settings.configured);
  }
  if (missingNode) {
    missingNode.textContent = settings.configured
      ? "创建任务后会直接进入提取、整理和 handbook 生成。"
      : `缺少：${settings.missing_fields.join(", ")}`;
  }
  if (savedApiKey) savedApiKey.textContent = settings.masked_api_key || "未保存";
  if (savedModel) savedModel.textContent = settings.model || "未设置";
  if (savedBaseUrl) savedBaseUrl.textContent = settings.base_url || "默认 OpenAI";
  if (savedSummaryWorkers) savedSummaryWorkers.textContent = settings.summary_workers;
  if (apiKeyInput) apiKeyInput.value = "";
  if (modelInput) modelInput.value = settings.model || "";
  if (baseUrlInput) baseUrlInput.value = settings.base_url || "";
  if (summaryWorkersInput) summaryWorkersInput.value = settings.summary_workers;
  if (clearApiKey) clearApiKey.checked = false;
  syncJobSubmitAvailability(settings.configured);
}

function initConfiguredStateFromDom() {
  const statusChip = document.getElementById("openai-status-chip");
  const configured = Boolean(statusChip?.classList.contains("is-ok"));
  syncJobSubmitAvailability(configured);
}

async function loadOpenAISettings() {
  const response = await fetch("/api/settings/openai");
  if (!response.ok) {
    throw new Error("加载 OpenAI 配置失败。");
  }
  const settings = await response.json();
  updateOpenAISettingsUI(settings);
  return settings;
}

async function handleSettingsSubmit(event) {
  event.preventDefault();
  const button = document.getElementById("save-settings");
  const messageNode = document.getElementById("settings-message");
  const apiKeyInput = document.getElementById("openai-api-key");
  const modelInput = document.getElementById("openai-model");
  const baseUrlInput = document.getElementById("openai-base-url");
  const summaryWorkersInput = document.getElementById("summary-workers");
  const clearApiKey = document.getElementById("clear-api-key");

  setMessage(messageNode, "", false);
  button.disabled = true;

  const payload = {
    model: modelInput.value.trim(),
    base_url: baseUrlInput.value.trim() || null,
    summary_workers: Number(summaryWorkersInput.value),
    api_key: apiKeyInput.value,
    update_api_key: Boolean(apiKeyInput.value.trim()) || clearApiKey.checked,
    clear_api_key: clearApiKey.checked,
  };

  try {
    const response = await fetch("/api/settings/openai", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      const errorPayload = await response.json();
      throw new Error(errorPayload.detail || "保存配置失败。");
    }
    const settings = await response.json();
    updateOpenAISettingsUI(settings);
    setMessage(messageNode, "OpenAI 配置已保存。", true);
  } catch (error) {
    setMessage(messageNode, error.message || "保存配置失败。", true);
  } finally {
    button.disabled = false;
  }
}

async function handleJobCreateSubmit(event) {
  event.preventDefault();
  const messageNode = document.getElementById("form-message");
  const submitButton = document.getElementById("submit-job");
  const channelInput = document.getElementById("channel-input");
  const maxVideos = document.getElementById("max-videos");

  setMessage(messageNode, "", false);
  submitButton.disabled = true;

  const payload = {
    channel_input: channelInput.value.trim(),
  };
  if (maxVideos.value.trim()) {
    payload.max_videos = Number(maxVideos.value);
  }

  try {
    const response = await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      const errorPayload = await response.json();
      throw new Error(errorPayload.detail || "任务创建失败。");
    }
    const job = await response.json();
    window.location.href = `/jobs/${job.id}`;
  } catch (error) {
    setMessage(messageNode, error.message || "任务创建失败。", true);
    submitButton.disabled = false;
  }
}

function renderErrors(errors) {
  const list = document.getElementById("error-list");
  const summary = document.getElementById("error-summary");
  if (!list) return;
  if (summary) {
    summary.textContent = errors.length ? `${errors.length} 条记录，列表内滚动查看。` : "暂无错误记录。";
  }
  if (!errors.length) {
    list.innerHTML = '<li class="muted">暂无错误</li>';
    return;
  }
  list.innerHTML = errors
    .map(
      (error) => `
        <li class="error-item">
          <div class="error-item-header">
            <strong>${escapeHtml(error.code)}</strong>
            <span class="muted">${escapeHtml(error.created_at || "")}</span>
          </div>
          <p class="error-message">${escapeHtml(compactErrorMessage(error.message))}</p>
          <details class="error-details">
            <summary>查看完整错误</summary>
            <p>${escapeHtml(error.message)}</p>
          </details>
        </li>
      `,
    )
    .join("");
}

function renderVideoRows(videos) {
  const tbody = document.getElementById("videos-table-body");
  if (!tbody) return;
  if (!videos.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted">等待任务写入视频列表。</td></tr>';
    return;
  }
  tbody.innerHTML = videos
    .map((video) => {
      const outputs = [];
      if (video.clean_md_path) outputs.push(renderOutputPath(video.clean_md_path));
      if (video.clean_json_path) outputs.push(renderOutputPath(video.clean_json_path));
      if (!outputs.length && video.raw_path) outputs.push(renderOutputPath(video.raw_path));
      if (!outputs.length) outputs.push('<span class="muted">尚无文件</span>');
      return `
        <tr>
          <td>${video.sequence}</td>
          <td>
            <div class="output-stack">
              <strong>${escapeHtml(video.title)}</strong>
              <a class="job-link" href="${escapeHtml(video.url)}" target="_blank" rel="noreferrer">打开视频</a>
            </div>
          </td>
          <td>${escapeHtml(statusLabel(VIDEO_STATUS_LABELS, video.status))}</td>
          <td>
            <div class="output-stack">
              <span>${escapeHtml(statusLabel(FIELD_STATUS_LABELS, video.transcript_status))}</span>
              ${video.transcript_error_code ? `<span class="muted">${escapeHtml(video.transcript_error_code)}</span>` : ""}
            </div>
          </td>
          <td>
            <div class="output-stack">
              <span>${escapeHtml(statusLabel(FIELD_STATUS_LABELS, video.summary_status))}</span>
              ${video.summary_error_code ? `<span class="muted">${escapeHtml(video.summary_error_code)}</span>` : ""}
            </div>
          </td>
          <td><div class="output-stack">${outputs.join("")}</div></td>
        </tr>
      `;
    })
    .join("");
}

function updateHandbookPanel(job) {
  const statusChip = document.getElementById("handbook-status-chip");
  const buildButton = document.getElementById("build-handbook-button");
  const titleNode = document.getElementById("handbook-title");
  const categoryCount = document.getElementById("handbook-category-count");
  const entryCount = document.getElementById("handbook-entry-count");
  const sourceCount = document.getElementById("handbook-source-count");
  const lastRun = document.getElementById("handbook-last-run");
  const errorNode = document.getElementById("handbook-error");
  const outputDir = document.getElementById("handbook-output-dir");
  const guidePath = document.getElementById("handbook-guide-path");
  const indexPath = document.getElementById("handbook-index-path");
  const entrySkillPath = document.getElementById("handbook-entry-skill-path");
  const manifestPath = document.getElementById("handbook-manifest-path");
  if (!statusChip || !buildButton) return;

  const handbook = job.handbook || {};
  statusChip.textContent = statusLabel(HANDBOOK_STATUS_LABELS, handbook.status || "not_started");
  statusChip.dataset.status = handbook.status || "not_started";
  if (titleNode) titleNode.textContent = handbook.book_title || "尚未生成";
  if (categoryCount) categoryCount.textContent = handbook.category_count ?? 0;
  if (entryCount) entryCount.textContent = handbook.entry_count ?? 0;
  if (sourceCount) sourceCount.textContent = handbook.source_videos ?? 0;
  if (lastRun) lastRun.textContent = handbook.last_run_at || "尚未执行";
  if (errorNode) errorNode.textContent = handbook.error_message || "无";
  if (outputDir) outputDir.textContent = handbook.output_dir || "尚未生成";
  if (guidePath) guidePath.textContent = handbook.guide_path || "尚未生成";
  if (indexPath) indexPath.textContent = handbook.index_path || "尚未生成";
  if (entrySkillPath) entrySkillPath.textContent = handbook.entry_skill_path || "尚未生成";
  if (manifestPath) manifestPath.textContent = handbook.manifest_path || "尚未生成";

  const canRun =
    job.llm_configured &&
    !isJobActive(job.status) &&
    job.counts.summary_done > 0 &&
    !["queued", "running"].includes(handbook.status || "not_started");
  buildButton.disabled = !canRun;
}

function updateDetailPage(job) {
  const statusChip = document.getElementById("job-status-chip");
  const exportLink = document.getElementById("export-link");
  const resumeButton = document.getElementById("resume-job-button");
  const retryButton = document.getElementById("retry-failures-button");

  document.getElementById("job-title").textContent = job.channel_title || job.channel_input;
  document.getElementById("job-phase").textContent = statusLabel(JOB_STATUS_LABELS, job.phase);
  document.getElementById("current-video").textContent = job.current_video_title || "空闲";
  document.getElementById("job-error-message").textContent = job.error_message || "无";

  const channelLink = document.getElementById("channel-link");
  if (job.normalized_channel_url) {
    channelLink.textContent = job.normalized_channel_url;
    channelLink.href = job.normalized_channel_url;
  } else {
    channelLink.textContent = "待解析";
    channelLink.href = "#";
  }

  statusChip.textContent = statusLabel(JOB_STATUS_LABELS, job.status);
  statusChip.dataset.status = job.status;

  document.getElementById("count-total").textContent = job.counts.total_videos;
  document.getElementById("count-transcript-done").textContent = job.counts.transcript_done;
  document.getElementById("count-transcript-skipped").textContent = job.counts.transcript_skipped;
  document.getElementById("count-transcript-failed").textContent = job.counts.transcript_failed;
  document.getElementById("count-summary-done").textContent = job.counts.summary_done;
  document.getElementById("count-summary-failed").textContent = job.counts.summary_failed;

  exportLink.classList.toggle("is-disabled", !job.export_ready);
  exportLink.setAttribute("href", `/api/jobs/${job.id}/export`);
  if (!job.export_ready) {
    exportLink.setAttribute("aria-disabled", "true");
  } else {
    exportLink.removeAttribute("aria-disabled");
  }

  resumeButton.hidden = !["partial", "interrupted"].includes(job.status);
  resumeButton.disabled = !job.llm_configured;
  if (retryButton) {
    retryButton.hidden = !hasRetryableFailures(job);
    retryButton.disabled = !job.llm_configured || isJobActive(job.status);
  }

  renderErrors(job.errors);
  renderVideoRows(job.videos);
  updateHandbookPanel(job);
}

async function resumeJob(jobId) {
  const button = document.getElementById("resume-job-button");
  button.disabled = true;
  try {
    const response = await fetch(`/api/jobs/${jobId}/resume`, { method: "POST" });
    if (!response.ok) {
      const payload = await response.json();
      throw new Error(payload.detail || "恢复任务失败。");
    }
    const job = await response.json();
    updateDetailPage(job);
  } catch (error) {
    alert(error.message || "恢复任务失败。");
  } finally {
    button.disabled = false;
  }
}

async function retryFailedItems(jobId) {
  const button = document.getElementById("retry-failures-button");
  button.disabled = true;
  try {
    const response = await fetch(`/api/jobs/${jobId}/retry-failures`, { method: "POST" });
    if (!response.ok) {
      const payload = await response.json();
      throw new Error(payload.detail || "重试失败项失败。");
    }
    const job = await response.json();
    updateDetailPage(job);
  } catch (error) {
    alert(error.message || "重试失败项失败。");
  } finally {
    button.disabled = false;
  }
}

async function buildHandbook(jobId) {
  const button = document.getElementById("build-handbook-button");
  const messageNode = document.getElementById("build-handbook-message");
  setMessage(messageNode, "", false);
  button.disabled = true;
  try {
    const response = await fetch(`/api/jobs/${jobId}/build-handbook`, { method: "POST" });
    if (!response.ok) {
      const payload = await response.json();
      throw new Error(payload.detail || "Handbook 生成失败。");
    }
    const payload = await response.json();
    if (["queued", "running"].includes(payload.status)) {
      setMessage(messageNode, "Handbook 生成已开始，页面会自动刷新结果。", true);
    } else if (payload.status === "completed") {
      setMessage(messageNode, `Handbook 已生成：${payload.book_title || payload.book_slug || "patchouli-handbook"}`, true);
    } else {
      setMessage(messageNode, payload.error_message || "Handbook 状态已更新。", true);
    }
  } catch (error) {
    setMessage(messageNode, error.message || "Handbook 生成失败。", true);
  } finally {
    button.disabled = false;
  }
}

function initDetailPage() {
  const jobId = document.body.dataset.jobId;
  const resumeButton = document.getElementById("resume-job-button");
  const retryButton = document.getElementById("retry-failures-button");
  const buildHandbookButton = document.getElementById("build-handbook-button");
  if (!jobId) return;

  const poll = async () => {
    try {
      const response = await fetch(`/api/jobs/${jobId}`);
      if (!response.ok) return;
      const job = await response.json();
      updateDetailPage(job);
    } catch (_error) {
      // Ignore transient polling failures.
    }
  };

  resumeButton.addEventListener("click", async () => {
    await resumeJob(jobId);
    await poll();
  });
  if (retryButton) {
    retryButton.addEventListener("click", async () => {
      await retryFailedItems(jobId);
      await poll();
    });
  }
  if (buildHandbookButton) {
    buildHandbookButton.addEventListener("click", async () => {
      await buildHandbook(jobId);
      await poll();
    });
  }

  poll();
  const timer = window.setInterval(poll, 2000);
  window.addEventListener("beforeunload", () => {
    clearInterval(timer);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  const page = document.body.dataset.page;
  if (page === "index") {
    initConfiguredStateFromDom();
    const form = document.getElementById("job-form");
    const settingsForm = document.getElementById("settings-form");
    if (form) {
      form.addEventListener("submit", handleJobCreateSubmit);
    }
    if (settingsForm) {
      settingsForm.addEventListener("submit", handleSettingsSubmit);
    }
    loadOpenAISettings().catch(() => {
      syncJobSubmitAvailability(false);
    });
  }
  if (page === "detail") {
    initDetailPage();
  }
});
