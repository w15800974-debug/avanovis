/* Avanovis (آوانویس) — Frontend Controller (Zero external deps, WebKit2GTK native IPC bridge) */

(() => {
  "use strict";

  const state = {
    app: {},
    config: {},
    history: [],
    devices: [],
    diagnostics: {},
    presets: { openai: {}, gemini_cleanup: [], gemini_thinking_map: {}, suggested_vocab: [] },
    recState: "idle",
    recStartedAt: 0,
    recTimerId: null,
    waveLevels: new Array(36).fill(0.08),
    liveEntry: null,
    liveVariant: "cleaned",
    liveRawDraft: "",
    liveCleanedDraft: "",
    fileEntry: null,
    fileVariant: "cleaned",
    historyFilter: "all",
    historyQuery: "",
    capturingShortcut: false,
    reqSeq: 1,
    pendingRpc: new Map(),
    themeMedia: window.matchMedia("(prefers-color-scheme: dark)"),
  };

  // --- IPC Bridge (Tauri v2 Native Rust Backend) ---
  function callBackend(action, payload = {}) {
    const core = window.__TAURI__ && window.__TAURI__.core;
    if (core && core.invoke) {
      return core
        .invoke("avanovis_rpc", { action, payload })
        .catch((err) => ({ ok: false, error: String(err) }));
    }
    return Promise.resolve({ ok: false, error: "ارتباط با هسته Tauri برقرار نیست." });
  }

  function handleBackendEvent({ event, payload }) {
    if (event === "rpc_response") {
      const cb = state.pendingRpc.get(payload.reqId);
      if (cb) {
        state.pendingRpc.delete(payload.reqId);
        cb(payload.result);
      }
      return;
    }
    if (event === "state") {
      setRecState(payload.state);
    } else if (event === "audio_level") {
      pushWaveLevel(payload.level || 0);
    } else if (event === "live_reset") {
      state.liveEntry = null;
      state.liveRawDraft = "";
      state.liveCleanedDraft = "";
      $("live-editor").value = "";
      $("live-meta-bar").classList.add("hidden");
      $("interim-text").textContent = "";
      $("interim-bar").classList.add("hidden");
      renderLiveEditorView();
    } else if (event === "live_interim") {
      const txt = (payload.text || "").trim();
      $("interim-text").textContent = txt;
      $("interim-bar").classList.toggle("hidden", !txt);
    } else if (event === "live_final") {
      state.liveRawDraft = payload.text || "";
      $("interim-text").textContent = "";
      $("interim-bar").classList.add("hidden");
      if (!state.liveEntry) {
        $("live-editor").value = state.liveRawDraft;
      }
    } else if (event === "live_cancelled") {
      $("interim-bar").classList.add("hidden");
      toast("ضبط لغو شد.", "info");
    } else if (event === "transcription_complete") {
      const entry = payload.entry;
      if (entry) {
        upsertHistory(entry);
        if (entry.source === "live") {
          loadLiveEntry(entry);
        } else {
          loadFileEntry(entry);
        }
        renderHistory();
      }
    } else if (event === "file_progress") {
      handleFileProgress(payload);
    } else if (event === "diagnostics") {
      state.diagnostics = payload || {};
      renderDiagnostics();
    } else if (event === "config_updated") {
      if (payload && payload.config) {
        state.config = payload.config;
        syncUiFromConfig();
      }
    } else if (event === "navigate") {
      if (payload && payload.tab) switchTab(payload.tab);
    } else if (event === "toast") {
      toast(payload.message || "", payload.kind || "info");
    }
  }
  window.__avanovisReceive = handleBackendEvent;

  // --- Helpers ---
  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(message, kind = "info") {
    if (!message) return;
    const box = $("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 220);
    }, kind === "error" ? 5000 : 3200);
  }

  function formatDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function formatTimestamp(ts) {
    if (!ts) return "";
    try {
      return new Date(ts * 1000).toLocaleString("fa-IR", {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return new Date(ts * 1000).toLocaleString();
    }
  }

  function formatShortcutLabel(accel) {
    if (!accel) return "تنظیم نشده";
    const superName = state.app.platform === "win32" ? "Win + " : "Super + ";
    return accel
      .replace(/<Primary>|<Control>|<Ctrl>/g, "Ctrl + ")
      .replace(/<Super>|<Meta>/g, superName)
      .replace(/<Win>/g, "Win + ")
      .replace(/<Alt>/g, "Alt + ")
      .replace(/<Shift>/g, "Shift + ")
      .split("+")
      .map((s) => s.trim())
      .filter(Boolean)
      .map((p, i, arr) => (i === arr.length - 1 ? (p.length === 1 ? p.toUpperCase() : p.charAt(0).toUpperCase() + p.slice(1)) : p))
      .join(" + ");
  }

  function wordDiffHtml(rawText, cleanText) {
    const a = String(rawText || "").trim().split(/\s+/).filter(Boolean);
    const b = String(cleanText || "").trim().split(/\s+/).filter(Boolean);
    if (!a.length && !b.length) return "";
    // Cap matrix size for very long transcripts
    if (a.length * b.length > 220000) {
      return `<div style="margin-bottom:8px;color:var(--text-soft)">متن بسیار طولانی است — نمایش کنار هم:</div>` +
        `<div style="margin-bottom:10px"><strong>خام:</strong> ${escapeHtml(rawText)}</div>` +
        `<div><strong>تمیز‌شده:</strong> ${escapeHtml(cleanText)}</div>`;
    }
    const m = a.length, n = b.length;
    const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
    for (let i = m - 1; i >= 0; i--) {
      for (let j = n - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const out = [];
    let i = 0, j = 0;
    while (i < m && j < n) {
      if (a[i] === b[j]) {
        out.push(escapeHtml(a[i]));
        i++; j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        out.push(`<span class="diff-del">${escapeHtml(a[i])}</span>`);
        i++;
      } else {
        out.push(`<span class="diff-ins">${escapeHtml(b[j])}</span>`);
        j++;
      }
    }
    while (i < m) out.push(`<span class="diff-del">${escapeHtml(a[i++])}</span>`);
    while (j < n) out.push(`<span class="diff-ins">${escapeHtml(b[j++])}</span>`);
    return out.join(" ");
  }

  // --- Theme ---
  function applyTheme(mode) {
    const m = mode || "system";
    const resolved = m === "system" ? (state.themeMedia.matches ? "dark" : "light") : m;
    document.documentElement.setAttribute("data-theme", resolved);
    const labels = { system: "پوسته: سیستم", dark: "پوسته: تیره", light: "پوسته: روشن" };
    $("theme-cycle-label").textContent = labels[m] || labels.system;
  }

  state.themeMedia.addEventListener("change", () => {
    if ((state.config.theme || "system") === "system") applyTheme("system");
  });

  // --- Navigation ---
  function switchTab(tab) {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("is-active", b.dataset.tab === tab));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("is-active", p.id === `tab-${tab}`));
    if (tab === "history") renderHistory();
    if (tab === "settings") renderDiagnostics();
  }

  // --- Waveform Canvas ---
  function pushWaveLevel(level) {
    state.waveLevels.shift();
    state.waveLevels.push(Math.max(0.06, Math.min(1, level)));
    drawWaveform();
  }

  function drawWaveform() {
    const canvas = $("waveform-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width, h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    const count = state.waveLevels.length;
    const step = w / count;
    const barW = Math.max(4, step - 6);
    const active = state.recState === "recording" || state.recState === "connecting";
    ctx.fillStyle = state.recState === "recording" ? "#f43f5e" : state.recState === "connecting" ? "#f59e0b" : "#38bdf8";

    for (let i = 0; i < count; i++) {
      const val = active ? state.waveLevels[i] : 0.08 + 0.05 * Math.sin(i * 0.45);
      const bh = Math.max(4, val * (h - 14));
      const x = i * step + (step - barW) / 2;
      const y = (h - bh) / 2;
      ctx.globalAlpha = active ? 0.4 + 0.6 * val : 0.25;
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(x, y, barW, bh, 4) : ctx.rect(x, y, barW, bh);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  // --- Recording State ---
  function setRecState(recState) {
    state.recState = recState;
    const pill = $("global-status-pill");
    pill.className = `status-pill is-${recState}`;
    const statusMap = {
      idle: "آماده ضبط",
      connecting: "در حال اتصال...",
      recording: "در حال ضبط صدا",
      cleaning: "در حال تمیزکاری...",
    };
    $("global-status-text").textContent = statusMap[recState] || "آماده ضبط";

    const btn = $("btn-record-main");
    const ring = $("record-ring");
    btn.classList.toggle("is-recording", recState === "recording" || recState === "connecting");
    btn.classList.toggle("is-busy", recState === "cleaning");
    ring.classList.toggle("is-recording", recState === "recording");
    $("btn-record-cancel").classList.toggle("hidden", recState !== "recording" && recState !== "connecting");

    const labelMap = {
      idle: "برای شروع ضبط کلیک کنید",
      connecting: "در حال اتصال به Gemini Live...",
      recording: "در حال گوش دادن — برای توقف و درج کلیک کنید",
      cleaning: "در حال نهایی‌سازی و تمیزکاری متن...",
    };
    $("record-state-label").textContent = labelMap[recState] || "";

    if (recState === "connecting" || recState === "recording") {
      if (!state.recTimerId) {
        state.recStartedAt = Date.now();
        $("record-timer").textContent = "00:00";
        state.recTimerId = setInterval(() => {
          $("record-timer").textContent = formatDuration((Date.now() - state.recStartedAt) / 1000);
        }, 250);
      }
    } else {
      if (state.recTimerId) {
        clearInterval(state.recTimerId);
        state.recTimerId = null;
      }
      if (recState === "idle") {
        state.waveLevels.fill(0.08);
        drawWaveform();
      }
    }
  }

  // --- Live Entry Rendering ---
  function loadLiveEntry(entry) {
    state.liveEntry = entry;
    state.liveRawDraft = entry.raw_text || "";
    state.liveCleanedDraft = entry.cleaned_text || "";
    state.liveVariant = entry.active_variant === "cleaned" && entry.cleaned_text ? "cleaned" : "raw";
    renderLiveEditorView();
  }

  function renderLiveEditorView() {
    const hasClean = Boolean(state.liveCleanedDraft);
    const active = state.liveVariant;

    document.querySelectorAll("#live-variant-tabs button").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.variant === active);
      if (b.dataset.variant === "cleaned" || b.dataset.variant === "diff") {
        b.disabled = !hasClean;
      }
    });

    const editor = $("live-editor");
    const diffView = $("live-diff-view");
    if (active === "diff" && hasClean) {
      editor.classList.add("hidden");
      diffView.classList.remove("hidden");
      diffView.innerHTML = wordDiffHtml(state.liveRawDraft, state.liveCleanedDraft);
    } else {
      diffView.classList.add("hidden");
      editor.classList.remove("hidden");
      editor.value = active === "cleaned" && hasClean ? state.liveCleanedDraft : state.liveRawDraft;
    }

    $("btn-live-revert").classList.toggle("hidden", !(hasClean && active !== "raw"));

    const metaBar = $("live-meta-bar");
    const meta = (state.liveEntry && state.liveEntry.cleanup_meta) || {};
    const chips = [];
    if (state.liveEntry && state.liveEntry.model) {
      chips.push(`تشخیص گفتار: <b dir="ltr">${escapeHtml(state.liveEntry.model)}</b>`);
    }
    if (meta.model) {
      const prov = meta.provider === "openai_compat" ? "OpenAI-Compat" : "Gemini";
      chips.push(`تمیزکاری: ${prov} / <b dir="ltr">${escapeHtml(meta.model)}</b>`);
      if (meta.thinking_level && meta.thinking_level !== "default") {
        chips.push(`تفکر: <b dir="ltr">${escapeHtml(meta.thinking_level)}</b>`);
      }
      if (meta.duration_ms) {
        chips.push(`زمان: ${meta.duration_ms}ms`);
      }
    }
    if (chips.length) {
      metaBar.innerHTML = chips.map((c) => `<span>${c}</span>`).join("");
      metaBar.classList.remove("hidden");
    } else {
      metaBar.classList.add("hidden");
    }
  }

  // --- File Transcription ---
  function handleFileProgress(payload) {
    const box = $("file-progress-box");
    if (payload.status === "working") {
      box.classList.remove("hidden");
      $("file-progress-title").textContent = payload.filename ? `در حال پردازش: ${payload.filename}` : "در حال پردازش...";
      $("file-progress-msg").textContent = payload.message || "";
    } else if (payload.status === "done") {
      box.classList.add("hidden");
      if (payload.entry) loadFileEntry(payload.entry);
      toast("تبدیل فایل صوتی با موفقیت انجام شد.", "success");
    } else if (payload.status === "error") {
      box.classList.add("hidden");
      toast(payload.message || "خطا در تبدیل فایل.", "error");
    }
  }

  function loadFileEntry(entry) {
    state.fileEntry = entry;
    $("file-result-card").classList.remove("hidden");
    $("file-result-name").textContent = entry.filename ? `نتیجه تبدیل: ${entry.filename}` : "نتیجه تبدیل فایل";
    state.fileVariant = entry.active_variant === "cleaned" && entry.cleaned_text ? "cleaned" : "raw";
    renderFileEditorView();
  }

  function renderFileEditorView() {
    const e = state.fileEntry;
    if (!e) return;
    const hasClean = Boolean(e.cleaned_text);
    const active = state.fileVariant;

    document.querySelectorAll("#file-variant-tabs button").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.variant === active);
      if (b.dataset.variant === "cleaned" || b.dataset.variant === "diff") b.disabled = !hasClean;
    });

    const editor = $("file-editor");
    const diffView = $("file-diff-view");
    if (active === "diff" && hasClean) {
      editor.classList.add("hidden");
      diffView.classList.remove("hidden");
      diffView.innerHTML = wordDiffHtml(e.raw_text, e.cleaned_text);
    } else {
      diffView.classList.add("hidden");
      editor.classList.remove("hidden");
      editor.value = active === "cleaned" && hasClean ? e.cleaned_text : e.raw_text;
    }

    $("btn-file-revert").classList.toggle("hidden", !(hasClean && active !== "raw"));

    const segBox = $("file-segments-box");
    const segs = (e.segments || []).filter((s) => s.text || s.speaker);
    if (segs.length && segs.some((s) => s.speaker)) {
      segBox.innerHTML = segs
        .map(
          (s) =>
            `<div class="segment-row"><span class="segment-spk" dir="ltr">${escapeHtml(s.speaker || "spk")}</span><span>${escapeHtml(s.text)}</span></div>`
        )
        .join("");
      segBox.classList.remove("hidden");
    } else {
      segBox.classList.add("hidden");
    }
  }

  // --- History ---
  function upsertHistory(entry) {
    const idx = state.history.findIndex((x) => x.id === entry.id);
    if (idx >= 0) state.history[idx] = entry;
    else state.history.unshift(entry);
    updateHistoryBadge();
  }

  function updateHistoryBadge() {
    const badge = $("history-count-badge");
    badge.textContent = String(state.history.length);
    badge.classList.toggle("hidden", state.history.length === 0);
  }

  function renderHistory() {
    const list = $("history-list");
    const q = state.historyQuery.trim().toLowerCase();
    const filtered = state.history.filter((item) => {
      if (state.historyFilter !== "all" && item.source !== state.historyFilter) return false;
      if (q) {
        const hay = `${item.raw_text || ""} ${item.cleaned_text || ""} ${item.filename || ""}`.toLowerCase();
        return hay.includes(q);
      }
      return true;
    });

    if (!filtered.length) {
      list.innerHTML = `<div class="card history-empty">موردی در تاریخچه پیدا نشد.</div>`;
      return;
    }

    list.innerHTML = filtered
      .map((item) => {
        const hasClean = Boolean(item.cleaned_text);
        const showingClean = hasClean && item.active_variant === "cleaned";
        const bodyText = showingClean ? item.cleaned_text : item.raw_text;
        const srcTag =
          item.source === "file"
            ? `<span class="tag file">فایل: ${escapeHtml(item.filename || "صوتی")}</span>`
            : `<span class="tag live">ضبط زنده</span>`;
        const cleanTag = hasClean
          ? `<span class="tag clean">${showingClean ? "تمیز‌شده" : "نمایش خام (قابل بازگشت)"}</span>`
          : `<span class="tag">متن خام</span>`;
        const durTag = item.duration_sec ? `<span class="tag" dir="ltr">${formatDuration(item.duration_sec)}</span>` : "";
        return `
          <div class="card history-item" data-id="${escapeHtml(item.id)}">
            <div class="history-item-head">
              <div class="history-tags">
                ${srcTag}${cleanTag}${durTag}
                <span class="tag">${escapeHtml(formatTimestamp(item.created_at))}</span>
              </div>
              <div class="action-group">
                ${
                  hasClean
                    ? `<button class="ghost-btn compact-btn act-toggle-var" data-id="${escapeHtml(item.id)}" data-next="${showingClean ? "raw" : "cleaned"}">${showingClean ? "نمایش خام" : "نمایش تمیز"}</button>`
                    : ""
                }
                <button class="secondary-btn compact-btn act-copy" data-id="${escapeHtml(item.id)}">کپی</button>
                <button class="ghost-btn compact-btn act-open" data-id="${escapeHtml(item.id)}">باز کردن</button>
                <button class="danger-ghost-btn compact-btn act-del" data-id="${escapeHtml(item.id)}">حذف</button>
              </div>
            </div>
            <p class="history-text" dir="auto">${escapeHtml(bodyText)}</p>
          </div>`;
      })
      .join("");

    list.querySelectorAll(".act-copy").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const it = state.history.find((x) => x.id === btn.dataset.id);
        if (!it) return;
        const txt = it.active_variant === "cleaned" && it.cleaned_text ? it.cleaned_text : it.raw_text;
        await callBackend("copy_text", { text: txt });
        toast("متن کپی شد.", "success");
      })
    );
    list.querySelectorAll(".act-toggle-var").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const res = await callBackend("switch_variant", { id: btn.dataset.id, variant: btn.dataset.next });
        if (res.ok && res.entry) {
          upsertHistory(res.entry);
          renderHistory();
        }
      })
    );
    list.querySelectorAll(".act-open").forEach((btn) =>
      btn.addEventListener("click", () => {
        const it = state.history.find((x) => x.id === btn.dataset.id);
        if (!it) return;
        if (it.source === "file") {
          loadFileEntry(it);
          switchTab("file");
        } else {
          loadLiveEntry(it);
          switchTab("live");
        }
      })
    );
    list.querySelectorAll(".act-del").forEach((btn) =>
      btn.addEventListener("click", async () => {
        await callBackend("delete_history", { id: btn.dataset.id });
        state.history = state.history.filter((x) => x.id !== btn.dataset.id);
        updateHistoryBadge();
        renderHistory();
      })
    );
  }

  // --- Config Sync to UI ---
  function syncUiFromConfig() {
    const c = state.config;
    applyTheme(c.theme || "system");

    $("apikey-banner").classList.toggle("hidden", Boolean((c.gemini_api_key || "").trim()));
    $("sidebar-shortcut-kbd").textContent = c.global_shortcut_enabled
      ? formatShortcutLabel(c.global_shortcut)
      : "غیرفعال";

    // Cleanup quick toggles on live page & cleanup page
    $("live-toggle-fix-en").checked = Boolean(c.cleanup_fix_english);
    $("live-toggle-clean").checked = Boolean(c.cleanup_clean_text);
    $("cleanup-fix-english").checked = Boolean(c.cleanup_fix_english);
    $("cleanup-clean-text").checked = Boolean(c.cleanup_clean_text);

    // Live header chip
    const prov = c.cleanup_provider || "gemini";
    const activeModel =
      prov === "openai_compat"
        ? c.cleanup_openai_model || "OpenAI-Compat"
        : c.cleanup_gemini_model || "gemini-helium";
    $("live-cleanup-model-label").textContent =
      !c.cleanup_fix_english && !c.cleanup_clean_text ? "خاموش" : activeModel;

    // Provider UI
    document.querySelectorAll(".provider-card").forEach((card) =>
      card.classList.toggle("is-active", card.dataset.provider === prov)
    );
    $("cleanup-gemini-box").classList.toggle("hidden", prov !== "gemini");
    $("cleanup-openai-box").classList.toggle("hidden", prov !== "openai_compat");

    $("cleanup-gemini-model").value = c.cleanup_gemini_model || "gemini-helium";
    $("cleanup-gemini-api-key").value = c.cleanup_gemini_api_key || "";
    const presetSel = $("cleanup-gemini-preset");
    const matchingPreset = state.presets.gemini_cleanup.some((p) => p.id === c.cleanup_gemini_model);
    presetSel.value = matchingPreset ? c.cleanup_gemini_model : "custom";
    setSegmentedValue("cleanup-gemini-thinking", c.cleanup_gemini_thinking || "low");
    updateGeminiThinkingHint();

    $("cleanup-openai-base-url").value = c.cleanup_openai_base_url || "";
    $("cleanup-openai-api-key").value = c.cleanup_openai_api_key || "";
    $("cleanup-openai-model").value = c.cleanup_openai_model || "";
    setSegmentedValue("cleanup-openai-reasoning", c.cleanup_openai_reasoning || "default");
    highlightOpenAiPreset(c.cleanup_openai_preset || "9router");

    // Settings
    $("cfg-gemini-api-key").value = c.gemini_api_key || "";
    $("cfg-stt-language-mode").value = c.stt_language_mode || "auto";
    $("cfg-stt-live-mode").value = c.stt_live_mode || "VERBATIM";
    $("file-mode-select").value = c.stt_file_mode || "verbatim";
    $("file-diarization-toggle").checked = Boolean(c.stt_file_diarization);
    $("file-diarization-toggle").disabled = (c.stt_file_mode || "verbatim") === "smart";

    $("cfg-global-shortcut").value = c.global_shortcut || "<Super><Alt>r";
    $("cfg-global-shortcut-enabled").checked = Boolean(c.global_shortcut_enabled);
    $("cfg-auto-paste").checked = Boolean(c.auto_paste);
    $("cfg-win-input-method").value = c.win_input_method || "unicode";
    $("cfg-paste-mode").value = c.paste_mode || "ctrl_v";
    $("cfg-copy-to-clipboard").checked = Boolean(c.copy_to_clipboard);
    $("cfg-restore-clipboard").checked = Boolean(c.restore_clipboard);
    $("cfg-auto-clean-dictation").checked = Boolean(c.auto_clean_on_dictation);
    $("cfg-show-floating-pill").checked = Boolean(c.show_floating_pill);
    $("cfg-overlay-pinned").checked = Boolean(c.overlay_pinned !== false);
    $("cfg-minimize-to-tray").checked = Boolean(c.minimize_to_tray);
    $("cfg-autostart").checked = Boolean(c.autostart);
    $("cfg-notify-complete").checked = Boolean(c.notify_on_complete);

    renderDevices();
    renderVocabChips();
    renderDiagnostics();
    refreshAllCustomSelects();
  }

  // --- Custom Themed Dropdowns (bulletproof Dark/Light across WebKit2GTK & WebView2) ---
  const customSelectMap = new WeakMap();

  function closeAllCustomSelects(except = null) {
    document.querySelectorAll(".custom-select.is-open").forEach((el) => {
      if (el !== except) el.classList.remove("is-open", "open-up");
    });
  }

  function refreshCustomSelect(sel) {
    if (!sel) return;
    const api = customSelectMap.get(sel);
    if (api) api.sync();
  }

  function refreshAllCustomSelects() {
    document.querySelectorAll("select").forEach((sel) => refreshCustomSelect(sel));
  }

  function enhanceSelects() {
    document.querySelectorAll("select").forEach((sel) => {
      if (customSelectMap.has(sel)) {
        refreshCustomSelect(sel);
        return;
      }
      const wrapper = document.createElement("div");
      wrapper.className = "custom-select";
      sel.parentNode.insertBefore(wrapper, sel);
      wrapper.appendChild(sel);
      sel.classList.add("native-select-hidden");
      sel.tabIndex = -1;

      const trigger = document.createElement("button");
      trigger.type = "button";
      trigger.className = "custom-select-trigger";
      trigger.setAttribute("aria-haspopup", "listbox");
      trigger.setAttribute("aria-expanded", "false");
      trigger.innerHTML =
        `<span class="custom-select-label" dir="auto"></span>` +
        `<svg class="custom-select-chevron" viewBox="0 0 24 24"><path d="M7.41 8.59 12 13.17l4.59-4.58L18 10l-6 6-6-6 1.41-1.41Z"/></svg>`;
      const labelSpan = trigger.querySelector(".custom-select-label");

      const menu = document.createElement("div");
      menu.className = "custom-select-menu";
      menu.setAttribute("role", "listbox");

      wrapper.appendChild(trigger);
      wrapper.appendChild(menu);

      let focusedIdx = -1;

      function sync() {
        const opts = Array.from(sel.options);
        const curIdx = sel.selectedIndex;
        const curOpt = curIdx >= 0 ? opts[curIdx] : null;
        labelSpan.textContent = curOpt ? curOpt.textContent : "انتخاب کنید...";
        trigger.disabled = Boolean(sel.disabled);
        menu.innerHTML = "";
        opts.forEach((opt, idx) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "custom-select-option";
          btn.setAttribute("role", "option");
          btn.disabled = Boolean(opt.disabled);
          if (idx === curIdx) {
            btn.classList.add("is-selected");
            btn.setAttribute("aria-selected", "true");
          }
          btn.innerHTML = `<span dir="auto">${escapeHtml(opt.textContent)}</span><span class="custom-select-check">✓</span>`;
          btn.addEventListener("click", (e) => {
            e.stopPropagation();
            if (opt.disabled) return;
            sel.value = opt.value;
            sel.dispatchEvent(new Event("change", { bubbles: true }));
            wrapper.classList.remove("is-open", "open-up");
            trigger.setAttribute("aria-expanded", "false");
            sync();
          });
          menu.appendChild(btn);
        });
      }

      function toggleOpen() {
        if (sel.disabled) return;
        const willOpen = !wrapper.classList.contains("is-open");
        closeAllCustomSelects(wrapper);
        if (!willOpen) {
          wrapper.classList.remove("is-open", "open-up");
          trigger.setAttribute("aria-expanded", "false");
          return;
        }
        sync();
        const rect = trigger.getBoundingClientRect();
        const spaceBelow = window.innerHeight - rect.bottom;
        wrapper.classList.toggle("open-up", spaceBelow < 220 && rect.top > 220);
        wrapper.classList.add("is-open");
        trigger.setAttribute("aria-expanded", "true");
        focusedIdx = Math.max(0, sel.selectedIndex);
        highlightFocused();
      }

      function highlightFocused() {
        const items = Array.from(menu.querySelectorAll(".custom-select-option"));
        items.forEach((it, idx) => it.classList.toggle("is-focused", idx === focusedIdx));
        if (items[focusedIdx]) items[focusedIdx].scrollIntoView({ block: "nearest" });
      }

      trigger.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleOpen();
      });
      trigger.addEventListener("keydown", (e) => {
        const items = Array.from(menu.querySelectorAll(".custom-select-option"));
        if (e.key === "Escape") {
          wrapper.classList.remove("is-open", "open-up");
          trigger.setAttribute("aria-expanded", "false");
          return;
        }
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          if (!wrapper.classList.contains("is-open")) {
            toggleOpen();
            return;
          }
          const delta = e.key === "ArrowDown" ? 1 : -1;
          focusedIdx = Math.max(0, Math.min(items.length - 1, focusedIdx + delta));
          highlightFocused();
        } else if (e.key === "Enter" || e.key === " ") {
          if (wrapper.classList.contains("is-open") && items[focusedIdx]) {
            e.preventDefault();
            items[focusedIdx].click();
          }
        }
      });

      sel.addEventListener("change", sync);
      const obs = new MutationObserver(sync);
      obs.observe(sel, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "selected"] });

      customSelectMap.set(sel, { sync });
      sync();
    });

    if (!window.__avanovisSelectGlobalWired) {
      window.__avanovisSelectGlobalWired = true;
      document.addEventListener("click", () => closeAllCustomSelects(null));
      window.addEventListener("keydown", (e) => {
        if (e.key === "Escape") closeAllCustomSelects(null);
      });
    }
  }

  function setSegmentedValue(containerId, level) {
    document.querySelectorAll(`#${containerId} button`).forEach((b) =>
      b.classList.toggle("is-active", b.dataset.level === level)
    );
  }

  function getSegmentedValue(containerId, fallback = "default") {
    const active = document.querySelector(`#${containerId} button.is-active`);
    return active ? active.dataset.level : fallback;
  }

  function updateGeminiThinkingHint() {
    const model = $("cleanup-gemini-model").value.trim() || "gemini-helium";
    const allowed = state.presets.gemini_thinking_map[model];
    const hint = $("gemini-thinking-hint");
    if (allowed) {
      hint.textContent = `سطوح پشتیبانی‌شده برای ${model}: ${allowed.join(" / ")}`;
      document.querySelectorAll("#cleanup-gemini-thinking button").forEach((b) => {
        const lvl = b.dataset.level;
        b.disabled = lvl !== "default" && !allowed.includes(lvl);
      });
    } else {
      hint.textContent = "مدل سفارشی — در صورت عدم پشتیبانی از thinking_level، خودکار بدون آن ارسال می‌شود.";
      document.querySelectorAll("#cleanup-gemini-thinking button").forEach((b) => (b.disabled = false));
    }
  }

  function populatePresets() {
    const gSel = $("cleanup-gemini-preset");
    gSel.innerHTML =
      state.presets.gemini_cleanup.map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.label)}</option>`).join("") +
      `<option value="custom">مدل سفارشی...</option>`;

    const chipBox = $("openai-preset-chips");
    chipBox.innerHTML = Object.entries(state.presets.openai)
      .map(
        ([id, p]) =>
          `<button class="chip-btn" data-preset="${escapeHtml(id)}">${escapeHtml(p.label)}</button>`
      )
      .join("");
    chipBox.querySelectorAll(".chip-btn").forEach((btn) =>
      btn.addEventListener("click", () => {
        const id = btn.dataset.preset;
        const p = state.presets.openai[id];
        if (!p) return;
        state.config.cleanup_openai_preset = id;
        if (p.base_url) $("cleanup-openai-base-url").value = p.base_url;
        highlightOpenAiPreset(id);
      })
    );
  }

  function highlightOpenAiPreset(id) {
    document.querySelectorAll("#openai-preset-chips .chip-btn").forEach((b) =>
      b.classList.toggle("is-active", b.dataset.preset === id)
    );
    const p = state.presets.openai[id];
    $("openai-preset-hint").textContent = p ? p.hint : "";
  }

  function renderDevices() {
    const sel = $("cfg-mic-device");
    sel.innerHTML = state.devices
      .map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.label)}</option>`)
      .join("");
    sel.value = state.config.mic_device || "";
    refreshCustomSelect(sel);
  }

  function renderVocabChips() {
    const list = state.config.stt_custom_vocabulary || [];
    const box = $("vocab-chips");
    box.innerHTML = list
      .map(
        (term, i) =>
          `<span class="vocab-chip" dir="ltr">${escapeHtml(term)}<button data-idx="${i}" title="حذف">×</button></span>`
      )
      .join("");
    box.querySelectorAll("button").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.idx);
        const next = [...(state.config.stt_custom_vocabulary || [])];
        next.splice(idx, 1);
        await savePatch({ stt_custom_vocabulary: next });
      })
    );
  }

  function renderDiagnostics() {
    const d = state.diagnostics || {};
    const isWin = d.platform === "win32" || state.app.platform === "win32";
    $("cli-cmd-code").textContent = d.cli_command || "avanovis --toggle-record";
    $("lbl-autostart").textContent = isWin
      ? "اجرای خودکار هنگام ورود به ویندوز"
      : "اجرای خودکار هنگام ورود به اوبونتو";
    $("lbl-system-wide-title").textContent = isWin
      ? "شورتکات سراسری و درج مستقیم در ویندوز"
      : "شورتکات سراسری و درج مستقیم در Wayland";
    $("btn-apply-shortcut").textContent = isWin ? "ثبت در ویندوز" : "ثبت در GNOME";
    $("cli-hint-row").classList.toggle("hidden", isWin);

    $("win-input-method-field").style.display = isWin ? "flex" : "none";
    const winMethod = $("cfg-win-input-method").value || state.config.win_input_method || "unicode";
    $("paste-mode-field").style.display = !isWin || winMethod === "clipboard_paste" ? "flex" : "none";

    const badges = [];
    if (isWin) {
      badges.push(`<span class="diag-badge ok">سیستم: Windows 10/11 (Tauri v2)</span>`);
      badges.push(`<span class="diag-badge ok">ضبط صدا: WASAPI (cpal + Resampler)</span>`);
      badges.push(`<span class="diag-badge ok">کلیپ‌بورد: Win32 Unicode</span>`);
      badges.push(
        d.win_hotkey_bound
          ? `<span class="diag-badge ok">شورتکات ویندوز: ثبت‌شده</span>`
          : `<span class="diag-badge warn">شورتکات ویندوز: ثبت‌نشده</span>`
      );
      badges.push(
        winMethod === "clipboard_paste"
          ? `<span class="diag-badge ok">درج خودکار: کلیپ‌بورد + پیست</span>`
          : `<span class="diag-badge ok">درج خودکار: تایپ مستقیم یونیکد</span>`
      );
      $("diag-badges").innerHTML = badges.join("");
      $("btn-authorize-portal").classList.add("hidden");
      $("diag-tip").textContent =
        "در ویندوز، تایپ مستقیم یونیکد مستقل از چیدمان صفحه‌کلید فعال است. اگر در برنامه‌ای خاص خوب کار نکرد، روش را به «کلیپ‌بورد + پیست» تغییر دهید.";
      return;
    }

    badges.push(
      d.session_type === "wayland"
        ? `<span class="diag-badge ok">نشست: Wayland</span>`
        : `<span class="diag-badge ok">نشست: ${escapeHtml(d.session_type || "نامشخص")}</span>`
    );
    badges.push(
      d.pw_record || d.arecord
        ? `<span class="diag-badge ok">ضبط صدا: ${d.pw_record ? "PipeWire" : "ALSA"}</span>`
        : `<span class="diag-badge err">ابزار ضبط صدا پیدا نشد</span>`
    );
    badges.push(
      d.wl_copy || d.xclip
        ? `<span class="diag-badge ok">کلیپ‌بورد: ${d.wl_copy ? "wl-copy" : "xclip"}</span>`
        : `<span class="diag-badge err">ابزار کلیپ‌بورد پیدا نشد</span>`
    );
    if (d.gnome_shortcut && d.gnome_shortcut.supported) {
      badges.push(
        d.gnome_shortcut.bound
          ? `<span class="diag-badge ok">شورتکات GNOME: ثبت‌شده</span>`
          : `<span class="diag-badge warn">شورتکات GNOME: ثبت‌نشده</span>`
      );
    }

    const backendLabels = {
      portal: ["درج خودکار: Wayland Portal (فعال)", "ok"],
      ydotool: ["درج خودکار: ydotool (فعال)", "ok"],
      wtype: ["درج خودکار: wtype (فعال)", "ok"],
      xdotool: ["درج خودکار: xdotool (X11)", "ok"],
      portal_needs_auth: ["درج خودکار: نیازمند مجوز یک‌باره Portal", "warn"],
      xdotool_xwayland_only: ["درج خودکار: فقط XWayland", "warn"],
      clipboard_only: ["درج خودکار: فقط کپی در کلیپ‌بورد", "warn"],
    };
    const [bText, bCls] = backendLabels[d.active_paste_backend] || ["درج خودکار: نامشخص", "warn"];
    badges.push(`<span class="diag-badge ${bCls}">${bText}</span>`);
    $("diag-badges").innerHTML = badges.join("");

    const portalBtn = $("btn-authorize-portal");
    portalBtn.classList.toggle("hidden", !(d.session_type === "wayland" && d.portal_available && !d.portal_authorized));

    const tip = $("diag-tip");
    if (d.active_paste_backend === "portal_needs_auth") {
      tip.textContent = "روی دکمه «فعال‌سازی جای‌گذاری خودکار Wayland» بزنید و فقط یک بار مجوز صفحه‌کلید را در پنجره GNOME تأیید کنید تا متن مستقیم و حتی روی چیدمان فارسی درج شود.";
    } else if (d.active_paste_backend === "portal") {
      tip.textContent = "جای‌گذاری خودکار بومی Wayland (مستقل از چیدمان فارسی/انگلیسی صفحه‌کلید) فعال است.";
    } else if (d.active_paste_backend === "ydotool") {
      tip.textContent = "جای‌گذاری خودکار از طریق ydotool فعال است.";
    } else {
      tip.textContent = "در حال حاضر متن همیشه در کلیپ‌بورد کپی می‌شود؛ برای درج مستقیم بدون نیاز به روت روی اوبونتو Wayland از دکمه مجوز Portal یا نصب ydotool استفاده کنید.";
    }
  }

  async function savePatch(patch, silent = false) {
    const res = await callBackend("save_config", patch);
    if (res && res.ok) {
      state.config = res.config;
      if (res.diagnostics) state.diagnostics = res.diagnostics;
      syncUiFromConfig();
      if (!silent) toast("تنظیمات ذخیره شد.", "success");
    }
    return res;
  }

  function collectCleanupConfig() {
    const activeProv = document.querySelector(".provider-card.is-active")?.dataset.provider || "gemini";
    return {
      cleanup_fix_english: $("cleanup-fix-english").checked,
      cleanup_clean_text: $("cleanup-clean-text").checked,
      cleanup_provider: activeProv,
      cleanup_gemini_model: $("cleanup-gemini-model").value.trim() || "gemini-helium",
      cleanup_gemini_thinking: getSegmentedValue("cleanup-gemini-thinking", "low"),
      cleanup_gemini_api_key: $("cleanup-gemini-api-key").value.trim(),
      cleanup_openai_preset: state.config.cleanup_openai_preset || "custom",
      cleanup_openai_base_url: $("cleanup-openai-base-url").value.trim(),
      cleanup_openai_api_key: $("cleanup-openai-api-key").value.trim(),
      cleanup_openai_model: $("cleanup-openai-model").value.trim(),
      cleanup_openai_reasoning: getSegmentedValue("cleanup-openai-reasoning", "default"),
    };
  }

  // --- Wire Events ---
  function wireEvents() {
    document.querySelectorAll(".nav-item").forEach((btn) =>
      btn.addEventListener("click", () => switchTab(btn.dataset.tab))
    );
    document.querySelectorAll("[data-goto-tab]").forEach((el) =>
      el.addEventListener("click", () => switchTab(el.dataset.gotoTab))
    );

    // External links
    document.querySelectorAll(".ext-link").forEach((el) =>
      el.addEventListener("click", (ev) => {
        ev.preventDefault();
        const url = el.dataset.url || el.getAttribute("href");
        if (url && url.startsWith("http")) callBackend("open_url", { url });
      })
    );

    // Theme cycle & Floating pill toggle
    $("btn-toggle-pill").addEventListener("click", () => callBackend("toggle_pill"));
    $("theme-cycle-btn").addEventListener("click", async () => {
      const order = ["system", "dark", "light"];
      const cur = state.config.theme || "system";
      const next = order[(order.indexOf(cur) + 1) % order.length];
      await savePatch({ theme: next }, true);
    });

    // Show/hide secrets
    document.querySelectorAll(".toggle-secret").forEach((btn) =>
      btn.addEventListener("click", () => {
        const inp = $(btn.dataset.target);
        if (!inp) return;
        const hidden = inp.type === "password";
        inp.type = hidden ? "text" : "password";
        btn.textContent = hidden ? "مخفی" : "نمایش";
      })
    );

    // Record controls
    $("btn-record-main").addEventListener("click", () => {
      if (state.recState === "idle") callBackend("start_record");
      else if (state.recState === "recording" || state.recState === "connecting") callBackend("stop_record");
    });
    $("btn-record-cancel").addEventListener("click", () => callBackend("cancel_record"));

    // Quick toggles on Live tab
    $("live-toggle-fix-en").addEventListener("change", (e) =>
      savePatch({ cleanup_fix_english: e.target.checked }, true)
    );
    $("live-toggle-clean").addEventListener("change", (e) =>
      savePatch({ cleanup_clean_text: e.target.checked }, true)
    );

    // Live variant tabs
    document.querySelectorAll("#live-variant-tabs button").forEach((btn) =>
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.liveVariant = btn.dataset.variant;
        renderLiveEditorView();
      })
    );

    $("live-editor").addEventListener("input", (e) => {
      if (state.liveVariant === "raw") state.liveRawDraft = e.target.value;
      else if (state.liveVariant === "cleaned") state.liveCleanedDraft = e.target.value;
    });

    $("btn-live-reclean").addEventListener("click", async () => {
      const sourceText = (state.liveRawDraft || $("live-editor").value).trim();
      if (!sourceText) {
        toast("متنی برای تمیزکاری وجود ندارد.", "warning");
        return;
      }
      const fixEn = $("live-toggle-fix-en").checked;
      const cleanT = $("live-toggle-clean").checked;
      if (!fixEn && !cleanT) {
        toast("حداقل یکی از گزینه‌های تمیزکاری را فعال کنید.", "warning");
        return;
      }
      const btn = $("btn-live-reclean");
      btn.disabled = true;
      btn.textContent = "در حال تمیزکاری...";
      try {
        const res = await callBackend("run_cleanup", {
          id: state.liveEntry ? state.liveEntry.id : "",
          text: sourceText,
          fix_english: fixEn,
          clean_text: cleanT,
        });
        if (!res.ok) {
          toast(res.error || "تمیزکاری ناموفق بود.", "error");
        } else {
          state.liveRawDraft = sourceText;
          state.liveCleanedDraft = res.result.text || "";
          state.liveVariant = "cleaned";
          if (res.entry) {
            state.liveEntry = res.entry;
            upsertHistory(res.entry);
          } else {
            state.liveEntry = {
              ...(state.liveEntry || {}),
              raw_text: sourceText,
              cleaned_text: state.liveCleanedDraft,
              cleanup_meta: res.result,
            };
          }
          renderLiveEditorView();
          toast("تمیزکاری متن انجام شد.", "success");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "اجرای تمیزکاری";
      }
    });

    $("btn-live-revert").addEventListener("click", async () => {
      state.liveVariant = "raw";
      if (state.liveEntry && state.liveEntry.id) {
        const res = await callBackend("switch_variant", { id: state.liveEntry.id, variant: "raw" });
        if (res.entry) upsertHistory(res.entry);
      }
      renderLiveEditorView();
      toast("متن خام بازیابی شد.", "info");
    });

    $("btn-live-copy").addEventListener("click", async () => {
      const text =
        state.liveVariant === "cleaned" && state.liveCleanedDraft
          ? state.liveCleanedDraft
          : state.liveRawDraft || $("live-editor").value;
      if (!text.trim()) return;
      await callBackend("copy_text", { text });
      toast("متن در کلیپ‌بورد کپی شد.", "success");
    });

    $("btn-live-clear").addEventListener("click", () => {
      state.liveEntry = null;
      state.liveRawDraft = "";
      state.liveCleanedDraft = "";
      $("live-editor").value = "";
      $("live-diff-view").innerHTML = "";
      $("live-meta-bar").classList.add("hidden");
      renderLiveEditorView();
    });

    // File tab
    const dropzone = $("file-dropzone");
    $("btn-pick-file").addEventListener("click", (e) => {
      e.stopPropagation();
      callBackend("pick_audio_file");
    });
    dropzone.addEventListener("click", () => callBackend("pick_audio_file"));
    ["dragenter", "dragover"].forEach((ev) =>
      dropzone.addEventListener(ev, (e) => {
        e.preventDefault();
        dropzone.classList.add("is-dragover");
      })
    );
    ["dragleave", "drop"].forEach((ev) =>
      dropzone.addEventListener(ev, (e) => {
        e.preventDefault();
        dropzone.classList.remove("is-dragover");
      })
    );
    $("btn-file-cancel").addEventListener("click", () => {
      callBackend("cancel_file");
      $("file-progress-box").classList.add("hidden");
    });
    $("file-mode-select").addEventListener("change", async (e) => {
      $("file-diarization-toggle").disabled = e.target.value === "smart";
      await savePatch({ stt_file_mode: e.target.value }, true);
    });
    $("file-diarization-toggle").addEventListener("change", (e) =>
      savePatch({ stt_file_diarization: e.target.checked }, true)
    );
    document.querySelectorAll("#file-variant-tabs button").forEach((btn) =>
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.fileVariant = btn.dataset.variant;
        renderFileEditorView();
      })
    );
    $("btn-file-reclean").addEventListener("click", async () => {
      if (!state.fileEntry) return;
      const btn = $("btn-file-reclean");
      btn.disabled = true;
      btn.textContent = "در حال تمیزکاری...";
      try {
        const res = await callBackend("run_cleanup", {
          id: state.fileEntry.id,
          text: state.fileEntry.raw_text,
          fix_english: state.config.cleanup_fix_english,
          clean_text: state.config.cleanup_clean_text,
        });
        if (!res.ok) toast(res.error || "خطا در تمیزکاری", "error");
        else if (res.entry) {
          state.fileEntry = res.entry;
          upsertHistory(res.entry);
          state.fileVariant = "cleaned";
          renderFileEditorView();
          toast("تمیزکاری فایل انجام شد.", "success");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "اجرای دوباره تمیزکاری";
      }
    });
    $("btn-file-revert").addEventListener("click", async () => {
      if (!state.fileEntry) return;
      state.fileVariant = "raw";
      const res = await callBackend("switch_variant", { id: state.fileEntry.id, variant: "raw" });
      if (res.entry) {
        state.fileEntry = res.entry;
        upsertHistory(res.entry);
      }
      renderFileEditorView();
    });
    $("btn-file-copy").addEventListener("click", async () => {
      const text = $("file-editor").value;
      if (!text) return;
      await callBackend("copy_text", { text });
      toast("متن کپی شد.", "success");
    });
    $("btn-file-export-txt").addEventListener("click", () => {
      if (!state.fileEntry) return;
      const txt =
        state.fileVariant === "cleaned" && state.fileEntry.cleaned_text
          ? state.fileEntry.cleaned_text
          : state.fileEntry.raw_text;
      const blob = new Blob([txt], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${(state.fileEntry.filename || "avanovis-transcript").replace(/\.[^.]+$/, "")}.txt`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });

    // History
    $("history-search").addEventListener("input", (e) => {
      state.historyQuery = e.target.value;
      renderHistory();
    });
    document.querySelectorAll("#history-filter button").forEach((b) =>
      b.addEventListener("click", () => {
        document.querySelectorAll("#history-filter button").forEach((x) => x.classList.remove("is-active"));
        b.classList.add("is-active");
        state.historyFilter = b.dataset.filter;
        renderHistory();
      })
    );
    $("btn-history-clear").addEventListener("click", async () => {
      if (!state.history.length) return;
      if (!window.confirm("آیا همه موارد تاریخچه پاک شوند؟")) return;
      await callBackend("clear_history");
      state.history = [];
      updateHistoryBadge();
      renderHistory();
      toast("تاریخچه پاک شد.", "info");
    });

    // Cleanup engine page
    document.querySelectorAll(".provider-card").forEach((card) =>
      card.addEventListener("click", () => {
        const prov = card.dataset.provider;
        document.querySelectorAll(".provider-card").forEach((x) => x.classList.toggle("is-active", x === card));
        $("cleanup-gemini-box").classList.toggle("hidden", prov !== "gemini");
        $("cleanup-openai-box").classList.toggle("hidden", prov !== "openai_compat");
      })
    );
    $("cleanup-gemini-preset").addEventListener("change", (e) => {
      if (e.target.value !== "custom") {
        $("cleanup-gemini-model").value = e.target.value;
        updateGeminiThinkingHint();
      }
    });
    $("cleanup-gemini-model").addEventListener("input", updateGeminiThinkingHint);

    document.querySelectorAll("#cleanup-gemini-thinking button").forEach((b) =>
      b.addEventListener("click", () => {
        if (!b.disabled) setSegmentedValue("cleanup-gemini-thinking", b.dataset.level);
      })
    );
    document.querySelectorAll("#cleanup-openai-reasoning button").forEach((b) =>
      b.addEventListener("click", () => setSegmentedValue("cleanup-openai-reasoning", b.dataset.level))
    );

    $("btn-fetch-models").addEventListener("click", async () => {
      const btn = $("btn-fetch-models");
      btn.disabled = true;
      btn.textContent = "در حال دریافت...";
      try {
        const res = await callBackend("fetch_models", {
          base_url: $("cleanup-openai-base-url").value.trim(),
          api_key: $("cleanup-openai-api-key").value.trim(),
        });
        if (!res.ok) {
          toast(res.error || "دریافت لیست مدل‌ها ناموفق بود.", "error");
        } else {
          const models = res.models || [];
          $("openai-models-datalist").innerHTML = models
            .map((m) => `<option value="${escapeHtml(m)}"></option>`)
            .join("");
          if (models.length && !$("cleanup-openai-model").value.trim()) {
            $("cleanup-openai-model").value = models[0];
          }
          toast(`${models.length} مدل دریافت شد.`, "success");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "دریافت مدل‌ها";
      }
    });

    $("btn-save-cleanup").addEventListener("click", () => savePatch(collectCleanupConfig()));

    $("btn-test-cleanup").addEventListener("click", async () => {
      const box = $("cleanup-test-result");
      const btn = $("btn-test-cleanup");
      btn.disabled = true;
      btn.textContent = "در حال تست...";
      box.classList.remove("hidden");
      box.textContent = "در حال ارسال نمونه فارسی + انگلیسی...";
      try {
        const override = collectCleanupConfig();
        const res = await callBackend("test_cleanup", { override_config: override });
        if (!res.ok) {
          box.innerHTML = `<strong style="color:var(--danger)">خطا:</strong> ${escapeHtml(res.error)}`;
        } else {
          const r = res.result;
          box.innerHTML =
            `<div style="margin-bottom:6px;color:var(--text-soft)">نمونه خام: ${escapeHtml(res.sample)}</div>` +
            `<div style="margin-bottom:6px"><strong>خروجی تمیز‌شده:</strong> ${escapeHtml(r.text)}</div>` +
            `<div style="font-size:11.5px;color:var(--ok)">موفق ✓ — مدل: <code dir="ltr">${escapeHtml(r.model)}</code> | زمان: ${r.duration_ms}ms</div>`;
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "تست زنده موتور تمیزکاری";
      }
    });

    $("btn-playground-run").addEventListener("click", async () => {
      const txt = $("playground-input").value.trim();
      if (!txt) {
        toast("متنی برای تست وارد کنید.", "warning");
        return;
      }
      await savePatch(collectCleanupConfig(), true);
      const btn = $("btn-playground-run");
      btn.disabled = true;
      btn.textContent = "در حال اجرا...";
      try {
        const res = await callBackend("run_cleanup", {
          text: txt,
          fix_english: $("cleanup-fix-english").checked,
          clean_text: $("cleanup-clean-text").checked,
        });
        if (!res.ok) {
          toast(res.error || "خطا در تمیزکاری", "error");
        } else {
          $("playground-output-box").classList.remove("hidden");
          $("playground-meta").innerHTML =
            `<span>مدل: <b dir="ltr">${escapeHtml(res.result.model || "بدون تغییر")}</b></span>` +
            `<span>زمان: ${res.result.duration_ms || 0}ms</span>`;
          $("playground-output").innerHTML = wordDiffHtml(txt, res.result.text || txt);
          $("playground-output").dataset.plain = res.result.text || txt;
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "تمیزکاری این متن";
      }
    });
    $("btn-playground-copy").addEventListener("click", async () => {
      const txt = $("playground-output").dataset.plain || "";
      if (!txt) return;
      await callBackend("copy_text", { text: txt });
      toast("خروجی کپی شد.", "success");
    });

    // Settings
    $("btn-add-vocab").addEventListener("click", async () => {
      const raw = $("vocab-input").value.trim();
      if (!raw) return;
      const parts = raw.split(/[,،\n]+/).map((s) => s.trim()).filter(Boolean);
      const merged = Array.from(new Set([...(state.config.stt_custom_vocabulary || []), ...parts]));
      $("vocab-input").value = "";
      await savePatch({ stt_custom_vocabulary: merged }, true);
    });
    $("vocab-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        $("btn-add-vocab").click();
      }
    });
    $("btn-add-suggested-vocab").addEventListener("click", async () => {
      const merged = Array.from(
        new Set([...(state.config.stt_custom_vocabulary || []), ...(state.presets.suggested_vocab || [])])
      );
      await savePatch({ stt_custom_vocabulary: merged }, true);
      toast("اصطلاحات رایج برنامه‌نویسی اضافه شد.", "success");
    });
    $("btn-refresh-devices").addEventListener("click", async () => {
      const res = await callBackend("refresh_devices");
      state.devices = res.devices || [];
      state.diagnostics = res.diagnostics || {};
      renderDevices();
      renderDiagnostics();
      toast("لیست میکروفون‌ها بروزرسانی شد.", "info");
    });

    // Shortcut capture
    $("btn-capture-shortcut").addEventListener("click", () => {
      state.capturingShortcut = true;
      $("btn-capture-shortcut").textContent = "کلیدها را فشار دهید...";
      $("cfg-global-shortcut").focus();
    });
    window.addEventListener("keydown", (e) => {
      if (!state.capturingShortcut) return;
      e.preventDefault();
      e.stopPropagation();
      if (["Control", "Shift", "Alt", "Meta", "Super"].includes(e.key)) return;
      let accel = "";
      if (e.ctrlKey) accel += "<Control>";
      if (e.metaKey) accel += "<Super>";
      if (e.altKey) accel += "<Alt>";
      if (e.shiftKey) accel += "<Shift>";
      const k = e.key === " " ? "space" : e.key.length === 1 ? e.key.toLowerCase() : e.key;
      accel += k;
      $("cfg-global-shortcut").value = accel;
      state.capturingShortcut = false;
      $("btn-capture-shortcut").textContent = "ضبط کلید";
    });

    $("btn-apply-shortcut").addEventListener("click", async () => {
      const res = await callBackend("apply_shortcut", {
        binding: $("cfg-global-shortcut").value.trim(),
        enabled: $("cfg-global-shortcut-enabled").checked,
      });
      if (res.diagnostics) state.diagnostics = res.diagnostics;
      if (res.ok) {
        state.config.global_shortcut = $("cfg-global-shortcut").value.trim();
        state.config.global_shortcut_enabled = $("cfg-global-shortcut-enabled").checked;
        syncUiFromConfig();
        const isWin = state.diagnostics.platform === "win32" || state.app.platform === "win32";
        toast(isWin ? "شورتکات سراسری در ویندوز ثبت شد." : "شورتکات سراسری در GNOME ثبت شد.", "success");
      } else {
        toast(res.error || "ثبت شورتکات ناموفق بود.", "error");
      }
    });

    $("btn-authorize-portal").addEventListener("click", async () => {
      const btn = $("btn-authorize-portal");
      btn.disabled = true;
      btn.textContent = "در انتظار تأیید GNOME...";
      try {
        const res = await callBackend("authorize_portal");
        if (res.diagnostics) state.diagnostics = res.diagnostics;
        renderDiagnostics();
        if (res.ok) toast("جای‌گذاری خودکار Wayland فعال شد!", "success");
        else toast(res.error || "مجوز صادر نشد.", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "فعال‌سازی جای‌گذاری خودکار Wayland";
      }
    });

    $("cfg-win-input-method").addEventListener("change", () => renderDiagnostics());
    $("btn-onboarding-skip").addEventListener("click", async () => {
      $("onboarding-modal").classList.add("hidden");
      await savePatch({ onboarding_dismissed: true }, true);
    });
    $("btn-onboarding-save").addEventListener("click", async () => {
      const key = $("onboarding-api-key").value.trim();
      if (!key) {
        toast("لطفاً کلید Gemini API را وارد کنید یا «فعلاً رد کن» را بزنید.", "warning");
        return;
      }
      await savePatch({ gemini_api_key: key, onboarding_dismissed: true });
      $("onboarding-modal").classList.add("hidden");
    });

    $("btn-save-settings").addEventListener("click", () =>
      savePatch({
        gemini_api_key: $("cfg-gemini-api-key").value.trim(),
        stt_language_mode: $("cfg-stt-language-mode").value,
        stt_live_mode: $("cfg-stt-live-mode").value,
        mic_device: $("cfg-mic-device").value,
        global_shortcut: $("cfg-global-shortcut").value.trim(),
        global_shortcut_enabled: $("cfg-global-shortcut-enabled").checked,
        auto_paste: $("cfg-auto-paste").checked,
        win_input_method: $("cfg-win-input-method").value,
        paste_mode: $("cfg-paste-mode").value,
        copy_to_clipboard: $("cfg-copy-to-clipboard").checked,
        restore_clipboard: $("cfg-restore-clipboard").checked,
        auto_clean_on_dictation: $("cfg-auto-clean-dictation").checked,
        show_floating_pill: $("cfg-show-floating-pill").checked,
        overlay_pinned: $("cfg-overlay-pinned").checked,
        minimize_to_tray: $("cfg-minimize-to-tray").checked,
        autostart: $("cfg-autostart").checked,
        notify_on_complete: $("cfg-notify-complete").checked,
      })
    );
  }

  // --- Boot ---
  async function boot() {
    enhanceSelects();
    wireEvents();
    drawWaveform();

    const tauriEvent = window.__TAURI__ && window.__TAURI__.event;
    if (tauriEvent && tauriEvent.listen) {
      await tauriEvent.listen("avanovis_event", (ev) => {
        if (ev && ev.payload) handleBackendEvent(ev.payload);
      });
      await tauriEvent.listen("tauri://drag-drop", (ev) => {
        const paths = (ev && ev.payload && ev.payload.paths) || [];
        if (paths.length > 0) {
          switchTab("file");
          callBackend("transcribe_file_path", { path: paths[0] });
        }
      });
    }

    const data = await callBackend("bootstrap");
    if (!data || !data.config) return;
    state.app = data.app || {};
    state.config = data.config || {};
    state.history = data.history || [];
    state.devices = data.devices || [];
    state.diagnostics = data.diagnostics || {};
    state.presets = data.presets || state.presets;

    $("about-version").textContent = `نسخه ${state.app.version || "2.0.0"}`;
    populatePresets();
    syncUiFromConfig();
    updateHistoryBadge();
    setRecState(data.state || "idle");
    if (state.history.length && state.history[0].source === "live") {
      loadLiveEntry(state.history[0]);
    } else {
      renderLiveEditorView();
    }

    // Friendly first-run onboarding when no Gemini API key is configured yet
    const hasKey = Boolean((state.config.gemini_api_key || "").trim());
    if (!hasKey && !state.config.onboarding_dismissed) {
      $("onboarding-shortcut-kbd").textContent = formatShortcutLabel(
        state.config.global_shortcut || "<Super><Alt>r"
      );
      $("onboarding-modal").classList.remove("hidden");
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
