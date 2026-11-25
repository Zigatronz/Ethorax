let rowsPerPage = 30;
let currentPage = 1;
let totalPages = 1;
let hasCompared = false;
let currentRows = [];
let activeArchivePath = '';
let activeLightboxPath = '';
let appSettings = {
  min_similarity_percent: 85,
  merge_error_tolerance_percent: 3,
  border_color_tolerance: 10,
  jpg_quality: 80,
  log_level: 'DEBUG',
  rows_per_page: 30,
  trash_directory: 'trash',
};

const ALL_IMAGE_ACCEPT = [
  'image/*',
  '.jpg', '.jpeg', '.jpe', '.jif', '.jfif', '.jfi', '.pjpeg', '.pjp',
  '.png', '.webp', '.avif', '.heif', '.heic', '.jxl',
  '.jp2', '.j2k', '.jpf', '.jpx', '.jpm', '.tiff', '.tif', '.bmp', '.dib',
  '.pbm', '.pgm', '.ppm', '.pnm', '.tga', '.pcx',
  '.raw', '.dng', '.cr2', '.cr3', '.crw', '.nef', '.nrw', '.arw',
  '.srf', '.sr2', '.raf', '.orf', '.rw2', '.pef',
].join(',');

const isPyWebView = () => Boolean(window.pywebview && window.pywebview.api);

async function postJson(url, body) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  return res.json();
}

const api = {
  async pickFolder() {
    if (isPyWebView()) return window.pywebview.api.pick_folder();
    return { status: 'error', path: '' };
  },
  async getTasks() {
    if (isPyWebView()) return window.pywebview.api.get_active_tasks();
    const res = await fetch('/api/tasks');
    const data = await res.json();
    return data.tasks || [];
  },
  async resolveDroppedFile(payload) {
    if (isPyWebView()) return window.pywebview.api.resolve_dropped_file(payload);
    return postJson('/api/resolve-file', payload);
  },
  async checkFolder(path) {
    if (isPyWebView()) return window.pywebview.api.check_folder(path);
    return postJson('/api/check-folder', { path });
  },
  async startIndexing() {
    if (isPyWebView()) return window.pywebview.api.start_indexing();
    return postJson('/api/start-indexing');
  },
  async stopIndexing() {
    if (isPyWebView()) return window.pywebview.api.stop_indexing();
    return postJson('/api/stop-indexing');
  },
  async fetchPage(page, limit) {
    if (isPyWebView()) return window.pywebview.api.fetch_page(page, limit);
    const res = await fetch(`/api/page?page=${page}&limit=${limit}`);
    return res.json();
  },
  async deleteImage(path) {
    if (isPyWebView()) return window.pywebview.api.action_delete_image(path);
    return postJson('/api/delete', { path });
  },
  async undoDelete(payload) {
    if (isPyWebView()) {
      return window.pywebview.api.action_undo_delete(payload.undo_token || null, payload.path || null);
    }
    return postJson('/api/undo', payload);
  },
  async getTrash() {
    if (isPyWebView()) return window.pywebview.api.get_trash();
    const res = await fetch('/api/trash');
    const data = await res.json();
    return data.items || [];
  },
  async restoreAllTrash() {
    if (isPyWebView()) return window.pywebview.api.restore_all_trash();
    return postJson('/api/trash/restore-all');
  },
  async deletePermanent(path) {
    if (isPyWebView()) return window.pywebview.api.delete_permanent(path);
    return postJson('/api/trash/delete-permanent', { path });
  },
  async deleteAllPermanent() {
    if (isPyWebView()) return window.pywebview.api.delete_all_permanent();
    return postJson('/api/trash/delete-all-permanent');
  },
  async openFolder(path) {
    if (isPyWebView()) {
      window.pywebview.api.action_open_folder(path);
      return;
    }
    openDirInspector(path);
  },
  async getImageDataUrl(path) {
    if (isPyWebView() && window.pywebview.api.get_image_data_url) {
      return window.pywebview.api.get_image_data_url(path);
    }
    return { status: 'success', data_url: `/api/image?path=${encodeURIComponent(path)}` };
  },
  async getEthoraxTheme() {
    if (isPyWebView() && window.pywebview.api.get_ethorax_theme) {
      return window.pywebview.api.get_ethorax_theme();
    }
    const res = await fetch('/api/theme');
    return res.json();
  },
  async getSettings() {
    if (isPyWebView()) return window.pywebview.api.get_settings();
    const res = await fetch('/api/settings');
    return res.json();
  },
  async updateSettings(data) {
    if (isPyWebView()) return window.pywebview.api.update_settings(data);
    return postJson('/api/settings', data);
  },
  async resetSettings() {
    if (isPyWebView()) return window.pywebview.api.reset_settings();
    return postJson('/api/settings/reset');
  },
  async pickFiles(allowMultiple = true, kind = 'image') {
    if (isPyWebView()) return window.pywebview.api.pick_files(Boolean(allowMultiple), kind);
    return [];
  },
  async getLogInfo(tailLines = 80) {
    if (isPyWebView()) return window.pywebview.api.get_log_info(tailLines);
    const res = await fetch(`/api/logs?tail=${tailLines}`);
    return res.json();
  },
  async processMerge(items) {
    if (isPyWebView()) return window.pywebview.api.process_merge(items);
    return postJson('/api/merge/process', { items });
  },
  async exportMerge(mergeId) {
    if (isPyWebView()) return window.pywebview.api.export_merge(mergeId);
    return postJson('/api/merge/export', { merge_id: mergeId });
  },
  async processBulkMerge(items) {
    if (isPyWebView()) return window.pywebview.api.process_bulk_merge(items);
    return postJson('/api/bulk-merge/process', { items });
  },
  async exportBulkMerge(bulkId, groupId = null) {
    if (isPyWebView()) return window.pywebview.api.export_bulk_merge(bulkId, groupId);
    return postJson('/api/bulk-merge/export', { bulk_id: bulkId, group_id: groupId });
  },
  async discardBulkMerge(bulkId) {
    if (isPyWebView()) return window.pywebview.api.discard_bulk_merge(bulkId);
    return postJson('/api/bulk-merge/discard', { bulk_id: bulkId });
  },
  async processTrim(items) {
    if (isPyWebView()) return window.pywebview.api.process_trim(items);
    return postJson('/api/trim/process', { items });
  },
  async keepTrim(trimId) {
    if (isPyWebView()) return window.pywebview.api.keep_trim(trimId);
    return postJson('/api/trim/keep', { trim_id: trimId });
  },
  async discardTrim(trimId) {
    if (isPyWebView()) return window.pywebview.api.discard_trim(trimId);
    return postJson('/api/trim/discard', { trim_id: trimId });
  },
  async convertToJpg(items) {
    if (isPyWebView()) return window.pywebview.api.convert_images_to_jpg(items);
    return postJson('/api/jpg/convert', { items });
  },
  async uploadTempFile(file, folder) {
    // First attempt to resolve the original file directly on disk (zero copies, zero workspace_inputs)
    const resolvedItem = await fileToNormalizedItem(file);
    if (resolvedItem && resolvedItem.path) {
      return { status: 'success', path: resolvedItem.path, name: resolvedItem.name };
    }
    if (isPyWebView()) {
      const dataUrl = await new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onerror = () => reject(new Error('Failed to read file'));
        r.onload = () => resolve(r.result);
        r.readAsDataURL(file);
      });
      return window.pywebview.api.save_temp_upload(file.name, folder || 'video', dataUrl);
    }
    const url = `/api/upload-temp?name=${encodeURIComponent(file.name)}&folder=${encodeURIComponent(folder || 'video')}`;
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    });
    return res.json();
  },
  async videoRotateLoad(path) {
    if (isPyWebView()) return window.pywebview.api.load_video_for_rotate(path);
    return postJson('/api/video/rotate/load', { path });
  },
  async videoRotateStep(videoId, direction) {
    if (isPyWebView()) return window.pywebview.api.step_video_rotate(videoId, direction);
    return postJson('/api/video/rotate/step', { video_id: videoId, direction });
  },
  async videoRotateSave(videoId) {
    if (isPyWebView()) return window.pywebview.api.save_video_rotate(videoId);
    return postJson('/api/video/rotate/save', { video_id: videoId });
  },
  async videoRotateDiscard(videoId) {
    if (isPyWebView()) return window.pywebview.api.discard_video_rotate(videoId);
    return postJson('/api/video/rotate/discard', { video_id: videoId });
  },
  async videoToMp4(paths) {
    if (isPyWebView()) return window.pywebview.api.convert_videos_to_mp4(paths);
    return postJson('/api/video/to-mp4', { paths });
  },
  async pdfToPng(items) {
    if (isPyWebView()) return window.pywebview.api.convert_pdfs_to_png(items);
    return postJson('/api/pdf/to-png', { items });
  },
  async videoCompressProbe(pathOrItem) {
    if (isPyWebView()) return window.pywebview.api.probe_video_compress(pathOrItem);
    const payload = typeof pathOrItem === 'string' ? { path: pathOrItem } : { item: pathOrItem };
    return postJson('/api/video/compress/probe', payload);
  },
  async videoCompressStart(sessionId, presetId) {
    if (isPyWebView()) return window.pywebview.api.start_video_compress(sessionId, presetId);
    return postJson('/api/video/compress/start', { session_id: sessionId, preset_id: presetId });
  },
  async videoCompressStatus(jobId) {
    if (isPyWebView()) return window.pywebview.api.get_video_compress_status(jobId);
    const res = await fetch(`/api/video/compress/status?job_id=${encodeURIComponent(jobId)}`);
    return res.json();
  },
  async videoCompressCancel(jobId) {
    if (isPyWebView()) return window.pywebview.api.cancel_video_compress(jobId);
    return postJson('/api/video/compress/cancel', { job_id: jobId });
  },
  async videoCompressAction(jobId, action) {
    if (isPyWebView()) return window.pywebview.api.finalize_video_compress(jobId, action);
    return postJson('/api/video/compress/action', { job_id: jobId, action });
  },
  async qrGenerate(text, ecc = 'M') {
    if (isPyWebView()) return window.pywebview.api.generate_qr(text, ecc);
    return postJson('/api/qr/generate', { text, ecc });
  },
  async qrCopyImage(dataUrl) {
    if (isPyWebView()) return window.pywebview.api.copy_qr_image(dataUrl);
    return postJson('/api/qr/copy', { data_url: dataUrl });
  },
  async qrDecode(item) {
    if (isPyWebView()) return window.pywebview.api.decode_qr_image(item);
    return postJson('/api/qr/decode', { item });
  },
  async runBenchmark() {
    if (isPyWebView()) return window.pywebview.api.run_benchmark();
    return postJson('/api/benchmark');
  },
  async getCacheStats() {
    if (isPyWebView()) return window.pywebview.api.get_cache_stats();
    const res = await fetch('/api/cache/stats');
    return res.json();
  },
  async flushCache() {
    if (isPyWebView()) return window.pywebview.api.flush_cache();
    return postJson('/api/cache/flush');
  },
  async notify(title, message, level = 'notify', durationMs = 5000, undoToken = '') {
    try {
      if (isPyWebView() && window.pywebview.api.notify) {
        return await window.pywebview.api.notify(
          String(title || 'MediaForge Studio'),
          String(message || ''),
          String(level || 'notify'),
          Number(durationMs || 5000),
          String(undoToken || '')
        );
      }
      return await postJson('/api/notify', {
        title: String(title || 'MediaForge Studio'),
        message: String(message || ''),
        level: String(level || 'notify'),
        duration_ms: Number(durationMs || 5000),
        undo_token: String(undoToken || ''),
      });
    } catch (_err) {
      return { status: 'error' };
    }
  },
};

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function applyEthoraxThemePayload(payload) {
  if (!payload || typeof payload !== 'object') return;
  const root = document.documentElement;
  if (root) {
    if (payload.mode) root.dataset.themeMode = String(payload.mode);
    if (payload.id) root.dataset.themeId = String(payload.id);
  }
  const cssText = typeof payload.css === 'string' ? payload.css : '';
  if (cssText) {
    const target = document.head || root;
    if (target) {
      let el = document.getElementById('ethorax-theme-override');
      if (!el) {
        el = document.createElement('style');
        el.id = 'ethorax-theme-override';
        target.appendChild(el);
      }
      el.textContent = cssText;
    }
    return;
  }
  const colors = payload.colors || {};
  if (!root || !colors || typeof colors !== 'object') return;
  const map = {
    '--bg-canvas': colors.bg_canvas,
    '--bg-sidebar': colors.bg_surface,
    '--bg-surface': colors.bg_surface,
    '--bg-card': colors.bg_card,
    '--bg-elevated': colors.bg_elevated,
    '--bg-hover': colors.bg_hover,
    '--bg-input': colors.bg_input || colors.bg_canvas,
    '--bg-well': colors.bg_canvas,
    '--bg-overlay': colors.bg_overlay || colors.bg_surface,
    '--border-hairline': colors.border,
    '--border-control': colors.border_strong || colors.border,
    '--border-subtle': colors.border_subtle || colors.border,
    '--text-primary': colors.text_primary,
    '--text-secondary': colors.text_secondary,
    '--text-muted': colors.text_muted,
    '--text-dim': colors.text_disabled || colors.text_muted,
    '--accent-cobalt': colors.primary,
    '--accent-cobalt-hover': colors.primary_hover,
    '--accent-bright': colors.accent_bright || colors.accent,
    '--accent-muted': colors.accent_muted,
    '--on-primary': colors.on_primary,
    '--accent-emerald': colors.success,
    '--accent-emerald-bg': colors.success_bg,
    '--accent-emerald-border': colors.success_border,
    '--accent-crimson': colors.error_fill || colors.error,
    '--accent-crimson-hover': colors.error_hover || colors.error,
    '--accent-crimson-fg': colors.error,
    '--accent-crimson-bg': colors.error_bg,
    '--accent-crimson-border': colors.error_border,
    '--on-danger': colors.on_error,
    '--accent-amber': colors.warning,
    '--accent-amber-bg': colors.warning_bg,
    '--accent-amber-border': colors.warning_border,
    '--accent-sky': colors.accent,
  };
  Object.entries(map).forEach(([varName, val]) => {
    if (val) root.style.setProperty(varName, String(val));
  });
}

async function syncEthoraxTheme() {
  try {
    const theme = await api.getEthoraxTheme();
    applyEthoraxThemePayload(theme);
  } catch (_err) {
    // Keep current stylesheet defaults when theme API is unavailable
  }
}

// --- Left Sidebar Tasks Manager (Supports Progress & Indeterminate Tasks, Max 4 Visible Rows + Scrollbar) ---
let backendTasks = [];
let clientTasks = [];
let nextClientTaskId = 1;

function startClientTask(title, subtitle = 'Working...', indeterminate = true, pct = 0) {
  const id = `ui_tsk_${nextClientTaskId++}`;
  clientTasks.push({
    id,
    title,
    subtitle,
    indeterminate: Boolean(indeterminate),
    pct: indeterminate ? null : pct,
  });
  renderSidebarTasks();
  return id;
}

function updateClientTask(id, { subtitle, pct, indeterminate } = {}) {
  const t = clientTasks.find((x) => x.id === id);
  if (!t) return;
  if (subtitle !== undefined) t.subtitle = subtitle;
  if (indeterminate !== undefined) t.indeterminate = Boolean(indeterminate);
  if (pct !== undefined) {
    t.pct = Math.max(0, Math.min(100, Math.round(pct)));
    t.indeterminate = false;
  }
  renderSidebarTasks();
}

function finishClientTask(id) {
  clientTasks = clientTasks.filter((x) => x.id !== id);
  renderSidebarTasks();
}

function renderSidebarTasks() {
  const listEl = document.getElementById('sidebar-task-list');
  const badgeEl = document.getElementById('sidebar-tasks-count');
  if (!listEl || !badgeEl) return;

  // Merge backend tasks + any client-side tasks not already represented by backend tasks
  const combined = [...backendTasks];
  const backendTitles = new Set(backendTasks.map((t) => t.title));
  for (const ct of clientTasks) {
    if (!backendTitles.has(ct.title)) {
      combined.push(ct);
    }
  }

  badgeEl.textContent = String(combined.length);
  badgeEl.classList.toggle('active', combined.length > 0);

  if (combined.length === 0) {
    listEl.innerHTML = '<div class="sidebar-task-empty muted">No active background tasks</div>';
    return;
  }

  listEl.innerHTML = combined
    .map((t) => {
      const hasPct = !t.indeterminate && typeof t.pct === 'number';
      const pctVal = hasPct ? Math.max(0, Math.min(100, Math.round(t.pct))) : 0;
      const pctBadge = hasPct ? `${pctVal}%` : 'ACTIVE';
      const barHtml = hasPct
        ? `<div class="task-progress-fill" style="width:${pctVal}%"></div>`
        : `<div class="task-progress-indeterminate"></div>`;
      return `
        <div class="sidebar-task-row" data-task-id="${escapeHtml(t.id)}">
          <div class="sidebar-task-top">
            <span class="sidebar-task-name" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</span>
            <span class="sidebar-task-pct mono">${pctBadge}</span>
          </div>
          <div class="sidebar-task-sub mono" title="${escapeHtml(t.subtitle || '')}">${escapeHtml(t.subtitle || 'Running...')}</div>
          <div class="task-progress-track">${barHtml}</div>
        </div>
      `;
    })
    .join('');
}

// Read first 8 KB of a File as base64 for exact disk file header verification
function readSliceBase64(file, maxBytes = 8192) {
  return new Promise((resolve) => {
    try {
      const slice = file.slice(0, Math.min(file.size || maxBytes, maxBytes));
      const reader = new FileReader();
      reader.onerror = () => resolve('');
      reader.onload = () => {
        const res = String(reader.result || '');
        const comma = res.indexOf(',');
        resolve(comma >= 0 ? res.slice(comma + 1) : res);
      };
      reader.readAsDataURL(slice);
    } catch (_e) {
      resolve('');
    }
  });
}

function readFullFileDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Failed to read file'));
    reader.onload = () => resolve(reader.result);
    reader.readAsDataURL(file);
  });
}

// Resolves dropped/selected File to its original disk path first (never re-encodes through <canvas>, never uses workspace_inputs)
async function resolveOriginalDiskFile(file) {
  const rawPath = file.path || file.pywebviewFullPath || '';
  const headB64 = await readSliceBase64(file, 8192);
  const delays = isPyWebView() ? [0, 60, 140, 240] : [0];

  for (const delayMs of delays) {
    if (delayMs > 0) {
      await new Promise((r) => setTimeout(r, delayMs));
    }
    try {
      const resolved = await api.resolveDroppedFile({
        name: file.name,
        size: file.size,
        last_modified: file.lastModified,
        path: rawPath,
        head_b64: headB64,
      });
      if (resolved && resolved.status === 'resolved' && resolved.path) {
        return {
          name: resolved.name || file.name,
          path: resolved.path,
          size: file.size,
        };
      }
    } catch (_err) {
      // Try next attempt if pywebview native drop path is still registering
    }
  }
  return null;
}

async function fileToNormalizedItem(file) {
  const diskItem = await resolveOriginalDiskFile(file);
  if (diskItem && diskItem.path) {
    return {
      name: diskItem.name,
      path: diskItem.path,
      size: file.size,
      preview: isPyWebView() ? '' : `/api/image?path=${encodeURIComponent(diskItem.path)}`,
    };
  }

  const headB64 = await readSliceBase64(file, 8192);
  // Fallback for files dragged from external web pages not stored on local disk
  const rawDataUrl = await readFullFileDataUrl(file);
  return {
    name: file.name,
    size: file.size,
    last_modified: file.lastModified,
    head_b64: headB64,
    data_url: rawDataUrl,
  };
}

function inferNotificationLevel(message) {
  const low = String(message || '').toLowerCase();
  if (
    low.includes('fail') ||
    low.includes('error') ||
    low.includes('blocked') ||
    low.includes('could not') ||
    low.includes('unable to')
  ) {
    return 'error';
  }
  if (low.includes('no pending') || low.includes('please ')) {
    return 'warning';
  }
  return 'notify';
}

function showInlineViewError(message, level = 'error') {
  const activePanel = document.querySelector('.view-panel.active');
  if (!activePanel) return;
  let banner = activePanel.querySelector('.inline-error-banner');
  if (!banner) {
    banner = document.createElement('div');
    banner.className = 'confirm-banner inline-error-banner';
    banner.style.marginBottom = '12px';
    const card = activePanel.querySelector('.panel-card, .control-card');
    if (card) {
      card.insertBefore(banner, card.firstChild);
    } else {
      activePanel.insertBefore(banner, activePanel.firstChild);
    }
  }
  const isWarn = level === 'warning';
  banner.style.borderColor = isWarn ? 'var(--accent-amber-border)' : 'var(--accent-crimson-border)';
  banner.style.background = isWarn ? 'var(--accent-amber-bg)' : 'var(--accent-crimson-bg)';
  banner.innerHTML = `
    <span class="${isWarn ? 'amber' : 'crimson'}" style="font-weight:500;">${escapeHtml(message)}</span>
    <button type="button" class="btn-icon" aria-label="Dismiss error">&times;</button>
  `;
  banner.querySelector('button').addEventListener('click', () => banner.remove());
}

function clearInlineViewErrors() {
  document.querySelectorAll('.inline-error-banner').forEach((el) => el.remove());
}

function showNoticeToast(message, durationMs = 5000, level = null, title = 'MediaForge Studio') {
  const resolvedLevel = level || inferNotificationLevel(message);
  if (resolvedLevel === 'error' || resolvedLevel === 'warning') {
    showInlineViewError(message, resolvedLevel);
  }
  api.notify(title, message, resolvedLevel, Math.max(5000, Number(durationMs || 5000)), '');
}

// --- View Switching ---
const VIEW_TITLES = {
  cleaner: 'Duplicate Cleaner',
  merge: 'Merge Image',
  'bulk-merge': 'Bulk Merge Image',
  trimmer: 'Border Trimmer',
  'to-jpg': 'To JPG (80%)',
  'video-rotator': 'Video Rotator',
  'video-mp4': 'To MP4 (Lossless)',
  'video-compress': 'Smart Video Compressor',
  'pdf-png': 'PDF to PNG',
  'qr-tools': 'QR Code',
  trash: 'Trash Manager',
  settings: 'Settings',
};

function switchView(viewName) {
  if (viewName !== 'qr-tools' && typeof stopQrCamera === 'function') {
    stopQrCamera();
  }
  document.querySelectorAll('.nav-btn').forEach((b) => {
    b.classList.toggle('active', b.getAttribute('data-view') === viewName);
  });
  document.querySelectorAll('.view-panel').forEach((p) => p.classList.remove('active'));
  const targetPanel = document.getElementById(`view-${viewName}`);
  if (targetPanel) targetPanel.classList.add('active');
  document.getElementById('topbar-view-name').textContent = VIEW_TITLES[viewName] || 'Workspace';

  if (viewName === 'trash') {
    refreshTrashView();
  } else if (viewName === 'settings') {
    loadSettingsIntoForm();
    refreshSessionLog();
  }
}

document.querySelectorAll('.nav-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    switchView(btn.getAttribute('data-view'));
  });
});

document.getElementById('btn-open-trash').addEventListener('click', () => {
  switchView('trash');
});

// --- Duplicate Cleaner & Optimizer Modal ---
const elPathInput = document.getElementById('folder-path');
const elBtnFolderBrowse = document.getElementById('btn-folder-browse');
const elBtnCheck = document.getElementById('btn-check');
const elBtnStart = document.getElementById('btn-start');
const elBtnStop = document.getElementById('btn-stop');
const elStatus = document.getElementById('status-display');
const elLatency = document.getElementById('latency-display');
const elProgressContainer = document.getElementById('progress-bar-container');
const elProgressBar = document.getElementById('progress-bar');
const elEmptyState = document.getElementById('empty-state');
const elEmptyTitle = document.getElementById('empty-title');
const elEmptySubtitle = document.getElementById('empty-subtitle');
const elResultsWrapper = document.getElementById('results-wrapper');
const elResultsList = document.getElementById('results-list');
const elCurrentPageInput = document.getElementById('current-page-input');
const elTotalPagesDisplay = document.getElementById('total-pages-display');
const elToastStack = document.getElementById('toast-stack');

window.handleBackendUpdate = function (data) {
  const payload = typeof data === 'string' ? JSON.parse(data) : data;

  if (payload.type === 'theme_refresh') {
    applyEthoraxThemePayload(payload.theme || payload);
    return;
  }

  if (payload.type === 'undo_completed') {
    const undoRes = payload.result || {};
    if (undoRes.status === 'success') {
      loadActivePage();
      refreshTrashView();
      elStatus.textContent = `Restored ${undoRes.file_name || 'file'} from Trash.`;
      showNoticeToast(`Restored ${undoRes.file_name || 'file'} from Trash`, 5000, 'notify');
    } else {
      showNoticeToast(`Restore failed: ${undoRes.message || 'Undo window expired.'}`, 5000, 'warning');
    }
    return;
  }

  if (payload.type === 'tasks_snapshot') {
    backendTasks = Array.isArray(payload.tasks) ? payload.tasks : [];
    renderSidebarTasks();
    return;
  }

  if (payload.type === 'video_compress_progress') {
    if (typeof handleVideoCompressProgressEvent === 'function') {
      handleVideoCompressProgressEvent(payload);
    }
    return;
  }

  if (payload.type === 'video_compress_done') {
    if (typeof handleVideoCompressDoneEvent === 'function') {
      handleVideoCompressDoneEvent(payload);
    }
    return;
  }

  if (payload.type === 'bulk_merge_progress') {
    const progWrap = document.getElementById('bulk-progress-container');
    const progLabel = document.getElementById('bulk-progress-label');
    const progPct = document.getElementById('bulk-progress-pct');
    const progBar = document.getElementById('bulk-progress-bar');
    if (progWrap && progLabel && progPct && progBar) {
      progWrap.style.display = 'flex';
      const pct = Math.max(0, Math.min(100, Math.round(payload.pct || 0)));
      progLabel.textContent = payload.msg || 'Solving puzzle seams...';
      progPct.textContent = `${pct}%`;
      progBar.style.width = `${pct}%`;
    }
    return;
  }

  if (payload.type === 'progress') {
    const pct = payload.total > 0 ? (payload.current / payload.total) * 100 : 0;
    elProgressContainer.style.display = 'block';
    elProgressBar.style.width = `${pct}%`;
    const skippedText = payload.cache_skipped ? ` (${payload.cache_skipped} cached)` : '';
    elStatus.textContent = `[${payload.current}/${payload.total}] ${payload.msg}${skippedText}`;
  } else if (payload.type === 'status') {
    elStatus.textContent = payload.msg;
  } else if (payload.type === 'stopped') {
    resetIndexingButtons(false);
    elProgressContainer.style.display = 'none';
    elStatus.textContent = payload.msg || 'Indexing halted.';
  } else if (payload.type === 'compare_done') {
    resetIndexingButtons(false);
    elProgressContainer.style.display = 'none';
    hasCompared = true;
    const minSim = payload.min_similarity_percent || appSettings.min_similarity_percent;

    if (payload.total_pairs === 0) {
      elStatus.textContent = `Analysis complete (${payload.elapsed_ms || 0}ms): Zero similar pairs matched at >= ${minSim}%.`;
      renderEmptyState(true);
    } else {
      elStatus.textContent = `Analysis complete: Discovered ${payload.total_pairs} pairs (>= ${minSim}%) in ${payload.elapsed_ms || 0}ms.`;
      currentPage = 1;
      loadActivePage();
    }
    refreshTrashView();
  }
};

function resetIndexingButtons(isRunning) {
  elBtnCheck.disabled = isRunning;
  elBtnStart.style.display = isRunning ? 'none' : 'inline-block';
  elBtnStop.style.display = isRunning ? 'inline-block' : 'none';
  elBtnStop.disabled = false;
}

elBtnCheck.addEventListener('click', runFolderCheck);

if (elBtnFolderBrowse) {
  elBtnFolderBrowse.addEventListener('click', async () => {
    const picked = await api.pickFolder();
    if (picked && picked.status === 'success' && picked.path) {
      elPathInput.value = picked.path;
      await runFolderCheck();
    }
  });
}

async function runFolderCheck() {
  const path = elPathInput.value;
  elStatus.textContent = 'Validating target directory structure...';
  const tsk = startClientTask('Scanning Directory', path || 'Checking folder...', true);
  try {
    const res = await api.checkFolder(path);
    if (res.status === 'success') {
      activeArchivePath = res.path || path;
      elPathInput.value = activeArchivePath;
      elStatus.textContent = `Pre-scan successful: Found ${res.count} compatible assets ready.`;
      elBtnStart.disabled = false;
      refreshTrashView();
      return true;
    }
    elStatus.textContent = `Error: ${res.message}`;
    elBtnStart.disabled = true;
    return false;
  } finally {
    finishClientTask(tsk);
  }
}

elBtnStart.addEventListener('click', async () => {
  resetIndexingButtons(true);
  elProgressContainer.style.display = 'block';
  elProgressBar.style.width = '0%';
  await api.startIndexing();
});

elBtnStop.addEventListener('click', async () => {
  elBtnStop.disabled = true;
  elStatus.textContent = 'Halting worker threads safely...';
  await api.stopIndexing();
});

async function loadActivePage() {
  const data = await api.fetchPage(currentPage, rowsPerPage);
  currentRows = data.rows || [];
  totalPages = Math.max(1, data.total_pages || 1);
  currentPage = data.current_page || 1;

  elCurrentPageInput.value = String(currentPage);
  elTotalPagesDisplay.textContent = String(totalPages);

  elLatency.style.display = 'inline';
  elLatency.textContent = `${data.total_pairs} pairs · Page read ${data.latency_ms}ms (${
    data.cache_source === 'redis-zset' ? 'Redis ZSET + MGET' : 'Fresh Compute'
  })`;

  if (data.total_pairs === 0 || currentRows.length === 0) {
    renderEmptyState(true);
    return;
  }

  elEmptyState.style.display = 'none';
  elResultsWrapper.style.display = 'block';
  elResultsList.innerHTML = '';

  currentRows.forEach((row, idx) => {
    const rowEl = document.createElement('div');
    rowEl.className = 'result-row';
    const orientHtml = row.orientation_label
      ? `<div class="sim-diff mono cobalt">${escapeHtml(row.orientation_label)}</div>`
      : '';
    rowEl.innerHTML = `
      <div class="sim-cell">
        <div class="sim-pct mono">${row.similarity}%</div>
        <div class="sim-diff mono">${row.hamming_distance === 0 ? 'Exact hash' : `${row.hamming_distance}-bit diff`}</div>
        ${orientHtml}
        <button type="button" class="btn-secondary btn-compare-pair" data-compare-idx="${idx}" title="Compare Image A and B in Before/After Split View">Compare</button>
      </div>
      ${renderHorizontalCard(row, 'A', idx)}
      ${renderHorizontalCard(row, 'B', idx)}
    `;
    elResultsList.appendChild(rowEl);
  });

  elResultsList.querySelectorAll('[data-compare-idx]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const idx = parseInt(btn.getAttribute('data-compare-idx'), 10);
      const row = currentRows[idx];
      if (row) {
        openSplitCompare(row);
      }
    });
  });

  elResultsList.querySelectorAll('[data-action]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const action = btn.getAttribute('data-action');
      const idx = parseInt(btn.getAttribute('data-idx'), 10);
      const side = btn.getAttribute('data-side');
      const row = currentRows[idx];
      if (!row) return;
      const targetPath = side === 'A' ? row.path_a : row.path_b;

      if (action === 'view') {
        openLightbox({
          path: targetPath,
          fileName: side === 'A' ? row.file_name_a : row.file_name_b,
          meta: side === 'A' ? row.meta_a : row.meta_b,
          isLarger: side === 'A' ? row.is_a_larger : row.is_b_larger,
          isIdentical: Boolean(row.is_identical),
          thumb: side === 'A' ? row.thumb_a : row.thumb_b,
          similarity: row.similarity,
          hammingDistance: row.hamming_distance,
          dhash: side === 'A' ? row.dhash_a : row.dhash_b,
          partnerDhash: side === 'A' ? row.dhash_b : row.dhash_a,
          allowDelete: true,
        });
      } else if (action === 'folder') {
        api.openFolder(targetPath);
      } else if (action === 'delete') {
        triggerSoftDelete(targetPath, btn);
      }
    });
  });
}

function renderHorizontalCard(row, side, idx) {
  const path = side === 'A' ? row.path_a : row.path_b;
  const fileName = side === 'A' ? row.file_name_a : row.file_name_b;
  const thumb = side === 'A' ? row.thumb_a : row.thumb_b;
  const meta = side === 'A' ? row.meta_a : row.meta_b;
  const isLarger = side === 'A' ? row.is_a_larger : row.is_b_larger;
  const isIdentical = Boolean(row.is_identical);
  const sizeBadge = isIdentical
    ? '<span class="tag-identical">(Identical)</span>'
    : isLarger
      ? '<span class="tag-larger">(Larger)</span>'
      : '';

  return `
    <div class="horizontal-card">
      <div class="card-img-panel" data-action="view" data-idx="${idx}" data-side="${side}" title="Inspect ${escapeHtml(fileName)}">
        <img src="${thumb || ''}" alt="Preview thumbnail for ${escapeHtml(fileName)}" />
      </div>
      <div class="card-info-panel">
        <div>
          <div class="file-title" title="${escapeHtml(path)}">${escapeHtml(fileName)}</div>
          <div class="path-row mono" title="${escapeHtml(path)}">${escapeHtml(path)}</div>
        </div>
        <div class="meta-row mono">
          <span>${escapeHtml(meta)}</span>
          ${sizeBadge}
        </div>
        <div class="action-row">
          <button type="button" class="btn-secondary" data-action="view" data-idx="${idx}" data-side="${side}">Open Img</button>
          <button type="button" class="btn-secondary" data-action="folder" data-idx="${idx}" data-side="${side}">Open Dir</button>
          <button type="button" class="btn-danger" data-action="delete" data-idx="${idx}" data-side="${side}">Delete</button>
        </div>
      </div>
    </div>
  `;
}

function renderEmptyState(afterCompare) {
  elResultsWrapper.style.display = 'none';
  elEmptyState.style.display = 'flex';
  if (afterCompare) {
    elEmptyTitle.textContent = `No similar images found at >= ${appSettings.min_similarity_percent}% threshold`;
    elEmptySubtitle.textContent = 'All duplicate pairs have been cleared or moved to Trash. Check Trash Manager or lower similarity threshold in Settings.';
  } else {
    elEmptyTitle.textContent = 'Ready to scan directory for duplicate & rotated images';
    elEmptySubtitle.textContent = 'Enter a directory path above and click Check Folder, then Start Indexing to scan across all orientations.';
  }
}

// Immediate Non-Blocking Soft-Delete + 2-Second Undo Toast
async function triggerSoftDelete(targetPath, buttonEl) {
  if (buttonEl) buttonEl.disabled = true;
  const card = buttonEl ? buttonEl.closest('.horizontal-card') : null;
  if (card) card.style.opacity = '0.45';

  const res = await api.deleteImage(targetPath);
  if (res.status === 'success') {
    const remaining = res.remaining_total || 0;
    const nextTotalPages = Math.max(1, Math.ceil(remaining / rowsPerPage));
    if (currentPage > nextTotalPages) {
      currentPage = nextTotalPages;
    }

    await loadActivePage();
    refreshTrashView();
    elStatus.textContent = `Moved ${res.file_name} to Trash. ${remaining} similar pairs remaining.`;

    enqueueUndoToast({
      undoToken: res.undo_token,
      fileName: res.file_name,
      durationMs: 2000,
    });
  } else {
    if (buttonEl) buttonEl.disabled = false;
    if (card) card.style.opacity = '1';
    elStatus.textContent = `Error: ${res.message || 'Delete failed.'}`;
  }
}

function enqueueUndoToast({ undoToken, fileName, durationMs }) {
  api.notify(
    'Moved to Trash',
    `${fileName} moved to Trash. Click this notification to undo.`,
    'notify',
    Math.max(5000, Number(durationMs || 5000)),
    undoToken || ''
  );
}

// Pagination
document.getElementById('btn-page-prev10').addEventListener('click', () => changePage(-10));
document.getElementById('btn-page-prev1').addEventListener('click', () => changePage(-1));
document.getElementById('btn-page-next1').addEventListener('click', () => changePage(1));
document.getElementById('btn-page-next10').addEventListener('click', () => changePage(10));

elCurrentPageInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    let val = parseInt(elCurrentPageInput.value, 10);
    if (isNaN(val) || val < 1) val = 1;
    if (val > totalPages) val = totalPages;
    currentPage = val;
    loadActivePage();
  }
});

function changePage(delta) {
  let target = currentPage + delta;
  if (target < 1) target = 1;
  if (target > totalPages) target = totalPages;
  if (target !== currentPage) {
    currentPage = target;
    loadActivePage();
  }
}

// Optimizer Modal (Opened from Duplicate Cleaner button)
document.getElementById('btn-open-optimizer').addEventListener('click', () => {
  document.getElementById('optimizer-modal').style.display = 'flex';
  refreshCacheStats();
  executeBenchmark();
});

document.getElementById('optimizer-close').addEventListener('click', () => {
  document.getElementById('optimizer-modal').style.display = 'none';
});

async function executeBenchmark() {
  const outEl = document.getElementById('benchmark-output');
  outEl.innerHTML = '<div class="empty-inline">Running timed Python SQLite + Redis benchmark...</div>';
  const tsk = startClientTask('SQLite & Redis Benchmark', 'Running latency test...', true);
  try {
    const r = await api.runBenchmark();
    const maxMs = Math.max(r.legacy.total_ms, r.optimized.total_ms, 0.1);

    outEl.innerHTML = `
      <div class="bench-box">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
          <strong style="font-size:13px;">Latency Comparison (${r.record_count} files · ${r.pair_count} pairs)</strong>
          <span class="mono emerald" style="font-size:16px;font-weight:700;">${r.speedup_factor}x faster</span>
        </div>
        <div style="display:flex;justify-content:space-between;font-size:12px;">
          <span>Legacy Uncached (N+1 + O(N²) + Sync Thumb)</span>
          <span class="mono crimson">${r.legacy.total_ms} ms</span>
        </div>
        <div class="bar-track"><div class="bar-fill-legacy" style="width:${Math.max(4, (r.legacy.total_ms / maxMs) * 100)}%"></div></div>
        <div style="display:flex;justify-content:space-between;font-size:12px;">
          <span>Optimized (Batch Index + Bucketed BK-Tree + Redis)</span>
          <span class="mono emerald">${r.optimized.total_ms} ms</span>
        </div>
        <div class="bar-track"><div class="bar-fill-opt" style="width:${Math.max(2, (r.optimized.total_ms / maxMs) * 100)}%"></div></div>
        <div class="mono" style="font-size:11px;color:var(--text-muted);display:grid;gap:4px;">
          <div>1. DB Lookup: <span class="crimson">${r.legacy.db_lookup_ms}ms</span> &rarr; <span class="emerald">${r.optimized.db_lookup_ms}ms</span></div>
          <div>2. BK-Tree Match: <span class="crimson">${r.legacy.comparison_ms}ms</span> &rarr; <span class="emerald">${r.optimized.comparison_ms}ms</span></div>
          <div>3. Page 1 Hydration: <span class="crimson">${r.legacy.page_thumb_ms}ms</span> &rarr; <span class="emerald">${r.optimized.page_thumb_ms}ms</span></div>
        </div>
      </div>
      <div class="bench-box">
        <strong style="font-size:13px;display:block;margin-bottom:10px;">SQLite EXPLAIN QUERY PLAN</strong>
        <div style="font-size:11px;color:var(--accent-crimson-fg);margin-bottom:4px;">Legacy Unindexed Scan:</div>
        <div class="mono" style="font-size:11px;background:var(--bg-card);padding:8px;border-radius:4px;border:1px solid var(--border-hairline);margin-bottom:10px;">
          ${escapeHtml((r.query_plans.legacyPlan || []).join('\n'))}
        </div>
        <div style="font-size:11px;color:var(--accent-emerald);margin-bottom:4px;">Optimized Index Seek:</div>
        <div class="mono" style="font-size:11px;background:var(--bg-card);padding:8px;border-radius:4px;border:1px solid var(--border-hairline);">
          ${escapeHtml((r.query_plans.optimizedPlan || []).join('\n'))}
        </div>
      </div>
    `;
    refreshCacheStats();
  } finally {
    finishClientTask(tsk);
  }
}

async function refreshCacheStats() {
  const stats = await api.getCacheStats();
  const modeLabel = document.getElementById('redis-mode-label');
  const statsGrid = document.getElementById('redis-stats-grid');
  const wrap = document.getElementById('redis-keys-table-wrap');
  if (!modeLabel || !statsGrid || !wrap) return;

  modeLabel.textContent =
    stats.mode === 'redis'
      ? 'Connected to live Redis server via REDIS_URL'
      : 'Running in-memory Redis-compatible fallback (TTL + MGET + ZSET)';

  statsGrid.innerHTML = `
    <div class="stat-cell"><div class="stat-label">Hit Rate</div><div class="stat-value mono emerald">${stats.hitRatePercent}%</div></div>
    <div class="stat-cell"><div class="stat-label">Hits / Misses</div><div class="stat-value mono">${stats.hits} / ${stats.misses}</div></div>
    <div class="stat-cell"><div class="stat-label">Avg Latency</div><div class="stat-value mono cobalt">${stats.avgLatencyMs} ms</div></div>
    <div class="stat-cell"><div class="stat-label">Cached Keys (ZSET)</div><div class="stat-value mono">${stats.keyCount} (${stats.zsetCount})</div></div>
    <div class="stat-cell"><div class="stat-label">Cache Footprint</div><div class="stat-value mono">${(stats.estimatedMemoryBytes / 1024).toFixed(1)} KB</div></div>
  `;

  if (!stats.sampleKeys || stats.sampleKeys.length === 0) {
    wrap.innerHTML = '<div class="empty-inline">Redis keyspace is currently empty.</div>';
    return;
  }

  wrap.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Redis Key</th>
          <th>Type</th>
          <th style="text-align:right;">TTL</th>
          <th style="text-align:right;">Size</th>
        </tr>
      </thead>
      <tbody class="mono">
        ${stats.sampleKeys
          .map(
            (k) => `
          <tr>
            <td class="cobalt">${escapeHtml(k.key)}</td>
            <td>${k.type.toUpperCase()}</td>
            <td style="text-align:right;">${k.ttlSeconds !== null ? `${k.ttlSeconds}s` : 'Persistent'}</td>
            <td style="text-align:right;">${(k.sizeBytes / 1024).toFixed(1)} KB</td>
          </tr>
        `
          )
          .join('')}
      </tbody>
    </table>
  `;
}

document.getElementById('btn-run-benchmark').addEventListener('click', executeBenchmark);
document.getElementById('btn-flush-cache').addEventListener('click', async () => {
  await api.flushCache();
  await refreshCacheStats();
});

// --- Trash Manager Main View ---
let pendingPermanentAction = null;

async function refreshTrashView() {
  const items = await api.getTrash();
  document.getElementById('trash-count').textContent = String(items.length);
  document.getElementById('trash-page-subtitle').textContent = `${items.length} trashed asset${
    items.length === 1 ? '' : 's'
  } stored safely in ./${appSettings.trash_directory}/`;

  const listEl = document.getElementById('trash-main-list');
  document.getElementById('btn-trash-restore-all').disabled = items.length === 0;
  document.getElementById('btn-trash-delete-all').disabled = items.length === 0;

  if (items.length === 0) {
    listEl.innerHTML = '<div class="empty-inline">Trash is empty. Deleted images appear here for preview, restore, or permanent removal.</div>';
    return;
  }

  listEl.innerHTML = items
    .map(
      (item, idx) => `
      <div class="trash-card">
        <div class="trash-thumb" data-trash-preview="${idx}" title="Preview ${escapeHtml(item.file_name)}">
          ${item.thumb ? `<img src="${item.thumb}" alt="${escapeHtml(item.file_name)}" />` : '<span class="muted" style="font-size:11px;">No Preview</span>'}
        </div>
        <div class="trash-card-info">
          <div style="min-width:0;">
            <div class="file-title" title="${escapeHtml(item.file_path)}">${escapeHtml(item.file_name)}</div>
            <div class="path-row mono" title="${escapeHtml(item.file_path)}">${escapeHtml(item.file_path)}</div>
            <div class="mono cobalt" style="font-size:11px;margin-top:3px;">${escapeHtml(item.meta)}</div>
          </div>
          <div class="trash-actions">
            <button type="button" class="btn-secondary" data-trash-preview="${idx}">Preview</button>
            <button type="button" class="btn-secondary" data-trash-open="${idx}">Open Select</button>
            <button type="button" class="btn-primary" data-trash-restore="${idx}">Restore</button>
            <button type="button" class="btn-danger" data-trash-perm="${idx}">Delete Permanently</button>
          </div>
        </div>
      </div>
    `
    )
    .join('');

  listEl.querySelectorAll('[data-trash-preview]').forEach((el) => {
    el.addEventListener('click', () => {
      const item = items[parseInt(el.getAttribute('data-trash-preview'), 10)];
      if (!item) return;
      openLightbox({
        path: item.trash_path || item.file_path,
        fileName: item.file_name,
        meta: item.meta,
        isLarger: false,
        thumb: item.thumb,
        allowDelete: false,
      });
    });
  });

  listEl.querySelectorAll('[data-trash-open]').forEach((el) => {
    el.addEventListener('click', () => {
      const item = items[parseInt(el.getAttribute('data-trash-open'), 10)];
      if (!item) return;
      api.openFolder(item.trash_path || item.file_path);
    });
  });

  listEl.querySelectorAll('[data-trash-restore]').forEach((el) => {
    el.addEventListener('click', async () => {
      const item = items[parseInt(el.getAttribute('data-trash-restore'), 10)];
      if (!item) return;
      el.disabled = true;
      await api.undoDelete({ path: item.file_path });
      await refreshTrashView();
      if (hasCompared) await loadActivePage();
      showNoticeToast(`Restored ${item.file_name}`);
    });
  });

  listEl.querySelectorAll('[data-trash-perm]').forEach((el) => {
    el.addEventListener('click', () => {
      const item = items[parseInt(el.getAttribute('data-trash-perm'), 10)];
      if (!item) return;
      pendingPermanentAction = { type: 'single', path: item.file_path, name: item.file_name };
      document.getElementById('trash-confirm-text').textContent =
        `Permanently delete "${item.file_name}" from disk? This cannot be undone.`;
      document.getElementById('trash-confirm-banner').style.display = 'flex';
    });
  });
}

document.getElementById('btn-trash-restore-all').addEventListener('click', async () => {
  const res = await api.restoreAllTrash();
  await refreshTrashView();
  if (hasCompared) await loadActivePage();
  showNoticeToast(`Restored ${res.restored_count} trashed assets`);
});

document.getElementById('btn-trash-delete-all').addEventListener('click', () => {
  pendingPermanentAction = { type: 'all' };
  document.getElementById('trash-confirm-text').textContent =
    'Permanently delete ALL trashed files from disk? This cannot be undone.';
  document.getElementById('trash-confirm-banner').style.display = 'flex';
});

document.getElementById('btn-trash-confirm-no').addEventListener('click', () => {
  pendingPermanentAction = null;
  document.getElementById('trash-confirm-banner').style.display = 'none';
});

document.getElementById('btn-trash-confirm-yes').addEventListener('click', async () => {
  document.getElementById('trash-confirm-banner').style.display = 'none';
  if (!pendingPermanentAction) return;

  if (pendingPermanentAction.type === 'all') {
    const res = await api.deleteAllPermanent();
    showNoticeToast(`Permanently deleted ${res.deleted_count} trashed files`);
  } else if (pendingPermanentAction.type === 'single') {
    await api.deletePermanent(pendingPermanentAction.path);
    showNoticeToast(`Permanently deleted ${pendingPermanentAction.name}`);
  }
  pendingPermanentAction = null;
  await refreshTrashView();
});

// --- Feature: Merge Image ---
let mergeQueue = [];
let activeMergeId = null;

function setupDropzone(zoneEl, inputEl, onFiles) {
  zoneEl.addEventListener('click', () => inputEl.click());
  zoneEl.addEventListener('dragover', (e) => {
    e.preventDefault();
    zoneEl.classList.add('dragover');
  });
  zoneEl.addEventListener('dragleave', () => zoneEl.classList.remove('dragover'));
  zoneEl.addEventListener('drop', (e) => {
    e.preventDefault();
    zoneEl.classList.remove('dragover');
    if (e.dataTransfer && e.dataTransfer.files.length > 0) {
      onFiles(Array.from(e.dataTransfer.files));
    }
  });
  inputEl.addEventListener('change', () => {
    if (inputEl.files.length > 0) {
      onFiles(Array.from(inputEl.files));
      inputEl.value = '';
    }
  });
}

function resetMergeScreen() {
  mergeQueue = [];
  activeMergeId = null;
  document.getElementById('merge-inputs-preview').style.display = 'none';
  document.getElementById('merge-inputs-preview').innerHTML = '';
  document.getElementById('merge-result-area').style.display = 'none';
  document.getElementById('merge-result-area').innerHTML = '';
}

function renderMergeQueue() {
  const wrap = document.getElementById('merge-inputs-preview');
  if (mergeQueue.length === 0) {
    wrap.style.display = 'none';
    wrap.innerHTML = '';
    return;
  }
  wrap.style.display = 'grid';
  wrap.innerHTML = mergeQueue
    .map(
      (item, idx) => `
      <div class="tool-card">
        <div class="tool-card-img">
          ${item.preview || item.data_url ? `<img src="${item.preview || item.data_url}" alt="${escapeHtml(item.name)}" />` : '<span class="mono muted" style="font-size:11px;">Disk Image</span>'}
        </div>
        <div class="tool-card-body">
          <div class="file-title">${idx + 1}. ${escapeHtml(item.name)}</div>
          <div class="mono muted" style="font-size:11px;" title="${escapeHtml(item.path || '')}">${item.path ? escapeHtml(item.path) : (item.width ? `${item.width}x${item.height}` : 'Local asset')}</div>
        </div>
      </div>
    `
    )
    .join('');
}

async function runMergeEvaluation() {
  const resArea = document.getElementById('merge-result-area');
  resArea.style.display = 'block';
  resArea.innerHTML = '<div class="empty-inline">Searching seams and testing orientation/flips...</div>';

  const tsk = startClientTask('Merge Image', 'Matching seam & orientation...', true);
  let res;
  try {
    res = await api.processMerge(mergeQueue);
  } finally {
    finishClientTask(tsk);
  }
  if (res.status === 'success') {
    activeMergeId = res.merge_id;
    resArea.innerHTML = `
      <div class="merge-output-layout">
        <div class="merge-preview-box">
          <img src="${res.preview_data_url}" alt="Merged output" />
        </div>
        <div class="merge-meta-box">
          <div style="font-size:14px;font-weight:600;" class="emerald">Seam Match Found</div>
          <div><span class="muted">Layout:</span> <span class="mono">${escapeHtml(res.layout)}</span></div>
          <div><span class="muted">Seam Error:</span> <span class="mono emerald">${res.error_pct}%</span> (Tolerance: ${res.tolerance_pct}%)</div>
          <div><span class="muted">Overlap Strip:</span> <span class="mono">${res.overlap_px} px</span></div>
          <div><span class="muted">Output Size:</span> <span class="mono">${res.width}x${res.height}</span></div>
          <div class="header-btns" style="margin-top:8px;">
            <button type="button" id="btn-merge-export-exec" class="btn-primary">Export &amp; Clean-Up</button>
            <button type="button" id="btn-merge-discard-exec" class="btn-secondary">Discard</button>
          </div>
        </div>
      </div>
    `;
    document.getElementById('btn-merge-discard-exec').addEventListener('click', resetMergeScreen);
    document.getElementById('btn-merge-export-exec').addEventListener('click', async () => {
      if (!activeMergeId) return;
      const exp = await api.exportMerge(activeMergeId);
      if (exp.status === 'success') {
        showNoticeToast(`Exported ${exp.output_name} and moved ${exp.trashed_count} inputs to Trash`);
        await refreshTrashView();
        if (hasCompared) await loadActivePage();
        resetMergeScreen();
      } else {
        showNoticeToast(exp.message || 'Export failed');
      }
    });
  } else {
    activeMergeId = null;
    resArea.innerHTML = `
      <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;">
        <div>
          <div class="crimson" style="font-size:13px;font-weight:600;">Failed to Match Seam</div>
          <div class="muted" style="font-size:12px;margin-top:3px;">${escapeHtml(res.message || 'Images do not match within tolerance.')}</div>
        </div>
        <button type="button" id="btn-merge-retry-discard" class="btn-secondary">Discard &amp; Start Over</button>
      </div>
    `;
    document.getElementById('btn-merge-retry-discard').addEventListener('click', resetMergeScreen);
  }
}

setupDropzone(
  document.getElementById('merge-dropzone'),
  document.getElementById('merge-file-input'),
  async (files) => {
    const tsk = startClientTask('Loading Dropped Images', `${files.length} file(s)`, true);
    try {
      for (const f of files) {
        if (mergeQueue.length >= 2) break;
        const item = await fileToNormalizedItem(f);
        mergeQueue.push(item);
      }
    } finally {
      finishClientTask(tsk);
    }
    renderMergeQueue();
    if (mergeQueue.length === 2) {
      await runMergeEvaluation();
    }
  }
);

document.getElementById('btn-merge-discard').addEventListener('click', resetMergeScreen);

// Browse Disk Files in Merge Image (pywebview)
document.getElementById('btn-merge-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(true, 'image');
  if (!picked || picked.length === 0) return;
  for (const f of picked) {
    if (mergeQueue.length >= 2) break;
    mergeQueue.push({ name: f.name, path: f.path });
  }
  renderMergeQueue();
  if (mergeQueue.length === 2) {
    await runMergeEvaluation();
  }
});

// --- Feature: Bulk Merge Image (N-Image Puzzle Solver with Progress Bar & Pagination) ---
let bulkQueue = [];
let activeBulkId = null;
let bulkLastResult = null;
let bulkCurrentPage = 1;
let bulkTotalPages = 1;

function resetBulkMergeScreen() {
  bulkQueue = [];
  activeBulkId = null;
  bulkLastResult = null;
  bulkCurrentPage = 1;
  bulkTotalPages = 1;
  document.getElementById('bulk-queue-area').style.display = 'none';
  document.getElementById('bulk-queue-area').innerHTML = '';
  document.getElementById('bulk-progress-container').style.display = 'none';
  document.getElementById('bulk-progress-bar').style.width = '0%';
  document.getElementById('bulk-summary-banner').style.display = 'none';
  document.getElementById('bulk-summary-banner').innerHTML = '';
  document.getElementById('bulk-results-wrapper').style.display = 'none';
  document.getElementById('bulk-results-area').innerHTML = '';
  document.getElementById('btn-bulk-solve').style.display = 'none';
  document.getElementById('btn-bulk-export-all').style.display = 'none';
  document.getElementById('btn-bulk-discard').style.display = 'none';
}

function renderBulkQueue() {
  const qEl = document.getElementById('bulk-queue-area');
  if (bulkQueue.length === 0) {
    qEl.style.display = 'none';
    qEl.innerHTML = '';
    return;
  }
  qEl.style.display = 'grid';
  qEl.innerHTML = bulkQueue
    .map(
      (item, idx) => `
      <div class="tool-card">
        <div class="tool-card-img">
          ${item.preview || item.data_url ? `<img src="${item.preview || item.data_url}" alt="${escapeHtml(item.name)}" />` : '<span class="mono muted" style="font-size:11px;">Disk Asset</span>'}
        </div>
        <div class="tool-card-body">
          <div class="file-title">${idx + 1}. ${escapeHtml(item.name)}</div>
          <div class="mono muted" style="font-size:11px;" title="${escapeHtml(item.path || '')}">${item.path ? escapeHtml(item.path) : `${item.width || 0}x${item.height || 0}`}</div>
        </div>
      </div>`
    )
    .join('');

  document.getElementById('btn-bulk-solve').style.display = bulkQueue.length >= 2 ? 'inline-block' : 'none';
  document.getElementById('btn-bulk-discard').style.display = 'inline-block';
}

function renderBulkResultsPage() {
  const res = bulkLastResult;
  const wrapperEl = document.getElementById('bulk-results-wrapper');
  const resEl = document.getElementById('bulk-results-area');
  const summaryEl = document.getElementById('bulk-summary-banner');
  const pageInputEl = document.getElementById('bulk-current-page-input');
  const totalPagesEl = document.getElementById('bulk-total-pages-display');
  if (!res) {
    wrapperEl.style.display = 'none';
    return;
  }

  const groups = res.merged_groups || [];
  const unmatched = res.unmatched_items || [];
  const flatItems = [];
  groups.forEach((g, idx) => flatItems.push({ kind: 'group', group: g, idx }));
  unmatched.forEach((u) => flatItems.push({ kind: 'unmatched', item: u }));

  const pageSize = Math.max(1, rowsPerPage || appSettings.rows_per_page || 30);
  bulkTotalPages = Math.max(1, Math.ceil(flatItems.length / pageSize));
  bulkCurrentPage = Math.max(1, Math.min(bulkCurrentPage, bulkTotalPages));

  pageInputEl.value = String(bulkCurrentPage);
  totalPagesEl.textContent = String(bulkTotalPages);

  const elapsedNote = res.elapsed_ms ? ` · ${res.elapsed_ms}ms` : '';
  summaryEl.style.display = 'flex';
  summaryEl.innerHTML = `
    <div>
      <strong>Puzzle Analysis Complete</strong>
      <span class="muted" style="margin-left:8px;">(Tolerance: <span class="mono">${res.tolerance_pct}%${elapsedNote}</span> · Page <span class="mono">${bulkCurrentPage}/${bulkTotalPages}</span>)</span>
    </div>
    <div class="mono" style="display:flex;gap:14px;flex-wrap:wrap;">
      <span>Total: <strong>${res.total_inputs}</strong></span>
      <span class="emerald">Can Merge: <strong>${res.merged_input_count}</strong> (${groups.length} composite${groups.length === 1 ? '' : 's'})</span>
      <span class="${unmatched.length > 0 ? 'crimson' : 'muted'}">Cannot Merge: <strong>${unmatched.length}</strong></span>
    </div>
  `;

  document.getElementById('btn-bulk-export-all').style.display = groups.length > 0 ? 'inline-block' : 'none';

  const start = (bulkCurrentPage - 1) * pageSize;
  const pageSlice = flatItems.slice(start, start + pageSize);
  const pageGroups = pageSlice.filter((x) => x.kind === 'group');
  const pageUnmatched = pageSlice.filter((x) => x.kind === 'unmatched');

  let html = '';
  if (groups.length === 0 && bulkCurrentPage === 1) {
    html += `<div class="empty-inline crimson">Zero images could be merged within ${res.tolerance_pct}% seam tolerance.</div>`;
  }

  if (pageGroups.length > 0) {
    html += `<div class="bulk-section-title emerald">Merged Puzzle Composites (${groups.length})</div>`;
    html += pageGroups
      .map(
        ({ group: g, idx }) => `
      <div class="bulk-group-card">
        <div class="merge-output-layout">
          <div class="merge-preview-box">
            <img src="${g.preview_data_url}" alt="Bulk merged composite ${idx + 1}" />
          </div>
          <div class="merge-meta-box">
            <div style="font-size:14px;font-weight:600;" class="emerald">Puzzle Group #${idx + 1} (${g.count_merged} pieces merged)</div>
            <div><span class="muted">Pieces Included:</span> <span class="mono">${escapeHtml(g.included_names.join(' + '))}</span></div>
            <div><span class="muted">Avg Seam Error:</span> <span class="mono emerald">${g.avg_error_pct}%</span></div>
            <div><span class="muted">Composite Size:</span> <span class="mono">${g.width}x${g.height}</span></div>
            <div class="header-btns" style="margin-top:8px;">
              <button type="button" class="btn-primary btn-bulk-export-grp" data-gid="${escapeHtml(g.group_id)}">Export &amp; Clean-Up Group</button>
            </div>
          </div>
        </div>
      </div>`
      )
      .join('');
  }

  if (pageUnmatched.length > 0) {
    html += `<div class="bulk-section-title crimson">Cannot Merge (${unmatched.length})</div>`;
    html += `<div class="tool-results-grid">`;
    html += pageUnmatched
      .map(
        ({ item: u }) => `
      <div class="tool-card">
        <div class="tool-card-img">
          ${u.preview_data_url ? `<img src="${u.preview_data_url}" alt="${escapeHtml(u.name)}" />` : '<span class="muted" style="font-size:11px;">Unreadable</span>'}
        </div>
        <div class="tool-card-body">
          <div class="file-title">${escapeHtml(u.name)}</div>
          <div class="mono crimson" style="font-size:11px;">Cannot Merge (Best Err: ${u.best_error_pct}%)</div>
          <div class="muted" style="font-size:11px;">${escapeHtml(u.reason)}</div>
        </div>
      </div>`
      )
      .join('');
    html += `</div>`;
  }

  wrapperEl.style.display = 'block';
  resEl.innerHTML = html;

  resEl.querySelectorAll('.btn-bulk-export-grp').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (!activeBulkId) return;
      const gid = btn.getAttribute('data-gid');
      btn.disabled = true;
      btn.textContent = 'Exporting...';
      const exp = await api.exportBulkMerge(activeBulkId, gid);
      if (exp.status === 'success') {
        const names = (exp.exported || []).map((x) => x.output_name).join(', ');
        showNoticeToast(`Exported ${names} & moved ${exp.trashed_count} pieces to Trash`);
        await refreshTrashView();
        if (exp.remaining_groups === 0 && (bulkLastResult?.unmatched_items || []).length === 0) {
          resetBulkMergeScreen();
        } else {
          if (bulkLastResult && Array.isArray(bulkLastResult.merged_groups)) {
            const removed = bulkLastResult.merged_groups.find((g) => g.group_id === gid);
            bulkLastResult.merged_groups = bulkLastResult.merged_groups.filter((g) => g.group_id !== gid);
            if (removed) {
              bulkLastResult.merged_input_count = Math.max(0, (bulkLastResult.merged_input_count || 0) - removed.count_merged);
            }
          }
          renderBulkResultsPage();
        }
      } else {
        btn.disabled = false;
        btn.textContent = 'Export & Clean-Up Group';
        showNoticeToast(exp.message || 'Export failed');
      }
    });
  });
}

function changeBulkPage(delta) {
  if (!bulkLastResult) return;
  let target = bulkCurrentPage + delta;
  if (target < 1) target = 1;
  if (target > bulkTotalPages) target = bulkTotalPages;
  if (target !== bulkCurrentPage) {
    bulkCurrentPage = target;
    renderBulkResultsPage();
  }
}

document.getElementById('btn-bulk-page-prev10').addEventListener('click', () => changeBulkPage(-10));
document.getElementById('btn-bulk-page-prev1').addEventListener('click', () => changeBulkPage(-1));
document.getElementById('btn-bulk-page-next1').addEventListener('click', () => changeBulkPage(1));
document.getElementById('btn-bulk-page-next10').addEventListener('click', () => changeBulkPage(10));
document.getElementById('bulk-current-page-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    let val = parseInt(e.target.value, 10);
    if (isNaN(val) || val < 1) val = 1;
    if (val > bulkTotalPages) val = bulkTotalPages;
    bulkCurrentPage = val;
    renderBulkResultsPage();
  }
});

async function runBulkMergeSolver() {
  if (bulkQueue.length < 2) {
    showNoticeToast('Please add at least 2 images to run Bulk Merge');
    return;
  }
  const summaryEl = document.getElementById('bulk-summary-banner');
  const wrapperEl = document.getElementById('bulk-results-wrapper');
  const resEl = document.getElementById('bulk-results-area');
  const progWrap = document.getElementById('bulk-progress-container');
  const progLabel = document.getElementById('bulk-progress-label');
  const progPct = document.getElementById('bulk-progress-pct');
  const progBar = document.getElementById('bulk-progress-bar');

  progWrap.style.display = 'flex';
  progLabel.textContent = `Initializing puzzle solver for ${bulkQueue.length} images...`;
  progPct.textContent = '2%';
  progBar.style.width = '2%';

  summaryEl.style.display = 'flex';
  summaryEl.innerHTML = `<span>Solving puzzle seams &amp; orientations across ${bulkQueue.length} images...</span>`;
  wrapperEl.style.display = 'none';
  resEl.innerHTML = '';

  const tsk = startClientTask('Bulk Merge Puzzle Solver', `Solving ${bulkQueue.length} images...`, false, 2);
  let res;
  try {
    res = await api.processBulkMerge(bulkQueue);
  } finally {
    finishClientTask(tsk);
  }

  progWrap.style.display = 'none';
  if (res.status !== 'success') {
    summaryEl.innerHTML = `<span class="crimson">${escapeHtml(res.message || 'Bulk merge failed')}</span>`;
    return;
  }

  activeBulkId = res.bulk_id;
  bulkLastResult = res;
  bulkCurrentPage = 1;
  document.getElementById('bulk-queue-area').style.display = 'none';
  document.getElementById('btn-bulk-solve').style.display = 'none';
  document.getElementById('btn-bulk-discard').style.display = 'inline-block';

  renderBulkResultsPage();
}

setupDropzone(
  document.getElementById('bulk-dropzone'),
  document.getElementById('bulk-file-input'),
  async (files) => {
    const progWrap = document.getElementById('bulk-progress-container');
    const progLabel = document.getElementById('bulk-progress-label');
    const progPct = document.getElementById('bulk-progress-pct');
    const progBar = document.getElementById('bulk-progress-bar');

    progWrap.style.display = 'flex';
    progLabel.textContent = `Resolving ${files.length} dropped image(s)...`;
    progPct.textContent = '0%';
    progBar.style.width = '0%';

    const tsk = startClientTask('Loading Bulk Merge Files', `0/${files.length} files`, false, 0);
    const items = [];
    try {
      for (let i = 0; i < files.length; i++) {
        items.push(await fileToNormalizedItem(files[i]));
        if ((i + 1) % 5 === 0 || i === files.length - 1) {
          const pct = Math.round(((i + 1) / files.length) * 100);
          progLabel.textContent = `Loaded ${i + 1}/${files.length}: ${files[i].name}`;
          progPct.textContent = `${pct}%`;
          progBar.style.width = `${pct}%`;
          updateClientTask(tsk, { subtitle: `${i + 1}/${files.length} · ${files[i].name}`, pct });
        }
      }
    } finally {
      finishClientTask(tsk);
    }

    const wasEmpty = bulkQueue.length === 0;
    bulkQueue.push(...items);
    if (wasEmpty && bulkQueue.length >= 2) {
      await runBulkMergeSolver();
    } else {
      progWrap.style.display = 'none';
      renderBulkQueue();
    }
  }
);

document.getElementById('btn-bulk-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(true, 'image');
  if (!picked || picked.length === 0) return;
  const wasEmpty = bulkQueue.length === 0;
  picked.forEach((f) => bulkQueue.push({ name: f.name, path: f.path }));
  if (wasEmpty && bulkQueue.length >= 2) {
    await runBulkMergeSolver();
  } else {
    renderBulkQueue();
  }
});

document.getElementById('btn-bulk-add-path').addEventListener('click', () => {
  const raw = document.getElementById('bulk-path-input').value.trim();
  if (!raw) return;
  raw
    .split(/[;,]+/)
    .map((s) => s.trim())
    .filter(Boolean)
    .forEach((p) => {
      bulkQueue.push({ name: p.split(/[\\/]/).pop() || p, path: p });
    });
  document.getElementById('bulk-path-input').value = '';
  renderBulkQueue();
});

document.getElementById('btn-bulk-solve').addEventListener('click', runBulkMergeSolver);

document.getElementById('btn-bulk-export-all').addEventListener('click', async () => {
  if (!activeBulkId) return;
  const btn = document.getElementById('btn-bulk-export-all');
  btn.disabled = true;
  btn.textContent = 'Exporting...';
  const exp = await api.exportBulkMerge(activeBulkId, 'all');
  btn.disabled = false;
  btn.textContent = 'Export & Clean-Up All';
  if (exp.status === 'success') {
    showNoticeToast(`Exported ${(exp.exported || []).length} puzzle(s) & moved ${exp.trashed_count} inputs to Trash`);
    await refreshTrashView();
    resetBulkMergeScreen();
  } else {
    showNoticeToast(exp.message || 'Bulk export failed');
  }
});

document.getElementById('btn-bulk-discard').addEventListener('click', async () => {
  if (activeBulkId) await api.discardBulkMerge(activeBulkId);
  resetBulkMergeScreen();
});

// --- Feature: Flexible Auto-Color Border Trimmer ---
let trimQueue = [];
let activeTrimId = null;

function resetTrimScreen() {
  trimQueue = [];
  activeTrimId = null;
  document.getElementById('trim-queue-area').style.display = 'none';
  document.getElementById('trim-queue-area').innerHTML = '';
  document.getElementById('trim-results-area').style.display = 'none';
  document.getElementById('trim-results-area').innerHTML = '';
  document.getElementById('btn-trim-start').style.display = 'none';
  document.getElementById('btn-trim-discard').style.display = 'none';
  document.getElementById('btn-trim-keep').style.display = 'none';
  const keepBtn = document.getElementById('btn-trim-keep');
  keepBtn.disabled = false;
  keepBtn.textContent = 'Keep & Overwrite';
}

function renderTrimQueue() {
  const qEl = document.getElementById('trim-queue-area');
  if (trimQueue.length === 0) {
    qEl.style.display = 'none';
    return;
  }
  qEl.style.display = 'grid';
  qEl.innerHTML = trimQueue
    .map(
      (item) => `
      <div class="tool-card">
        <div class="tool-card-img">
          ${item.preview || item.data_url ? `<img src="${item.preview || item.data_url}" alt="${escapeHtml(item.name)}" />` : '<span class="mono muted" style="font-size:11px;">Disk Image</span>'}
        </div>
        <div class="tool-card-body">
          <div class="file-title">${escapeHtml(item.name)}</div>
          <div class="mono muted" style="font-size:11px;" title="${escapeHtml(item.path || '')}">${item.path ? escapeHtml(item.path) : `${item.width || 0}x${item.height || 0}`} (Queued)</div>
        </div>
      </div>
    `
    )
    .join('');
}

async function executeTrimBatch() {
  const tsk = startClientTask('Auto Border Trimmer', `Trimming ${trimQueue.length} image(s)...`, true);
  let res;
  try {
    res = await api.processTrim(trimQueue);
  } finally {
    finishClientTask(tsk);
  }
  if (res.status !== 'success') {
    showNoticeToast(res.message || 'Trim failed');
    return;
  }
  activeTrimId = res.trim_id;
  document.getElementById('trim-queue-area').style.display = 'none';
  document.getElementById('btn-trim-start').style.display = 'none';
  document.getElementById('btn-trim-discard').style.display = 'inline-block';
  document.getElementById('btn-trim-keep').style.display = 'inline-block';

  const resEl = document.getElementById('trim-results-area');
  resEl.style.display = 'grid';
  resEl.innerHTML = res.results
    .map((r) => {
      const sidesText =
        r.trimmed_sides && r.trimmed_sides.length > 0
          ? `Trimmed: ${r.trimmed_sides.join(', ')}`
          : 'No uniform border detected';
      const swatches = (r.detected_colors || [])
        .map(
          (hex) =>
            `<span class="color-chip mono"><span class="color-dot" style="background:${escapeHtml(hex)}"></span>${escapeHtml(hex)}</span>`
        )
        .join('');
      return `
      <div class="tool-card">
        <div class="tool-card-img"><img src="${r.preview_data_url}" alt="${escapeHtml(r.name)}" /></div>
        <div class="tool-card-body">
          <div class="file-title">${escapeHtml(r.name)}</div>
          <div class="mono ${r.trimmed ? 'emerald' : 'muted'}" style="font-size:11px;">
            ${r.orig_width}x${r.orig_height} &rarr; ${r.new_width}x${r.new_height}
          </div>
          <div class="muted" style="font-size:11px;">${escapeHtml(sidesText)}</div>
          ${swatches ? `<div class="swatch-row">${swatches}</div>` : ''}
          <div class="path-row mono" title="${escapeHtml(r.path)}">${escapeHtml(r.path)}</div>
        </div>
      </div>
    `;
    })
    .join('');
}

setupDropzone(
  document.getElementById('trim-dropzone'),
  document.getElementById('trim-file-input'),
  async (files) => {
    const tsk = startClientTask('Loading Border Trim Files', `${files.length} file(s)`, true);
    const normalized = [];
    try {
      for (const f of files) {
        normalized.push(await fileToNormalizedItem(f));
      }
    } finally {
      finishClientTask(tsk);
    }
    const wasEmpty = trimQueue.length === 0;
    trimQueue.push(...normalized);

    if (wasEmpty && trimQueue.length === 1) {
      await executeTrimBatch();
    } else {
      document.getElementById('trim-results-area').style.display = 'none';
      document.getElementById('btn-trim-keep').style.display = 'none';
      document.getElementById('btn-trim-start').style.display = 'inline-block';
      document.getElementById('btn-trim-discard').style.display = 'inline-block';
      renderTrimQueue();
    }
  }
);

document.getElementById('btn-trim-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(true, 'image');
  if (!picked || picked.length === 0) return;
  const wasEmpty = trimQueue.length === 0;
  picked.forEach((f) => trimQueue.push({ name: f.name, path: f.path }));
  if (wasEmpty && trimQueue.length === 1) {
    await executeTrimBatch();
  } else {
    document.getElementById('trim-results-area').style.display = 'none';
    document.getElementById('btn-trim-keep').style.display = 'none';
    document.getElementById('btn-trim-start').style.display = 'inline-block';
    document.getElementById('btn-trim-discard').style.display = 'inline-block';
    renderTrimQueue();
  }
});

document.getElementById('btn-trim-add-path').addEventListener('click', async () => {
  const p = document.getElementById('trim-path-input').value.trim();
  if (!p) return;
  const wasEmpty = trimQueue.length === 0;
  trimQueue.push({ name: p.split(/[\\/]/).pop() || p, path: p });
  document.getElementById('trim-path-input').value = '';
  if (wasEmpty && trimQueue.length === 1) {
    await executeTrimBatch();
  } else {
    document.getElementById('trim-results-area').style.display = 'none';
    document.getElementById('btn-trim-keep').style.display = 'none';
    document.getElementById('btn-trim-start').style.display = 'inline-block';
    document.getElementById('btn-trim-discard').style.display = 'inline-block';
    renderTrimQueue();
  }
});

document.getElementById('btn-trim-start').addEventListener('click', executeTrimBatch);

document.getElementById('btn-trim-discard').addEventListener('click', async () => {
  if (activeTrimId) await api.discardTrim(activeTrimId);
  resetTrimScreen();
});

document.getElementById('btn-trim-keep').addEventListener('click', async () => {
  if (!activeTrimId) {
    showNoticeToast('No pending trimmed image to save.');
    return;
  }
  const keepBtn = document.getElementById('btn-trim-keep');
  keepBtn.disabled = true;
  keepBtn.textContent = 'Overwriting...';
  const tsk = startClientTask('Overwriting Trimmed Image', 'Writing to original file...', true);
  try {
    const res = await api.keepTrim(activeTrimId);
    if (res.status === 'success') {
      const files = res.saved_files || [];
      const firstPath = files[0] ? files[0].path : '';
      showNoticeToast(`Overwrote ${res.saved_count} original image(s): ${firstPath}`, 3200);
      resetTrimScreen();
    } else {
      keepBtn.disabled = false;
      keepBtn.textContent = 'Keep & Overwrite';
      showNoticeToast(res.message || 'Failed to overwrite trimmed image', 3500);
    }
  } catch (err) {
    keepBtn.disabled = false;
    keepBtn.textContent = 'Keep & Overwrite';
    showNoticeToast(`Overwrite error: ${err.message || err}`, 3500);
  } finally {
    finishClientTask(tsk);
  }
});

// --- Feature: To JPG (80% Quality, Move Original to Trash) ---
async function executeToJpgConversion(items) {
  if (!items || items.length === 0) return;
  const area = document.getElementById('jpg-results-area');
  area.style.display = 'flex';
  area.innerHTML = `<div class="empty-inline">Converting ${items.length} image(s) to ${appSettings.jpg_quality || 80}% JPG...</div>`;

  const tsk = startClientTask(`Converting to JPG (${appSettings.jpg_quality || 80}%)`, `${items.length} file(s)`, true);
  let res;
  try {
    res = await api.convertToJpg(items);
  } catch (err) {
    const errMsg = `JPG conversion failed: ${(err && err.message) || err}`;
    area.innerHTML = `<div class="crimson" style="font-size:12px;">${escapeHtml(errMsg)}</div>`;
    showNoticeToast(errMsg, 6000, 'error');
    return;
  } finally {
    finishClientTask(tsk);
  }
  if (!res || res.status !== 'success') {
    const errMsg = (res && res.message) || 'JPG conversion failed';
    area.innerHTML = `<div class="crimson" style="font-size:12px;">${escapeHtml(errMsg)}</div>`;
    showNoticeToast(errMsg, 6000, 'error');
    return;
  }

  area.innerHTML = (res.results || [])
    .map((r) => {
      if (r.status === 'success') {
        const dlUrl = `/api/media?path=${encodeURIComponent(r.output_path)}&download=1`;
        const savingsBadge = r.saved_pct >= 0
          ? `<span class="emerald">-${r.saved_pct}% smaller</span>`
          : `<span class="amber">+${Math.abs(r.saved_pct)}%</span>`;
        return `
        <div class="mp4-result-card">
          ${r.preview_data_url ? `<img src="${r.preview_data_url}" alt="${escapeHtml(r.output_name)}" style="width:54px;height:54px;object-fit:contain;background:var(--bg-well);border-radius:4px;border:1px solid var(--border-hairline);" />` : ''}
          <div style="min-width:0;flex:1;">
            <div class="file-title">
              <span class="emerald">Converted (${r.quality}% JPG):</span> ${escapeHtml(r.output_name)}
            </div>
            <div class="path-row mono" title="${escapeHtml(r.output_path)}">${escapeHtml(r.output_path)}</div>
            <div class="mono muted" style="font-size:11px;margin-top:4px;">
              ${r.width}x${r.height} · ${r.orig_size_label || ''} &rarr; ${r.output_size_label || ''} (${savingsBadge}) · ${r.elapsed_ms}ms · Original moved to Trash
            </div>
          </div>
          <div class="header-btns">
            <a href="${dlUrl}" class="btn-secondary" style="text-decoration:none;">Download JPG</a>
          </div>
        </div>`;
      }
      return `
      <div class="mp4-result-card">
        <div style="min-width:0;flex:1;">
          <div class="file-title crimson">Failed: ${escapeHtml(r.name || 'Image')}</div>
          <div class="muted" style="font-size:11px;margin-top:3px;">${escapeHtml(r.message || 'Conversion error')}</div>
        </div>
      </div>`;
    })
    .join('');

  await refreshTrashView();
  showNoticeToast(`Converted to ${res.quality}% JPG; originals moved to Trash`);
}

setupDropzone(
  document.getElementById('jpg-dropzone'),
  document.getElementById('jpg-file-input'),
  async (files) => {
    const tsk = startClientTask('Loading Dropped Images', `${files.length} file(s)`, true);
    const items = [];
    try {
      for (const f of files) {
        items.push(await fileToNormalizedItem(f));
      }
    } finally {
      finishClientTask(tsk);
    }
    await executeToJpgConversion(items);
  }
);

document.getElementById('btn-jpg-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(true, 'image');
  if (picked && picked.length > 0) {
    await executeToJpgConversion(picked);
  }
});

document.getElementById('btn-jpg-convert-path').addEventListener('click', async () => {
  const p = document.getElementById('jpg-path-input').value.trim();
  if (p) await executeToJpgConversion([p]);
});

document.getElementById('btn-jpg-clear').addEventListener('click', () => {
  const area = document.getElementById('jpg-results-area');
  area.style.display = 'none';
  area.innerHTML = '';
});

// --- Feature: Video Rotator (FFmpeg Lossless + Visual Image Preview Buttons) ---
let activeVideoRotateId = null;

function resetVideoRotateScreen() {
  activeVideoRotateId = null;
  document.getElementById('vrot-workspace').style.display = 'none';
  document.getElementById('btn-vrot-discard').style.display = 'none';
  document.getElementById('btn-vrot-save').style.display = 'none';
}

async function openVideoForRotate(videoPath) {
  if (!videoPath) return;
  clearInlineViewErrors();
  const tsk = startClientTask('Loading Video Previews', typeof videoPath === 'string' ? videoPath : 'Extracting frames...', true);
  let res;
  try {
    res = await api.videoRotateLoad(videoPath);
  } catch (err) {
    const errMsg = `Video Rotator load failed: ${(err && err.message) || err}`;
    showNoticeToast(errMsg, 6000, 'error', 'Video Rotator Error');
    return;
  } finally {
    finishClientTask(tsk);
  }
  if (!res || res.status !== 'success') {
    const errMsg = (res && res.message) || 'Failed to load video.';
    showNoticeToast(errMsg, 6000, 'error', 'Video Rotator Error');
    return;
  }
  activeVideoRotateId = res.video_id;
  document.getElementById('vrot-path-input').value = res.path;
  document.getElementById('vrot-file-name').textContent = res.name;
  document.getElementById('vrot-file-specs').textContent =
    `${res.width}x${res.height} · ${res.video_codec}/${res.audio_codec} · ${res.duration_sec}s · ${res.size_label}`;
  document.getElementById('vrot-angle-badge').textContent = '0° Delta';
  document.getElementById('vrot-current-img').src = res.current_preview;
  document.getElementById('vrot-ccw-img').src = res.ccw90_preview;
  document.getElementById('vrot-cw-img').src = res.cw90_preview;
  document.getElementById('vrot-workspace').style.display = 'grid';
  document.getElementById('btn-vrot-discard').style.display = 'inline-block';
  document.getElementById('btn-vrot-save').style.display = 'inline-block';
}

async function stepVideoRotation(direction) {
  if (!activeVideoRotateId) return;
  try {
    const res = await api.videoRotateStep(activeVideoRotateId, direction);
    if (!res || res.status !== 'success') {
      showNoticeToast((res && res.message) || 'Failed updating rotation preview.', 5000, 'error');
      return;
    }
    document.getElementById('vrot-current-img').src = res.current_preview;
    document.getElementById('vrot-ccw-img').src = res.ccw90_preview;
    document.getElementById('vrot-cw-img').src = res.cw90_preview;
    document.getElementById('vrot-angle-badge').textContent =
      res.delta_cw === 0 ? '0° Delta' : `+${res.delta_cw}° CW (${res.width}x${res.height})`;
  } catch (err) {
    showNoticeToast(`Rotation preview error: ${(err && err.message) || err}`, 5000, 'error');
  }
}

setupDropzone(
  document.getElementById('vrot-dropzone'),
  document.getElementById('vrot-file-input'),
  async (files) => {
    if (!files || files.length === 0) return;
    const file = files[0];
    const diskItem = await resolveOriginalDiskFile(file);
    if (diskItem && diskItem.path) {
      await openVideoForRotate(diskItem.path);
      return;
    }
    if (file.size > 80 * 1024 * 1024) {
      showNoticeToast(
        'Could not locate large video path on disk. Click Browse Disk Video or paste the local file path above.',
        5000,
        'warning'
      );
      return;
    }
    const up = await api.uploadTempFile(file, 'video_rotate');
    if (up && up.status === 'success' && up.path) {
      await openVideoForRotate(up.path);
    } else {
      showNoticeToast((up && up.message) || 'Video load failed', 5000, 'error');
    }
  }
);

document.getElementById('btn-vrot-load-path').addEventListener('click', () => {
  const p = document.getElementById('vrot-path-input').value.trim();
  if (p) openVideoForRotate(p);
});

document.getElementById('vrot-path-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    document.getElementById('btn-vrot-load-path').click();
  }
});

document.getElementById('btn-vrot-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(false, 'video');
  if (picked && picked.length > 0) {
    await openVideoForRotate(picked[0].path);
  }
});

document.getElementById('btn-vrot-ccw').addEventListener('click', () => stepVideoRotation('ccw'));
document.getElementById('btn-vrot-cw').addEventListener('click', () => stepVideoRotation('cw'));

document.getElementById('btn-vrot-discard').addEventListener('click', async () => {
  if (activeVideoRotateId) await api.videoRotateDiscard(activeVideoRotateId);
  resetVideoRotateScreen();
});

document.getElementById('btn-vrot-save').addEventListener('click', async () => {
  if (!activeVideoRotateId) return;
  clearInlineViewErrors();
  const saveBtn = document.getElementById('btn-vrot-save');
  saveBtn.disabled = true;
  saveBtn.textContent = 'Saving...';
  const tsk = startClientTask('Rotating Video & Trashing Original', 'Processing video...', true);
  try {
    const res = await api.videoRotateSave(activeVideoRotateId);
    if (res && res.status === 'success') {
      const modeMsg = res.lossless ? 'losslessly (-c copy)' : 'via transpose';
      await refreshTrashView();
      showNoticeToast(
        `Rotated ${res.name} ${modeMsg} (CW ${res.rotation_cw}°) — original moved to Trash`,
        5000,
        'notify',
        'Video Rotator'
      );
      resetVideoRotateScreen();
    } else {
      showNoticeToast((res && res.message) || 'Failed saving rotated video', 6000, 'error', 'Video Rotator Error');
    }
  } catch (err) {
    showNoticeToast(`Video save error: ${(err && err.message) || err}`, 6000, 'error', 'Video Rotator Error');
  } finally {
    saveBtn.disabled = false;
    saveBtn.textContent = 'Save & Trash Original';
    finishClientTask(tsk);
  }
});

// --- Feature: To MP4 (Strictly Without Re-Encode, Supports .ts / MPEG-TS + .mkv / .mov / .avi) ---
async function executeToMp4Conversion(paths) {
  if (!paths || paths.length === 0) return;
  const area = document.getElementById('mp4-results-area');
  area.style.display = 'flex';
  area.innerHTML = '<div class="empty-inline">Remuxing video stream to MP4 strictly without re-encoding (-c copy)...</div>';

  const tsk = startClientTask('Remuxing to MP4 (-c copy)', `${paths.length} video(s)`, true);
  let res;
  try {
    res = await api.videoToMp4(paths);
  } catch (err) {
    const errMsg = `MP4 remux failed: ${(err && err.message) || err}`;
    area.innerHTML = `<div class="crimson" style="font-size:12px;">${escapeHtml(errMsg)}</div>`;
    showNoticeToast(errMsg, 6000, 'error');
    return;
  } finally {
    finishClientTask(tsk);
  }
  if (!res || res.status !== 'success') {
    const errMsg = (res && res.message) || 'Conversion failed';
    area.innerHTML = `<div class="crimson" style="font-size:12px;">${escapeHtml(errMsg)}</div>`;
    showNoticeToast(errMsg, 6000, 'error');
    return;
  }

  area.innerHTML = res.results
    .map((r) => {
      if (r.status === 'success') {
        const dlUrl = `/api/media?path=${encodeURIComponent(r.output_path)}&download=1`;
        return `
        <div class="mp4-result-card">
          <div style="min-width:0;flex:1;">
            <div class="file-title">
              <span class="emerald">Converted (Stream Copy):</span> ${escapeHtml(r.output_name)}
            </div>
            <div class="path-row mono" title="${escapeHtml(r.output_path)}">${escapeHtml(r.output_path)}</div>
            <div class="mono muted" style="font-size:11px;margin-top:4px;">
              Codecs: ${escapeHtml(r.video_codec)}/${escapeHtml(r.audio_codec)} (-c copy) · ${r.orig_size_label || ''} &rarr; ${r.output_size_label || ''} · ${r.elapsed_ms}ms · Original moved to Trash
            </div>
          </div>
          <div class="header-btns">
            <a href="${dlUrl}" class="btn-secondary" style="text-decoration:none;">Download MP4</a>
          </div>
        </div>`;
      }
      return `
      <div class="mp4-result-card">
        <div style="min-width:0;flex:1;">
          <div class="file-title crimson">Skipped / Incompatible: ${escapeHtml(r.name || 'Video')}</div>
          <div class="muted" style="font-size:11px;margin-top:3px;">${escapeHtml(r.message || 'Cannot convert without re-encoding.')}</div>
        </div>
      </div>`;
    })
    .join('');

  await refreshTrashView();
  showNoticeToast('MP4 stream-copy complete; originals moved to Trash');
}

setupDropzone(
  document.getElementById('mp4-dropzone'),
  document.getElementById('mp4-file-input'),
  async (files) => {
    const tsk = startClientTask('Resolving Dropped Video(s)', `${files.length} file(s)`, true);
    const resolvedPaths = [];
    try {
      for (const f of files) {
        const up = await api.uploadTempFile(f, 'to_mp4');
        if (up.status === 'success' && up.path) resolvedPaths.push(up.path);
      }
    } finally {
      finishClientTask(tsk);
    }
    await executeToMp4Conversion(resolvedPaths);
  }
);

document.getElementById('btn-mp4-convert-path').addEventListener('click', async () => {
  const p = document.getElementById('mp4-path-input').value.trim();
  if (p) await executeToMp4Conversion([p]);
});

document.getElementById('btn-mp4-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(true, 'video');
  if (picked && picked.length > 0) {
    await executeToMp4Conversion(picked.map((x) => x.path));
  }
});

document.getElementById('btn-mp4-clear').addEventListener('click', () => {
  const area = document.getElementById('mp4-results-area');
  area.style.display = 'none';
  area.innerHTML = '';
});

// --- Feature: PDF to PNG (300 DPI, Output to <parent>/<pdf_stem>/<page_number>.png) ---
let lastPdfResults = [];

async function executePdfToPng(items) {
  if (!items || items.length === 0) return;
  const area = document.getElementById('pdf-results-area');
  area.style.display = 'flex';
  area.innerHTML = `<div class="empty-inline">Rendering ${items.length} PDF file(s) to 300 DPI PNG pages...</div>`;

  const tsk = startClientTask('PDF to PNG (300 DPI)', `${items.length} PDF(s)`, true);
  let res;
  try {
    res = await api.pdfToPng(items);
  } catch (err) {
    const errMsg = `PDF conversion failed: ${(err && err.message) || err}`;
    area.innerHTML = `<div class="crimson" style="font-size:12px;">${escapeHtml(errMsg)}</div>`;
    showNoticeToast(errMsg, 6000, 'error');
    return;
  } finally {
    finishClientTask(tsk);
  }
  if (!res || res.status !== 'success') {
    const errMsg = (res && res.message) || 'PDF conversion failed';
    area.innerHTML = `<div class="crimson" style="font-size:12px;">${escapeHtml(errMsg)}</div>`;
    showNoticeToast(errMsg, 6000, 'error');
    return;
  }

  lastPdfResults = res.results || [];
  area.innerHTML = lastPdfResults
    .map((r, rIdx) => {
      if (r.status === 'success') {
        const firstUrl =
          r.first_page_preview ||
          (r.first_page_path ? `/api/image?path=${encodeURIComponent(r.first_page_path)}` : '');
        const pageChips = (r.pages || [])
          .slice(0, 24)
          .map(
            (p) => `
              <button type="button" class="pdf-page-chip mono" data-pdf-preview-path="${escapeHtml(p.path)}" data-pdf-preview-name="${escapeHtml(p.name)}" data-pdf-preview-meta="${escapeHtml(p.size_label || '')}" title="${escapeHtml(p.path)}">
                ${escapeHtml(p.name)}
              </button>`
          )
          .join('');
        const moreNote =
          (r.pages || []).length > 24
            ? `<span class="muted mono" style="font-size:11px;align-self:center;">+${r.pages.length - 24} more</span>`
            : '';

        return `
        <div class="mp4-result-card pdf-result-card" style="flex-direction:column;align-items:stretch;">
          <div style="display:flex;align-items:center;gap:12px;min-width:0;">
            ${firstUrl ? `<img src="${firstUrl}" alt="Page 1 of ${escapeHtml(r.pdf_name)}" class="pdf-first-thumb" data-pdf-preview-path="${escapeHtml(r.first_page_path)}" data-pdf-preview-name="${escapeHtml(`${r.pdf_name} — 1.png`)}" data-pdf-preview-meta="Page 1 of ${r.page_count} · ${r.dpi} DPI" />` : ''}
            <div style="min-width:0;flex:1;">
              <div class="file-title">
                <span class="emerald">Extracted ${r.page_count} page(s):</span> ${escapeHtml(r.pdf_name)}
              </div>
              <div class="path-row mono" title="${escapeHtml(r.output_dir)}">Output Folder: ${escapeHtml(r.output_dir)}</div>
              <div class="mono muted" style="font-size:11px;margin-top:4px;">
                ${r.dpi} DPI · ${r.total_output_size_label || ''} · Engine: ${escapeHtml(r.engine || 'PDF')} · ${r.elapsed_ms}ms
              </div>
            </div>
            <div class="header-btns">
              <button type="button" class="btn-secondary" data-pdf-open-dir="${rIdx}">Open Output Dir</button>
            </div>
          </div>
          <div class="pdf-pages-strip">${pageChips}${moreNote}</div>
        </div>`;
      }
      return `
      <div class="mp4-result-card">
        <div style="min-width:0;flex:1;">
          <div class="file-title crimson">Failed: ${escapeHtml(r.name || 'PDF')}</div>
          <div class="muted" style="font-size:11px;margin-top:3px;">${escapeHtml(r.message || 'Conversion error')}</div>
        </div>
      </div>`;
    })
    .join('');

  area.querySelectorAll('[data-pdf-open-dir]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const idx = parseInt(btn.getAttribute('data-pdf-open-dir'), 10);
      const item = lastPdfResults[idx];
      if (item && item.output_dir) {
        api.openFolder(item.first_page_path || item.output_dir);
      }
    });
  });

  area.querySelectorAll('[data-pdf-preview-path]').forEach((el) => {
    el.addEventListener('click', () => {
      const p = el.getAttribute('data-pdf-preview-path');
      const name = el.getAttribute('data-pdf-preview-name') || 'Page';
      const meta = el.getAttribute('data-pdf-preview-meta') || '300 DPI PNG';
      openLightbox({
        path: p,
        fileName: name,
        meta,
        isLarger: false,
        thumb: `/api/image?path=${encodeURIComponent(p)}`,
        allowDelete: false,
      });
    });
  });

  const okCount = lastPdfResults.filter((x) => x.status === 'success').length;
  if (okCount > 0) {
    showNoticeToast(`Converted ${okCount} PDF file(s) to PNG`);
  }
}

setupDropzone(
  document.getElementById('pdf-dropzone'),
  document.getElementById('pdf-file-input'),
  async (files) => {
    const tsk = startClientTask('Loading Dropped PDF(s)', `${files.length} file(s)`, true);
    const items = [];
    try {
      for (const f of files) {
        items.push(await fileToNormalizedItem(f));
      }
    } finally {
      finishClientTask(tsk);
    }
    await executePdfToPng(items);
  }
);

document.getElementById('btn-pdf-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(true, 'pdf');
  if (picked && picked.length > 0) {
    await executePdfToPng(picked);
  }
});

document.getElementById('btn-pdf-convert-path').addEventListener('click', async () => {
  const raw = document.getElementById('pdf-path-input').value.trim();
  if (!raw) return;
  const parts = raw
    .split(/[;,]/)
    .map((s) => s.trim().replace(/^["']|["']$/g, ''))
    .filter(Boolean);
  if (parts.length > 0) {
    await executePdfToPng(parts);
  }
});

document.getElementById('pdf-path-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    document.getElementById('btn-pdf-convert-path').click();
  }
});

document.getElementById('btn-pdf-clear').addEventListener('click', () => {
  lastPdfResults = [];
  const area = document.getElementById('pdf-results-area');
  area.style.display = 'none';
  area.innerHTML = '';
});

// --- Feature: Smart Video Compressor (HEVC libx265 CRF 28 Slow -tune ssim) ---
let activeCompressSession = null;
let selectedCompressPresetId = null;
let activeCompressJobId = null;
let compressPollTimer = null;

function formatDurationClock(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  const hh = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  if (hh > 0) {
    return `${hh}:${String(mm).padStart(2, '0')}:${String(ss).padStart(2, '0')}`;
  }
  return `${mm}:${String(ss).padStart(2, '0')}`;
}

function stopCompressPolling() {
  if (compressPollTimer) {
    clearInterval(compressPollTimer);
    compressPollTimer = null;
  }
}

function resetVideoCompressScreen() {
  stopCompressPolling();
  activeCompressSession = null;
  selectedCompressPresetId = null;
  activeCompressJobId = null;

  document.getElementById('vcomp-path-input').value = '';
  document.getElementById('vcomp-file-input').value = '';
  document.getElementById('vcomp-input-stage').style.display = 'block';
  document.getElementById('vcomp-config-stage').style.display = 'none';
  document.getElementById('vcomp-progress-stage').style.display = 'none';
  document.getElementById('vcomp-review-stage').style.display = 'none';
  document.getElementById('btn-vcomp-reset').style.display = 'none';
  document.getElementById('vcomp-progress-bar').style.width = '0%';
  document.getElementById('vcomp-progress-pct').textContent = '0%';
  document.getElementById('btn-vcomp-start').disabled = false;
  const keepBothBtn = document.getElementById('btn-vcomp-keep-both');
  keepBothBtn.disabled = false;
  keepBothBtn.textContent = 'Keep Both (_compress.mp4)';
  document.getElementById('btn-vcomp-replace').disabled = false;
  document.getElementById('btn-vcomp-discard').disabled = false;
}

function selectCompressPreset(presetId) {
  if (!activeCompressSession || !activeCompressSession.presets) return;
  const preset = activeCompressSession.presets.find((p) => p.id === presetId) || activeCompressSession.presets[0];
  if (!preset) return;
  selectedCompressPresetId = preset.id;

  document.querySelectorAll('#vcomp-presets-grid .vcomp-preset-btn').forEach((btn) => {
    btn.classList.toggle('selected', btn.getAttribute('data-preset-id') === preset.id);
  });

  document.getElementById('vcomp-est-size').textContent = `~${preset.est_size_mb} MB (${preset.est_size_label})`;
  document.getElementById('vcomp-est-saved').textContent = `~${preset.est_saved_pct}% (${preset.est_saved_mb} MB saved)`;
  const fpsNote = preset.target_fps ? `fps=${preset.target_fps}` : 'keep fps';
  document.getElementById('vcomp-est-profile').textContent =
    `scale=-2:${preset.target_height} (${fpsNote}) · libx265 CRF 28 slow -tune ssim · AAC 96k`;
}

async function probeVideoForCompression(videoPath) {
  if (!videoPath) return;
  const tsk = startClientTask('Probing Video (FFprobe)', typeof videoPath === 'string' ? videoPath : 'Analyzing...', true);
  let res;
  try {
    res = await api.videoCompressProbe(videoPath);
  } catch (err) {
    showNoticeToast(`Video probe failed: ${(err && err.message) || err}`, 6000, 'error');
    return;
  } finally {
    finishClientTask(tsk);
  }
  if (!res || res.status !== 'success') {
    showNoticeToast((res && res.message) || 'Failed to inspect video with ffprobe', 6000, 'error');
    return;
  }

  activeCompressSession = res;
  document.getElementById('vcomp-file-name').textContent = res.name;
  document.getElementById('vcomp-file-path').textContent = res.path;
  document.getElementById('vcomp-tier-badge').textContent = res.tier_label || `${res.height}p`;
  document.getElementById('vcomp-meta-size').textContent = `${res.size_label} (${res.size_mb} MB)`;
  document.getElementById('vcomp-meta-res').textContent = `${res.width}x${res.height} (${res.video_codec})`;
  document.getElementById('vcomp-meta-fps').textContent = `${res.fps} fps`;
  document.getElementById('vcomp-meta-dur').textContent = `${formatDurationClock(res.duration_sec)} (${res.duration_sec}s)`;

  const grid = document.getElementById('vcomp-presets-grid');
  grid.innerHTML = (res.presets || [])
    .map(
      (p) => `
      <button type="button" class="vcomp-preset-btn" data-preset-id="${escapeHtml(p.id)}">
        <div class="vcomp-preset-title">${escapeHtml(p.label)}</div>
        <div class="vcomp-preset-sub mono">${escapeHtml(p.resolution_label)} · ${escapeHtml(p.fps_label)}</div>
        <div class="vcomp-preset-est mono">Est. ${p.est_size_mb} MB (-${p.est_saved_pct}%)</div>
      </button>`
    )
    .join('');

  grid.querySelectorAll('.vcomp-preset-btn').forEach((btn) => {
    btn.addEventListener('click', () => selectCompressPreset(btn.getAttribute('data-preset-id')));
  });

  if (res.presets && res.presets.length > 0) {
    selectCompressPreset(res.presets[0].id);
  }

  document.getElementById('vcomp-input-stage').style.display = 'none';
  document.getElementById('vcomp-config-stage').style.display = 'block';
  document.getElementById('vcomp-progress-stage').style.display = 'none';
  document.getElementById('vcomp-review-stage').style.display = 'none';
  document.getElementById('btn-vcomp-reset').style.display = 'inline-block';
}

function handleVideoCompressProgressEvent(evt) {
  if (!activeCompressJobId || evt.job_id !== activeCompressJobId) return;
  const pct = Math.max(0, Math.min(100, Number(evt.pct) || 0));
  document.getElementById('vcomp-progress-bar').style.width = `${pct}%`;
  document.getElementById('vcomp-progress-pct').textContent = `${pct.toFixed(1)}%`;
  document.getElementById('vcomp-progress-label').textContent = evt.message || 'Encoding H.265 (-tune ssim)...';
  const cur = formatDurationClock(evt.current_sec || 0);
  const tot = formatDurationClock(evt.duration_sec || 0);
  const spd = evt.speed ? ` · Speed ${evt.speed}` : '';
  document.getElementById('vcomp-progress-detail').textContent = `Time ${cur} / ${tot}${spd}`;
}

function handleVideoCompressDoneEvent(evt) {
  if (!activeCompressJobId || evt.job_id !== activeCompressJobId) return;
  stopCompressPolling();

  if (evt.status === 'completed' && evt.result) {
    const r = evt.result;
    document.getElementById('vcomp-progress-stage').style.display = 'none';
    document.getElementById('vcomp-review-stage').style.display = 'flex';
    document.getElementById('vcomp-review-subtitle').textContent =
      `${r.output_name || r.orig_name} · Preset ${r.preset_label} (${r.target_resolution}, ${r.target_fps_label}) · Finished in ${r.elapsed_sec}s`;
    document.getElementById('vcomp-rev-orig').textContent = `${r.orig_size_label} (${r.orig_size_mb} MB)`;
    document.getElementById('vcomp-rev-comp').textContent = `${r.compressed_size_label} (${r.compressed_size_mb} MB)`;
    const savedSign = r.saved_bytes >= 0 ? '' : '+';
    const savedWord = r.saved_bytes >= 0 ? 'saved' : 'larger';
    document.getElementById('vcomp-rev-saved').textContent =
      `${savedSign}${Math.abs(r.saved_mb)} MB (${savedSign}${Math.abs(r.saved_pct)}% ${savedWord})`;
    const keepBtn = document.getElementById('btn-vcomp-keep-both');
    if (keepBtn && r.output_name) {
      keepBtn.textContent = `Keep Both (${r.output_name})`;
    }
    return;
  }

  if (evt.status === 'cancelled') {
    showNoticeToast('Compression cancelled', 2200);
    resetVideoCompressScreen();
    return;
  }

  showNoticeToast(evt.message || 'Compression failed', 3600);
  document.getElementById('vcomp-progress-stage').style.display = 'none';
  document.getElementById('vcomp-config-stage').style.display = 'block';
  document.getElementById('btn-vcomp-start').disabled = false;
  activeCompressJobId = null;
}

async function startVideoCompressionJob() {
  if (!activeCompressSession || !selectedCompressPresetId) return;
  const startBtn = document.getElementById('btn-vcomp-start');
  startBtn.disabled = true;

  const res = await api.videoCompressStart(activeCompressSession.session_id, selectedCompressPresetId);
  if (!res || res.status !== 'started') {
    startBtn.disabled = false;
    showNoticeToast((res && res.message) || 'Failed to start FFmpeg compression', 3200);
    return;
  }

  activeCompressJobId = res.job_id;
  document.getElementById('vcomp-config-stage').style.display = 'none';
  document.getElementById('vcomp-progress-stage').style.display = 'flex';
  document.getElementById('vcomp-progress-bar').style.width = '1%';
  document.getElementById('vcomp-progress-pct').textContent = '0.0%';
  const genName = res.output_name || 'compressed output';
  document.getElementById('vcomp-progress-label').textContent =
    `Generating ${genName} · ${res.preset ? res.preset.label : ''} (libx265 -tune ssim)...`;
  document.getElementById('vcomp-progress-detail').textContent = res.output_path || 'Streaming FFmpeg progress...';

  stopCompressPolling();
  compressPollTimer = setInterval(async () => {
    if (!activeCompressJobId) {
      stopCompressPolling();
      return;
    }
    try {
      const st = await api.videoCompressStatus(activeCompressJobId);
      if (!st || st.status === 'error' && !st.job_id) return;
      if (st.status === 'running') {
        handleVideoCompressProgressEvent(st);
      } else if (st.status === 'completed' || st.status === 'cancelled' || st.status === 'error') {
        handleVideoCompressDoneEvent(st);
      }
    } catch (_err) {
      // Transient polling error ignored while SSE/next tick catches up
    }
  }, 550);
}

async function finalizeVideoCompressChoice(action) {
  if (!activeCompressJobId) return;
  document.getElementById('btn-vcomp-keep-both').disabled = true;
  document.getElementById('btn-vcomp-replace').disabled = true;
  document.getElementById('btn-vcomp-discard').disabled = true;

  const res = await api.videoCompressAction(activeCompressJobId, action);
  if (res && res.status === 'success') {
    showNoticeToast(res.toast || (action === 'replace' ? 'Replaced!' : action === 'keep_both' ? 'Saved!' : 'Discarded!'), 2400);
    if (action === 'replace') {
      await refreshTrashView();
    }
    resetVideoCompressScreen();
  } else {
    document.getElementById('btn-vcomp-keep-both').disabled = false;
    document.getElementById('btn-vcomp-replace').disabled = false;
    document.getElementById('btn-vcomp-discard').disabled = false;
    showNoticeToast((res && res.message) || 'File action failed', 3200);
  }
}

setupDropzone(
  document.getElementById('vcomp-dropzone'),
  document.getElementById('vcomp-file-input'),
  async (files) => {
    if (!files || files.length === 0) return;
    // Resolve original on-disk file directly — never copy video into a temp folder
    const diskItem = await resolveOriginalDiskFile(files[0]);
    if (diskItem && diskItem.path) {
      await probeVideoForCompression(diskItem.path);
    } else {
      showNoticeToast(
        'Could not locate original file path on disk (browser hid path). Enter the local path above or click Browse Disk Video.',
        4500
      );
    }
  }
);

document.getElementById('btn-vcomp-load-path').addEventListener('click', () => {
  const p = document.getElementById('vcomp-path-input').value.trim();
  if (p) probeVideoForCompression(p);
});

document.getElementById('vcomp-path-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    document.getElementById('btn-vcomp-load-path').click();
  }
});

document.getElementById('btn-vcomp-browse').addEventListener('click', async () => {
  const picked = await api.pickFiles(false, 'video');
  if (picked && picked.length > 0) {
    await probeVideoForCompression(picked[0].path);
  }
});

document.getElementById('btn-vcomp-reset').addEventListener('click', async () => {
  if (activeCompressJobId) {
    await api.videoCompressCancel(activeCompressJobId);
  }
  resetVideoCompressScreen();
});

document.getElementById('btn-vcomp-start').addEventListener('click', startVideoCompressionJob);

document.getElementById('btn-vcomp-cancel').addEventListener('click', async () => {
  if (activeCompressJobId) {
    await api.videoCompressCancel(activeCompressJobId);
  }
  resetVideoCompressScreen();
  showNoticeToast('Compression cancelled', 2000);
});

document.getElementById('btn-vcomp-keep-both').addEventListener('click', () => finalizeVideoCompressChoice('keep_both'));
document.getElementById('btn-vcomp-replace').addEventListener('click', () => finalizeVideoCompressChoice('replace'));
document.getElementById('btn-vcomp-discard').addEventListener('click', () => finalizeVideoCompressChoice('discard'));

// --- Feature: QR Code (2-Pane Split: Text -> QR + Copy Image & QR Image/Camera -> Text) ---
let currentQrDataUrl = '';
let qrDebounceTimer = null;
let qrCameraStream = null;
let qrScanRafId = null;

async function generateQrNow() {
  const text = document.getElementById('qr-text-input').value;
  const ecc = document.getElementById('qr-ecc-select').value || 'M';
  const imgEl = document.getElementById('qr-preview-img');
  const emptyEl = document.getElementById('qr-preview-empty');
  const metaEl = document.getElementById('qr-gen-meta');
  const copyBtn = document.getElementById('btn-qr-copy-img');
  const dlLink = document.getElementById('btn-qr-download-img');

  if (!text.trim()) {
    currentQrDataUrl = '';
    imgEl.style.display = 'none';
    imgEl.src = '';
    emptyEl.style.display = 'block';
    metaEl.textContent = '';
    copyBtn.disabled = true;
    dlLink.style.display = 'none';
    return;
  }

  const res = await api.qrGenerate(text, ecc);
  if (!res || res.status !== 'success') {
    metaEl.textContent = (res && res.message) || 'QR generation failed';
    return;
  }

  currentQrDataUrl = res.data_url;
  imgEl.src = res.data_url;
  imgEl.style.display = 'block';
  emptyEl.style.display = 'none';
  metaEl.textContent = `Version ${res.version} · ECC ${res.ecc} · ${res.width}x${res.height} PNG (${res.size_label})`;
  copyBtn.disabled = false;
  dlLink.href = res.data_url;
  dlLink.style.display = 'inline-block';
}

document.getElementById('qr-text-input').addEventListener('input', () => {
  clearTimeout(qrDebounceTimer);
  qrDebounceTimer = setTimeout(generateQrNow, 180);
});

document.getElementById('qr-ecc-select').addEventListener('change', generateQrNow);
document.getElementById('btn-qr-generate').addEventListener('click', generateQrNow);

document.getElementById('btn-qr-clear-gen').addEventListener('click', () => {
  document.getElementById('qr-text-input').value = '';
  generateQrNow();
});

async function dataUrlToPngBlob(dataUrl) {
  const res = await fetch(dataUrl);
  return res.blob();
}

document.getElementById('btn-qr-copy-img').addEventListener('click', async () => {
  if (!currentQrDataUrl) return;
  const btn = document.getElementById('btn-qr-copy-img');
  const origLabel = btn.textContent;
  btn.disabled = true;

  let copied = false;
  // 1. Try browser Clipboard API (works in HTTPS/localhost browsers for pasting into Discord/MS Paint)
  if (navigator.clipboard && window.ClipboardItem) {
    try {
      const blob = await dataUrlToPngBlob(currentQrDataUrl);
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
      copied = true;
    } catch (_err) {
      copied = false;
    }
  }

  // 2. Fallback to native OS clipboard bridge (Windows WinForms / macOS / Linux xclip/wl-copy)
  if (!copied) {
    try {
      const res = await api.qrCopyImage(currentQrDataUrl);
      if (res && res.status === 'success') {
        copied = true;
      }
    } catch (_err) {
      copied = false;
    }
  }

  btn.disabled = false;
  if (copied) {
    btn.textContent = 'Copied to Clipboard!';
    showNoticeToast('QR image copied to clipboard — ready to paste (Ctrl+V)', 2400);
    setTimeout(() => {
      btn.textContent = origLabel;
    }, 1600);
  } else {
    showNoticeToast('Clipboard blocked by browser context — use Download PNG or desktop app', 3200);
  }
});

function setQrDecodedResult(text, sourceLabel) {
  const outEl = document.getElementById('qr-decoded-output');
  const statusEl = document.getElementById('qr-decode-status');
  const copyBtn = document.getElementById('btn-qr-copy-text');

  if (text) {
    outEl.value = text;
    statusEl.textContent = `Decoded via ${sourceLabel}`;
    statusEl.className = 'mono emerald';
    copyBtn.disabled = false;
    showNoticeToast('QR code decoded!');
  } else {
    statusEl.textContent = sourceLabel || 'No QR code detected';
    statusEl.className = 'mono amber';
  }
}

async function decodeQrFromImageElement(imgEl) {
  const canvas = document.getElementById('qr-scan-canvas');
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  const w = imgEl.naturalWidth || imgEl.videoWidth || imgEl.width;
  const h = imgEl.naturalHeight || imgEl.videoHeight || imgEl.height;
  if (!w || !h) return null;

  canvas.width = w;
  canvas.height = h;
  ctx.drawImage(imgEl, 0, 0, w, h);

  if (typeof window.jsQR === 'function') {
    const imgData = ctx.getImageData(0, 0, w, h);
    const code = window.jsQR(imgData.data, w, h, { inversionAttempts: 'attemptBoth' });
    if (code && code.data) {
      return { text: code.data, engine: 'jsQR' };
    }
  }

  if (typeof window.BarcodeDetector === 'function') {
    try {
      const detector = new window.BarcodeDetector({ formats: ['qr_code'] });
      const codes = await detector.detect(canvas);
      if (codes && codes.length > 0 && codes[0].rawValue) {
        return { text: codes[0].rawValue, engine: 'BarcodeDetector' };
      }
    } catch (_err) {
      // Ignore unsupported detector error
    }
  }
  return null;
}

async function decodeQrFromFile(file) {
  if (!file) return;
  document.getElementById('qr-decode-status').textContent = `Scanning ${file.name}...`;
  document.getElementById('qr-decode-status').className = 'mono muted';

  // Fast client-side decode via canvas + jsQR
  try {
    const objUrl = URL.createObjectURL(file);
    const decodedClient = await new Promise((resolve) => {
      const img = new Image();
      img.onload = async () => {
        const res = await decodeQrFromImageElement(img);
        URL.revokeObjectURL(objUrl);
        resolve(res);
      };
      img.onerror = () => {
        URL.revokeObjectURL(objUrl);
        resolve(null);
      };
      img.src = objUrl;
    });
    if (decodedClient && decodedClient.text) {
      setQrDecodedResult(decodedClient.text, decodedClient.engine);
      return;
    }
  } catch (_err) {
    // Fall through to Python backend decoder
  }

  // Backend fallback (handles non-browser formats or native disk files)
  const item = await fileToNormalizedItem(file);
  const res = await api.qrDecode(item);
  if (res && res.status === 'success' && res.text) {
    setQrDecodedResult(res.text, res.engine || 'backend');
  } else {
    setQrDecodedResult('', (res && res.message) || 'No QR code detected in image');
  }
}

function stopQrCamera() {
  if (qrScanRafId) {
    cancelAnimationFrame(qrScanRafId);
    qrScanRafId = null;
  }
  if (qrCameraStream) {
    qrCameraStream.getTracks().forEach((tr) => tr.stop());
    qrCameraStream = null;
  }
  const video = document.getElementById('qr-camera-video');
  if (video) video.srcObject = null;
  const wrap = document.getElementById('qr-camera-wrap');
  if (wrap) wrap.style.display = 'none';
  const toggleBtn = document.getElementById('btn-qr-camera-toggle');
  if (toggleBtn) toggleBtn.textContent = 'Open Camera';
}

async function startQrCamera() {
  if (qrCameraStream) {
    stopQrCamera();
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showNoticeToast('Camera API unavailable in this browser context', 3000);
    return;
  }

  const wrap = document.getElementById('qr-camera-wrap');
  const video = document.getElementById('qr-camera-video');
  const statusEl = document.getElementById('qr-camera-status');
  const toggleBtn = document.getElementById('btn-qr-camera-toggle');

  try {
    qrCameraStream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: 'environment', width: { ideal: 1280 }, height: { ideal: 720 } },
      audio: false,
    });
    video.srcObject = qrCameraStream;
    await video.play();
    wrap.style.display = 'flex';
    toggleBtn.textContent = 'Close Camera';
    statusEl.textContent = 'Scanning live camera feed...';

    const scanLoop = async () => {
      if (!qrCameraStream) return;
      if (video.readyState >= 2) {
        const found = await decodeQrFromImageElement(video);
        if (found && found.text) {
          setQrDecodedResult(found.text, `Camera (${found.engine})`);
          stopQrCamera();
          return;
        }
      }
      qrScanRafId = requestAnimationFrame(scanLoop);
    };
    qrScanRafId = requestAnimationFrame(scanLoop);
  } catch (err) {
    stopQrCamera();
    showNoticeToast(`Camera access failed: ${err.message || err}`, 3200);
  }
}

setupDropzone(
  document.getElementById('qr-decode-dropzone'),
  document.getElementById('qr-decode-file-input'),
  async (files) => {
    if (files && files.length > 0) {
      await decodeQrFromFile(files[0]);
    }
  }
);

document.getElementById('btn-qr-browse-img').addEventListener('click', async () => {
  const picked = await api.pickFiles(false, 'image');
  if (picked && picked.length > 0) {
    const res = await api.qrDecode(picked[0]);
    if (res && res.status === 'success' && res.text) {
      setQrDecodedResult(res.text, res.engine || 'backend');
    } else {
      setQrDecodedResult('', (res && res.message) || 'No QR code detected');
    }
  }
});

document.getElementById('btn-qr-camera-toggle').addEventListener('click', startQrCamera);
document.getElementById('btn-qr-camera-stop').addEventListener('click', stopQrCamera);

document.addEventListener('paste', async (e) => {
  const qrView = document.getElementById('view-qr-tools');
  if (!qrView || !qrView.classList.contains('active')) return;
  const items = (e.clipboardData && e.clipboardData.items) || [];
  for (const it of items) {
    if (it.type && it.type.startsWith('image/')) {
      const f = it.getAsFile();
      if (f) {
        e.preventDefault();
        await decodeQrFromFile(f);
        break;
      }
    }
  }
});

document.getElementById('btn-qr-copy-text').addEventListener('click', async () => {
  const val = document.getElementById('qr-decoded-output').value;
  if (!val) return;
  try {
    await navigator.clipboard.writeText(val);
    showNoticeToast('Decoded text copied to clipboard!');
  } catch (_err) {
    const el = document.getElementById('qr-decoded-output');
    el.select();
    document.execCommand('copy');
    showNoticeToast('Decoded text copied!');
  }
});

document.getElementById('btn-qr-clear-dec').addEventListener('click', () => {
  document.getElementById('qr-decoded-output').value = '';
  document.getElementById('qr-decode-status').textContent = 'Waiting for QR input';
  document.getElementById('qr-decode-status').className = 'mono muted';
  document.getElementById('btn-qr-copy-text').disabled = true;
});

// --- Feature: Settings Tab (Human-Readable JSON) & Session Log ---
function applySettingsToUi(settings) {
  appSettings = settings;
  rowsPerPage = settings.rows_per_page || 30;
  document.getElementById('threshold-display').textContent = `Min similarity: ${settings.min_similarity_percent}%`;
  document.getElementById('merge-tol-label').textContent = `${settings.merge_error_tolerance_percent}%`;
  document.getElementById('bulk-merge-tol-label').textContent = `${settings.merge_error_tolerance_percent}%`;
  document.getElementById('trim-thresh-label').textContent = `±${settings.border_color_tolerance}`;
  document.getElementById('jpg-quality-label').textContent = `${settings.jpg_quality || 80}%`;
  document.getElementById('settings-json-preview').textContent = JSON.stringify(settings, null, 2);
  if (bulkLastResult) {
    renderBulkResultsPage();
  }
}

function loadSettingsIntoForm() {
  document.getElementById('set-min-similarity').value = appSettings.min_similarity_percent;
  document.getElementById('set-merge-tolerance').value = appSettings.merge_error_tolerance_percent;
  document.getElementById('set-border-tolerance').value = appSettings.border_color_tolerance;
  document.getElementById('set-jpg-quality').value = appSettings.jpg_quality ?? 80;
  document.getElementById('set-log-level').value = appSettings.log_level || 'DEBUG';
  document.getElementById('set-rows-per-page').value = appSettings.rows_per_page;
  document.getElementById('set-trash-dir').value = appSettings.trash_directory;
  document.getElementById('settings-json-preview').textContent = JSON.stringify(appSettings, null, 2);
}

async function refreshSessionLog() {
  const info = await api.getLogInfo(80);
  document.getElementById('log-file-path').textContent = `${info.log_file || './log'} [${info.level || 'DEBUG'}]`;
  document.getElementById('session-log-preview').textContent = (info.lines || []).join('\n') || '(No log entries yet)';
}

document.getElementById('btn-refresh-log').addEventListener('click', refreshSessionLog);

document.getElementById('btn-settings-save').addEventListener('click', async () => {
  const payload = {
    min_similarity_percent: parseInt(document.getElementById('set-min-similarity').value, 10),
    merge_error_tolerance_percent: parseFloat(document.getElementById('set-merge-tolerance').value),
    border_color_tolerance: parseInt(document.getElementById('set-border-tolerance').value, 10),
    jpg_quality: parseInt(document.getElementById('set-jpg-quality').value, 10),
    log_level: document.getElementById('set-log-level').value,
    rows_per_page: parseInt(document.getElementById('set-rows-per-page').value, 10),
    trash_directory: document.getElementById('set-trash-dir').value.trim() || 'trash',
  };
  const updated = await api.updateSettings(payload);
  applySettingsToUi(updated);
  loadSettingsIntoForm();
  await refreshSessionLog();
  if (hasCompared) await loadActivePage();
  showNoticeToast('Saved settings.json');
});

document.getElementById('btn-settings-reset').addEventListener('click', async () => {
  const reset = await api.resetSettings();
  applySettingsToUi(reset);
  loadSettingsIntoForm();
  await refreshSessionLog();
  if (hasCompared) await loadActivePage();
  showNoticeToast('Restored default settings.json');
});

// --- Lightbox & Directory Inspector ---
function hexToBits(hexStr) {
  const padded = String(hexStr || '').padStart(16, '0').slice(0, 16);
  const bits = [];
  for (let i = 0; i < padded.length; i++) {
    const n = parseInt(padded[i], 16) || 0;
    bits.push((n >> 3) & 1, (n >> 2) & 1, (n >> 1) & 1, n & 1);
  }
  return bits;
}

function openLightbox({
  path,
  fileName,
  meta,
  isLarger,
  isIdentical = false,
  thumb,
  similarity,
  hammingDistance,
  dhash,
  partnerDhash,
  allowDelete,
}) {
  activeLightboxPath = path;
  document.getElementById('lightbox-title').textContent = `Image Inspector — ${fileName}`;
  document.getElementById('lightbox-path').textContent = path;
  document.getElementById('lightbox-img').src = isPyWebView()
    ? (thumb || '')
    : `/api/image?path=${encodeURIComponent(path)}`;
  document.getElementById('lightbox-meta').innerHTML = `${escapeHtml(meta)} ${
    isIdentical
      ? '<span class="tag-identical">(Identical)</span>'
      : isLarger
        ? '<span class="emerald">(Larger)</span>'
        : ''
  }`;

  const simWrap = document.getElementById('lightbox-sim-wrap');
  const dhashWrap = document.getElementById('lightbox-dhash-wrap');
  if (typeof similarity === 'number') {
    simWrap.style.display = 'block';
    dhashWrap.style.display = 'block';
    document.getElementById('lightbox-sim').textContent = `${similarity}% similarity (${hammingDistance} bit delta)`;
    document.getElementById('lightbox-dhash-hex').textContent = `dHash: ${dhash}`;
    const bitsA = hexToBits(dhash);
    const bitsB = hexToBits(partnerDhash || dhash);
    document.getElementById('lightbox-dhash-grid').innerHTML = bitsA
      .map((b, i) => `<div class="dhash-cell ${b !== bitsB[i] ? 'diff' : b === 1 ? 'on' : 'off'}"></div>`)
      .join('');
  } else {
    simWrap.style.display = 'none';
    dhashWrap.style.display = 'none';
  }

  document.getElementById('lightbox-delete').style.display = allowDelete ? 'inline-block' : 'none';
  document.getElementById('lightbox-modal').style.display = 'flex';
}

function closeLightbox() {
  document.getElementById('lightbox-modal').style.display = 'none';
}
document.getElementById('lightbox-close').addEventListener('click', closeLightbox);
document.getElementById('lightbox-close-btn').addEventListener('click', closeLightbox);
document.getElementById('lightbox-delete').addEventListener('click', () => {
  if (activeLightboxPath) {
    const p = activeLightboxPath;
    closeLightbox();
    triggerSoftDelete(p, null);
  }
});

function openDirInspector(fullPath) {
  const parts = fullPath.split(/[\\/]+/).filter(Boolean);
  document.getElementById('dir-tree').innerHTML = parts
    .map((seg, idx) => {
      const isLast = idx === parts.length - 1;
      return `<div style="padding-left: ${idx * 14}px; color: ${isLast ? 'var(--text-primary)' : 'var(--text-muted)'}; font-weight: ${
        isLast ? '600' : '400'
      };">${escapeHtml(seg)}</div>`;
    })
    .join('');
  document.getElementById('dir-modal').style.display = 'flex';
}

function closeDirModal() {
  document.getElementById('dir-modal').style.display = 'none';
}
document.getElementById('dir-close').addEventListener('click', closeDirModal);
document.getElementById('dir-close-btn').addEventListener('click', closeDirModal);

// --- Initialization ---
async function initApp() {
  document.querySelectorAll('.all-image-accept').forEach((inp) => {
    inp.setAttribute('accept', ALL_IMAGE_ACCEPT);
  });
  const [settings, initialTasks] = await Promise.all([
    api.getSettings(),
    api.getTasks().catch(() => []),
    syncEthoraxTheme(),
  ]);
  applySettingsToUi(settings);
  backendTasks = Array.isArray(initialTasks) ? initialTasks : [];
  renderSidebarTasks();

  const revealPyWebViewControls = () => {
    if (!isPyWebView()) return;
    document.querySelectorAll('.pywebview-only').forEach((btn) => {
      btn.style.display = 'inline-block';
    });
    syncEthoraxTheme();
  };

  if (isPyWebView()) {
    revealPyWebViewControls();
  } else if (window.location.protocol.startsWith('http')) {
    const es = new EventSource('/api/events');
    es.onmessage = (evt) => {
      window.handleBackendUpdate(evt.data);
    };
  }
  window.addEventListener('pywebviewready', revealPyWebViewControls);

  refreshTrashView();

  // Support deep-linking a specific tab (e.g. from Ethorax via internal/gui.py --tab qr-tools)
  try {
    const params = new URLSearchParams(window.location.search);
    const reqTab = params.get('tab');
    if (reqTab && VIEW_TITLES[reqTab]) {
      switchView(reqTab);
    }
  } catch (_err) {
    // Ignore invalid URL query params
  }
}

// --- Before / After Split View Image Comparison Component ---
const splitCompareState = {
  open: false,
  splitPct: 50,
  zoom: 1.0,
  baseWidth: 800,
  baseHeight: 600,
  swapped: false,
  row: null,
  dimsA: { w: 0, h: 0 },
  dimsB: { w: 0, h: 0 },
  urlA: '',
  urlB: '',
  draggingSplit: false,
  panning: false,
  panStartX: 0,
  panStartY: 0,
  panScrollLeft: 0,
  panScrollTop: 0,
  spaceHeld: false,
  openToken: 0,
};

function parseMetaDimensions(metaStr) {
  const m = String(metaStr || '').match(/(\d+)\s*x\s*(\d+)/i);
  if (!m) return { w: 0, h: 0 };
  return { w: parseInt(m[1], 10) || 0, h: parseInt(m[2], 10) || 0 };
}

function getLargerBaseResolution(dimsA, dimsB) {
  const areaA = (dimsA.w || 0) * (dimsA.h || 0);
  const areaB = (dimsB.w || 0) * (dimsB.h || 0);
  if (areaB > areaA && dimsB.w > 0 && dimsB.h > 0) {
    return { w: dimsB.w, h: dimsB.h };
  }
  if (dimsA.w > 0 && dimsA.h > 0) {
    return { w: dimsA.w, h: dimsA.h };
  }
  if (dimsB.w > 0 && dimsB.h > 0) {
    return { w: dimsB.w, h: dimsB.h };
  }
  return { w: 800, h: 600 };
}

function setSplitPercent(pct) {
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  splitCompareState.splitPct = clamped;
  const topImg = document.getElementById('split-img-top');
  const divider = document.getElementById('split-divider');
  if (topImg) {
    topImg.style.clipPath = `inset(0 ${(100 - clamped).toFixed(3)}% 0 0)`;
  }
  if (divider) {
    divider.style.left = `${clamped.toFixed(3)}%`;
    divider.setAttribute('aria-valuenow', String(Math.round(clamped)));
  }
}

function applySplitStageDimensions() {
  const stage = document.getElementById('split-stage');
  const zoomBtn100 = document.getElementById('btn-split-zoom-100');
  if (!stage) return;
  const w = Math.max(1, Math.round(splitCompareState.baseWidth * splitCompareState.zoom));
  const h = Math.max(1, Math.round(splitCompareState.baseHeight * splitCompareState.zoom));
  stage.style.width = `${w}px`;
  stage.style.height = `${h}px`;
  if (zoomBtn100) {
    zoomBtn100.textContent = `${Math.round(splitCompareState.zoom * 100)}%`;
  }
}

function setSplitZoom(nextZoom, focalClientX = null, focalClientY = null) {
  const viewport = document.getElementById('split-viewport');
  const stage = document.getElementById('split-stage');
  if (!viewport || !stage) return;

  const clamped = Math.max(0.1, Math.min(8.0, Number(nextZoom) || 1.0));
  const oldZoom = splitCompareState.zoom;
  if (Math.abs(clamped - oldZoom) < 0.0001) {
    applySplitStageDimensions();
    return;
  }

  let relX = 0.5;
  let relY = 0.5;
  let offsetInVpX = viewport.clientWidth / 2;
  let offsetInVpY = viewport.clientHeight / 2;

  if (focalClientX !== null && focalClientY !== null) {
    const vpRect = viewport.getBoundingClientRect();
    const stRect = stage.getBoundingClientRect();
    offsetInVpX = focalClientX - vpRect.left;
    offsetInVpY = focalClientY - vpRect.top;
    if (stRect.width > 0 && stRect.height > 0) {
      relX = Math.max(0, Math.min(1, (focalClientX - stRect.left) / stRect.width));
      relY = Math.max(0, Math.min(1, (focalClientY - stRect.top) / stRect.height));
    }
  }

  splitCompareState.zoom = clamped;
  applySplitStageDimensions();

  const newStRect = stage.getBoundingClientRect();
  const vpRectAfter = viewport.getBoundingClientRect();
  const targetLeftInVp = (newStRect.left - vpRectAfter.left) + viewport.scrollLeft + (relX * newStRect.width);
  const targetTopInVp = (newStRect.top - vpRectAfter.top) + viewport.scrollTop + (relY * newStRect.height);
  viewport.scrollLeft = Math.max(0, targetLeftInVp - offsetInVpX);
  viewport.scrollTop = Math.max(0, targetTopInVp - offsetInVpY);
}

function fitSplitZoomToViewport() {
  const viewport = document.getElementById('split-viewport');
  if (!viewport) return;
  const availW = Math.max(120, viewport.clientWidth - 48);
  const availH = Math.max(120, viewport.clientHeight - 48);
  const scaleW = availW / Math.max(1, splitCompareState.baseWidth);
  const scaleH = availH / Math.max(1, splitCompareState.baseHeight);
  const fitScale = Math.max(0.1, Math.min(1.0, Math.min(scaleW, scaleH)));
  setSplitZoom(fitScale);
}

function renderSplitCompareImagesAndLabels() {
  const row = splitCompareState.row;
  if (!row) return;

  const leftIsA = !splitCompareState.swapped;
  const leftName = leftIsA ? row.file_name_a : row.file_name_b;
  const rightName = leftIsA ? row.file_name_b : row.file_name_a;
  const leftPath = leftIsA ? row.path_a : row.path_b;
  const rightPath = leftIsA ? row.path_b : row.path_a;
  const leftDims = leftIsA ? splitCompareState.dimsA : splitCompareState.dimsB;
  const rightDims = leftIsA ? splitCompareState.dimsB : splitCompareState.dimsA;
  const leftUrl = leftIsA ? splitCompareState.urlA : splitCompareState.urlB;
  const rightUrl = leftIsA ? splitCompareState.urlB : splitCompareState.urlA;

  const lblLeft = document.getElementById('split-label-left');
  const lblRight = document.getElementById('split-label-right');
  const imgTop = document.getElementById('split-img-top');
  const imgBottom = document.getElementById('split-img-bottom');

  const leftDimTag = leftDims.w > 0 ? ` (${leftDims.w}x${leftDims.h})` : '';
  const rightDimTag = rightDims.w > 0 ? ` (${rightDims.w}x${rightDims.h})` : '';

  lblLeft.textContent = `${leftIsA ? 'A' : 'B'} · ${leftName}${leftDimTag}`;
  lblLeft.title = leftPath;
  lblRight.textContent = `${leftIsA ? 'B' : 'A'} · ${rightName}${rightDimTag}`;
  lblRight.title = rightPath;

  imgTop.src = leftUrl;
  imgBottom.src = rightUrl;
}

async function openSplitCompare(row) {
  if (!row) return;
  const token = ++splitCompareState.openToken;
  splitCompareState.open = true;
  splitCompareState.row = row;
  splitCompareState.swapped = false;
  splitCompareState.splitPct = 50;
  splitCompareState.zoom = 1.0;

  const dimsA = parseMetaDimensions(row.meta_a);
  const dimsB = parseMetaDimensions(row.meta_b);
  splitCompareState.dimsA = dimsA;
  splitCompareState.dimsB = dimsB;

  const baseRes = getLargerBaseResolution(dimsA, dimsB);
  splitCompareState.baseWidth = baseRes.w;
  splitCompareState.baseHeight = baseRes.h;

  splitCompareState.urlA = isPyWebView()
    ? (row.thumb_a || '')
    : `/api/image?path=${encodeURIComponent(row.path_a)}`;
  splitCompareState.urlB = isPyWebView()
    ? (row.thumb_b || '')
    : `/api/image?path=${encodeURIComponent(row.path_b)}`;

  const orientNote = row.orientation_label ? ` · ${row.orientation_label}` : '';
  document.getElementById('split-sim-badge').textContent =
    `${row.similarity}% match (${row.hamming_distance === 0 ? 'Exact' : `${row.hamming_distance}-bit diff`})${orientNote}`;
  document.getElementById('split-base-res').textContent =
    `100% Base: ${baseRes.w}x${baseRes.h}`;

  renderSplitCompareImagesAndLabels();
  applySplitStageDimensions();
  setSplitPercent(50);

  const modal = document.getElementById('split-compare-modal');
  modal.style.display = 'flex';
  const viewport = document.getElementById('split-viewport');
  if (viewport) {
    viewport.scrollLeft = 0;
    viewport.scrollTop = 0;
    viewport.focus();
  }

  // Upgrade to full-resolution image data URLs in pywebview mode so 100% zoom renders 1:1 native pixels
  if (isPyWebView()) {
    Promise.all([
      api.getImageDataUrl(row.path_a).catch(() => null),
      api.getImageDataUrl(row.path_b).catch(() => null),
    ]).then(([resA, resB]) => {
      if (!splitCompareState.open || splitCompareState.openToken !== token) return;
      if (resA && resA.status === 'success' && resA.data_url) {
        splitCompareState.urlA = resA.data_url;
      }
      if (resB && resB.status === 'success' && resB.data_url) {
        splitCompareState.urlB = resB.data_url;
      }
      renderSplitCompareImagesAndLabels();
    });
  }
}

function closeSplitCompare() {
  if (!splitCompareState.open) return;
  splitCompareState.open = false;
  splitCompareState.draggingSplit = false;
  splitCompareState.panning = false;
  const stage = document.getElementById('split-stage');
  if (stage) stage.classList.remove('dragging');
  document.getElementById('split-compare-modal').style.display = 'none';
}

function updateSplitFromClientX(clientX) {
  const stage = document.getElementById('split-stage');
  if (!stage) return;
  const rect = stage.getBoundingClientRect();
  if (rect.width <= 0) return;
  const pct = ((clientX - rect.left) / rect.width) * 100;
  setSplitPercent(pct);
}

(function bindSplitCompareEvents() {
  const modal = document.getElementById('split-compare-modal');
  const viewport = document.getElementById('split-viewport');
  const stage = document.getElementById('split-stage');

  document.getElementById('split-close').addEventListener('click', closeSplitCompare);
  modal.addEventListener('click', (e) => {
    if (e.target === modal) {
      closeSplitCompare();
    }
  });

  document.getElementById('btn-split-swap').addEventListener('click', () => {
    splitCompareState.swapped = !splitCompareState.swapped;
    renderSplitCompareImagesAndLabels();
  });

  document.getElementById('btn-split-zoom-in').addEventListener('click', () => {
    setSplitZoom(splitCompareState.zoom * 1.25);
  });

  document.getElementById('btn-split-zoom-out').addEventListener('click', () => {
    setSplitZoom(splitCompareState.zoom / 1.25);
  });

  document.getElementById('btn-split-zoom-100').addEventListener('click', () => {
    setSplitZoom(1.0);
  });

  document.getElementById('btn-split-zoom-fit').addEventListener('click', () => {
    fitSplitZoomToViewport();
  });

  // Mouse scroll wheel zooms smoothly around cursor (100% default = 1 image pixel : 1 screen pixel)
  viewport.addEventListener(
    'wheel',
    (e) => {
      if (!splitCompareState.open) return;
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
      setSplitZoom(splitCompareState.zoom * factor, e.clientX, e.clientY);
    },
    { passive: false }
  );

  // Smooth mouse & touch dragging + click-to-jump on stage/handle; Space+drag or middle-drag pans viewport
  stage.addEventListener('pointerdown', (e) => {
    if (!splitCompareState.open) return;
    if (e.button === 1 || (e.button === 0 && splitCompareState.spaceHeld)) {
      e.preventDefault();
      splitCompareState.panning = true;
      splitCompareState.panStartX = e.clientX;
      splitCompareState.panStartY = e.clientY;
      splitCompareState.panScrollLeft = viewport.scrollLeft;
      splitCompareState.panScrollTop = viewport.scrollTop;
      stage.setPointerCapture(e.pointerId);
      return;
    }

    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    splitCompareState.draggingSplit = true;
    stage.classList.add('dragging');
    stage.setPointerCapture(e.pointerId);
    updateSplitFromClientX(e.clientX);
  });

  stage.addEventListener('pointermove', (e) => {
    if (splitCompareState.panning) {
      viewport.scrollLeft = splitCompareState.panScrollLeft - (e.clientX - splitCompareState.panStartX);
      viewport.scrollTop = splitCompareState.panScrollTop - (e.clientY - splitCompareState.panStartY);
      return;
    }
    if (splitCompareState.draggingSplit) {
      updateSplitFromClientX(e.clientX);
    }
  });

  function endSplitPointer(e) {
    if (splitCompareState.panning) {
      splitCompareState.panning = false;
    }
    if (splitCompareState.draggingSplit) {
      splitCompareState.draggingSplit = false;
      stage.classList.remove('dragging');
    }
    if (e && e.pointerId !== undefined && stage.hasPointerCapture(e.pointerId)) {
      try {
        stage.releasePointerCapture(e.pointerId);
      } catch (_err) {
        // Ignore already-released pointer
      }
    }
  }

  stage.addEventListener('pointerup', endSplitPointer);
  stage.addEventListener('pointercancel', endSplitPointer);

  document.addEventListener('keydown', (e) => {
    if (!splitCompareState.open) return;

    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      closeSplitCompare();
      return;
    }

    if (e.code === 'Space') {
      splitCompareState.spaceHeld = true;
      return;
    }

    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      const step = e.shiftKey ? 0.5 : (e.ctrlKey || e.altKey ? 10 : 2);
      setSplitPercent(splitCompareState.splitPct - step);
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      const step = e.shiftKey ? 0.5 : (e.ctrlKey || e.altKey ? 10 : 2);
      setSplitPercent(splitCompareState.splitPct + step);
    } else if (e.key === '+' || e.key === '=') {
      e.preventDefault();
      setSplitZoom(splitCompareState.zoom * 1.25);
    } else if (e.key === '-' || e.key === '_') {
      e.preventDefault();
      setSplitZoom(splitCompareState.zoom / 1.25);
    } else if (e.key === '0') {
      e.preventDefault();
      setSplitZoom(1.0);
    }
  });

  document.addEventListener('keyup', (e) => {
    if (e.code === 'Space') {
      splitCompareState.spaceHeld = false;
    }
  });
})();

window.addEventListener('DOMContentLoaded', initApp);
