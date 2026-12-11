import { t } from './i18n.js';

const STORAGE_KEYS = {
  lang: 'tracepatch_lang',
  theme: 'tracepatch_theme',
  passcode: 'tracepatch_judge_passcode',
};

const state = {
  lang: localStorage.getItem(STORAGE_KEYS.lang) === 'zh' ? 'zh' : 'en',
  theme: localStorage.getItem(STORAGE_KEYS.theme) === 'light' ? 'light' : 'dark',
  mode: 'checking', // 'checking' | 'live' | 'static'
  health: null,
  fixtures: [],
  fallbackData: null,
  activeFixtureId: null,
  activeTurn: 'turn_1', // 'turn_1' | 'turn_2'
  viewMode: 'split', // 'split' | 'v1' | 'v2'
  patchVariant: 'v2', // 'v2' | 'v1'
  conversationIds: {}, // per fixture
  turnsByFixture: {}, // { [fixtureId]: { turn_1: CompareLike, turn_2: CompareLike | null } }
  selectedSpan: null, // { variant: 'v1'|'v2', spanId: string }
  rawLogExpanded: false,
  isRunning: false,
  judgePasscode: sessionStorage.getItem(STORAGE_KEYS.passcode) || '',
  customCiLog: '',
  lastSuggestedFollowup: '',
};

// ---------------------------------------------------------------------------
// Helpers & Security (Strict HTML Escaping)
// ---------------------------------------------------------------------------

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function formatNumber(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
  return Number(n).toLocaleString(state.lang === 'zh' ? 'zh-CN' : 'en-US');
}

function formatBytesKB(bytes) {
  if (!Number.isFinite(Number(bytes))) return '—';
  return `${(Number(bytes) / 1024).toFixed(1)} KB`;
}

function formatUsd(amount) {
  if (!Number.isFinite(Number(amount))) return '$0.0000';
  return `$${Number(amount).toFixed(4)}`;
}

function generateConversationId(fixtureId) {
  const slug = (fixtureId || 'ci').split('-')[0].slice(0, 6);
  const rand = Math.random().toString(16).slice(2, 6);
  return `conv-${slug}-${rand}`;
}

function createTimeoutSignal(ms) {
  if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
    return { signal: AbortSignal.timeout(ms), cleanup: () => {} };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  return { signal: controller.signal, cleanup: () => clearTimeout(timer) };
}

function highlightRedactedHtml(escapedText) {
  return escapedText.replaceAll('[REDACTED]', '<mark class="pii-redacted">[REDACTED]</mark>');
}

function showToast(message, tone = 'info') {
  const el = document.getElementById('toast-region');
  if (!el) return;
  el.className = `toast-region toast-${tone}`;
  el.innerHTML = `<span>${escapeHtml(message)}</span><button type="button" class="icon-btn" id="btn-dismiss-toast" aria-label="Dismiss">✕</button>`;
  el.hidden = false;
  document.getElementById('btn-dismiss-toast')?.addEventListener('click', () => {
    el.hidden = true;
  });
}

function hideToast() {
  const el = document.getElementById('toast-region');
  if (el) el.hidden = true;
}

// ---------------------------------------------------------------------------
// API & Static Snapshot Loaders
// ---------------------------------------------------------------------------

function buildHeaders() {
  const headers = { 'Content-Type': 'application/json' };
  if (state.judgePasscode.trim()) {
    headers['X-Judge-Passcode'] = state.judgePasscode.trim();
  }
  return headers;
}

async function probeHealth() {
  const { signal, cleanup } = createTimeoutSignal(1500);
  try {
    const res = await fetch('./api/health', { signal, headers: buildHeaders() });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (!data || typeof data !== 'object' || !data.status) {
      throw new Error('Invalid health payload');
    }
    return data;
  } finally {
    cleanup();
  }
}

async function fetchFallbackSnapshot() {
  const res = await fetch('./fallback_runs.json');
  if (!res.ok) throw new Error(`Failed to load ./fallback_runs.json (${res.status})`);
  return res.json();
}

async function fetchLiveFixtures() {
  const res = await fetch('./api/fixtures', { headers: buildHeaders() });
  if (res.status === 401 || res.status === 403) {
    const err = new Error('AUTH_REQUIRED');
    err.status = res.status;
    throw err;
  }
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  return Array.isArray(data?.fixtures) ? data.fixtures : [];
}

async function postCompare(payload) {
  const res = await fetch('./api/compare', {
    method: 'POST',
    headers: buildHeaders(),
    body: JSON.stringify(payload),
  });
  if (res.status === 401 || res.status === 403) {
    const err = new Error('AUTH_REQUIRED');
    err.status = res.status;
    throw err;
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      detail = body?.detail || detail;
    } catch {
      // ignore non-json error body
    }
    throw new Error(detail);
  }
  return res.json();
}

async function postSingleRun(payload) {
  const res = await fetch('./api/run', {
    method: 'POST',
    headers: buildHeaders(),
    body: JSON.stringify(payload),
  });
  if (res.status === 401 || res.status === 403) {
    const err = new Error('AUTH_REQUIRED');
    err.status = res.status;
    throw err;
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      detail = body?.detail || detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return res.json();
}

// ---------------------------------------------------------------------------
// Data Accessors
// ---------------------------------------------------------------------------

function getActiveFixture() {
  return state.fixtures.find((f) => f.id === state.activeFixtureId) || state.fixtures[0] || null;
}

function getFixtureTurnState(fixtureId = state.activeFixtureId) {
  if (!fixtureId) return { turn_1: null, turn_2: null };
  if (!state.turnsByFixture[fixtureId]) {
    state.turnsByFixture[fixtureId] = { turn_1: null, turn_2: null };
  }
  return state.turnsByFixture[fixtureId];
}

function getActiveTurnData() {
  const bucket = getFixtureTurnState();
  return bucket[state.activeTurn] || bucket.turn_1 || null;
}

function getConversationId(fixtureId = state.activeFixtureId) {
  if (!fixtureId) return 'conv-tracepatch-01';
  if (!state.conversationIds[fixtureId]) {
    const snapConv = state.fallbackData?.comparisons?.[fixtureId]?.turn_1?.conversation_id;
    state.conversationIds[fixtureId] = snapConv || generateConversationId(fixtureId);
  }
  return state.conversationIds[fixtureId];
}

function computeComparisonSummary(v1, v2) {
  if (!v1 || !v2) return null;
  const m1 = v1.metrics || {};
  const m2 = v2.metrics || {};
  const in1 = Number(m1.input_tokens || 0);
  const in2 = Number(m2.input_tokens || 0);
  const tot1 = Number(m1.total_tokens || 0);
  const tot2 = Number(m2.total_tokens || 0);
  const cost1 = Number(m1.estimated_cost_usd || 0);
  const cost2 = Number(m2.estimated_cost_usd || 0);

  return {
    input_token_reduction_pct: in1 > 0 ? Number(((1 - in2 / in1) * 100).toFixed(1)) : 0,
    total_token_reduction_pct: tot1 > 0 ? Number(((1 - tot2 / tot1) * 100).toFixed(1)) : 0,
    broken_tools_eliminated: Math.max(0, Number(m1.broken_tool_calls || 0) - Number(m2.broken_tool_calls || 0)),
    latency_delta_ms: Number(m2.duration_ms || 0) - Number(m1.duration_ms || 0),
    cost_reduction_pct: cost1 > 0 ? Number(((1 - cost2 / cost1) * 100).toFixed(1)) : 0,
    both_verified_in_sandbox: Boolean(v1.sandbox_verification?.passed && v2.sandbox_verification?.passed),
  };
}

function chooseInitialSpan(turnData) {
  if (!turnData) return null;
  const v1 = turnData.v1;
  const v2 = turnData.v2;
  if (v1 && Array.isArray(v1.spans)) {
    const errSpan = v1.spans.find((s) => s.status && s.status !== 'ok');
    if (errSpan) return { variant: 'v1', spanId: errSpan.span_id };
    const bloatSpan = v1.spans.find((s) => s.op === 'gen_ai.chat' && (s.attributes?.['gen_ai.usage.input_tokens'] || 0) > 4000);
    if (bloatSpan) return { variant: 'v1', spanId: bloatSpan.span_id };
    if (v1.spans[0]) return { variant: 'v1', spanId: v1.spans[0].span_id };
  }
  if (v2 && Array.isArray(v2.spans) && v2.spans[0]) {
    return { variant: 'v2', spanId: v2.spans[0].span_id };
  }
  return null;
}

// ---------------------------------------------------------------------------
// I18n & Theme
// ---------------------------------------------------------------------------

function applyTheme() {
  document.documentElement.setAttribute('data-theme', state.theme);
  const label = document.getElementById('theme-label');
  const btn = document.getElementById('btn-theme');
  if (label) {
    label.textContent = state.theme === 'dark' ? t(state.lang, 'themeLight') : t(state.lang, 'themeDark');
  }
  if (btn) {
    btn.setAttribute('aria-pressed', String(state.theme === 'light'));
  }
}

function applyTranslations() {
  document.documentElement.lang = state.lang === 'zh' ? 'zh-CN' : 'en';
  document.title = t(state.lang, 'pageTitle');

  document.querySelectorAll('[data-i18n]').forEach((el) => {
    const key = el.getAttribute('data-i18n');
    if (key) el.textContent = t(state.lang, key);
  });

  document.querySelectorAll('[data-i18n-placeholder]').forEach((el) => {
    const key = el.getAttribute('data-i18n-placeholder');
    if (key) el.setAttribute('placeholder', t(state.lang, key));
  });

  document.querySelectorAll('[data-i18n-title]').forEach((el) => {
    const key = el.getAttribute('data-i18n-title');
    if (key) el.setAttribute('title', t(state.lang, key));
  });

  const rawBtn = document.getElementById('btn-preview-raw-log');
  if (rawBtn) {
    rawBtn.textContent = t(state.lang, state.rawLogExpanded ? 'hideRawLog' : 'previewRawLog');
  }

  applyTheme();
  renderConnectionBadge();
  renderFixtures();
  syncFollowupSuggestion();
  renderAllDataViews();
}

function syncFollowupSuggestion(force = false) {
  const fixture = getActiveFixture();
  const input = document.getElementById('followup-input');
  if (!fixture || !input) return;

  const localizedSuggestion =
    state.lang === 'zh' && fixture.suggested_followup_zh
      ? fixture.suggested_followup_zh
      : fixture.suggested_followup || '';

  if (force || !input.value.trim() || input.value === state.lastSuggestedFollowup) {
    input.value = localizedSuggestion;
  }
  state.lastSuggestedFollowup = localizedSuggestion;
}

// ---------------------------------------------------------------------------
// Renderers
// ---------------------------------------------------------------------------

function renderConnectionBadge() {
  const badge = document.getElementById('connection-badge');
  const modeText = document.getElementById('connection-mode-text');
  const sdkChip = document.getElementById('sdk-version-chip');
  const cloudChip = document.getElementById('sentry-cloud-chip');
  const modelChip = document.getElementById('llm-model-chip');
  if (!badge || !modeText) return;

  badge.classList.remove('status-checking', 'status-live', 'status-static');

  if (state.mode === 'live' && state.health) {
    badge.classList.add('status-live');
    modeText.textContent = t(state.lang, 'modeLive');
    sdkChip.textContent = `sentry-sdk ${state.health.sentry_sdk_version || '3.1.0'}`;
    const cloudOn = Boolean(state.health.sentry_cloud_enabled);
    cloudChip.textContent = t(state.lang, cloudOn ? 'sentryCloudOn' : 'sentryCloudOff');
    cloudChip.className = cloudOn ? 'mono-chip chip-emerald' : 'mono-chip muted-chip';
    modelChip.textContent = `${t(state.lang, 'llmModePrefix')}: ${state.health.llm_mode || 'auto'} (${state.health.model_name || 'model'})`;
  } else if (state.mode === 'static') {
    badge.classList.add('status-static');
    modeText.textContent = t(state.lang, 'modeStatic');
    sdkChip.textContent = `sentry-sdk ${state.fallbackData?.sentry_sdk_version || '3.1.0'}`;
    cloudChip.textContent = t(state.lang, 'sentryCloudOff');
    cloudChip.className = 'mono-chip muted-chip';
    const turnData = getActiveTurnData();
    const modelName = turnData?.v2?.model_name || turnData?.v1?.model_name || 'deepseek-chat';
    modelChip.textContent = `${t(state.lang, 'llmModePrefix')}: replay (${modelName})`;
  } else {
    badge.classList.add('status-checking');
    modeText.textContent = t(state.lang, 'modeChecking');
  }

  const staticNote = document.getElementById('custom-log-static-note');
  if (staticNote) {
    staticNote.hidden = state.mode === 'live';
  }
}

function renderConversationHeader() {
  const el = document.getElementById('conversation-id-value');
  if (el) el.textContent = getConversationId();
}

function renderFixtures() {
  const grid = document.getElementById('fixture-grid');
  if (!grid) return;

  grid.innerHTML = state.fixtures
    .map((fx) => {
      const isActive = fx.id === state.activeFixtureId;
      const title = state.lang === 'zh' && fx.title_zh ? fx.title_zh : fx.title;
      const summary = state.lang === 'zh' && fx.summary_zh ? fx.summary_zh : fx.summary;
      return `
        <button
          id="fixture-tab-${escapeHtml(fx.id)}"
          type="button"
          class="fixture-tab${isActive ? ' active' : ''}"
          role="tab"
          aria-selected="${isActive ? 'true' : 'false'}"
          data-fixture-id="${escapeHtml(fx.id)}"
        >
          <div class="fixture-tab-top">
            <span class="fixture-category">${escapeHtml(fx.category)}</span>
            <span class="fixture-bytes">${escapeHtml(formatBytesKB(fx.raw_log_bytes))} ${escapeHtml(t(state.lang, 'rawLogUnit'))}</span>
          </div>
          <div class="fixture-title">${escapeHtml(title)}</div>
          <div class="fixture-summary">${escapeHtml(summary)}</div>
          <div class="fixture-meta-row" title="${escapeHtml(fx.failing_test)}">${escapeHtml(fx.target_file)} · ${escapeHtml(fx.failing_test)}</div>
        </button>
      `;
    })
    .join('');

  renderRawLogPreview();
}

function renderRawLogPreview() {
  const fixture = getActiveFixture();
  const drawer = document.getElementById('raw-log-drawer');
  const pre = document.getElementById('raw-log-preview-pre');
  const pill = document.getElementById('raw-log-size-pill');
  const btn = document.getElementById('btn-preview-raw-log');

  if (!drawer || !pre || !pill || !btn) return;
  drawer.hidden = !state.rawLogExpanded;
  btn.setAttribute('aria-expanded', String(state.rawLogExpanded));
  btn.textContent = t(state.lang, state.rawLogExpanded ? 'hideRawLog' : 'previewRawLog');

  if (fixture) {
    pill.textContent = `${formatBytesKB(fixture.raw_log_bytes)} (${formatNumber(fixture.raw_log_bytes)} B)`;
    const highlighted = highlightRedactedHtml(escapeHtml(fixture.raw_log_preview || ''));
    pre.innerHTML = highlighted;
  }
}

function renderTelemetry() {
  const turnData = getActiveTurnData();
  const v1 = turnData?.v1 || null;
  const v2 = turnData?.v2 || null;
  const comp = turnData?.comparison || computeComparisonSummary(v1, v2);

  const tokenDeltaEl = document.getElementById('kpi-token-delta');
  const costDeltaEl = document.getElementById('kpi-cost-delta');
  const barV1 = document.getElementById('bar-v1-tokens');
  const barV2 = document.getElementById('bar-v2-tokens');
  const tokenDetail = document.getElementById('kpi-token-detail');

  const brokenDeltaEl = document.getElementById('kpi-broken-delta');
  const brokenExcEl = document.getElementById('kpi-broken-exception');
  const brokenDetailEl = document.getElementById('kpi-broken-detail');

  const latencyDeltaEl = document.getElementById('kpi-latency-delta');
  const latencyPctEl = document.getElementById('kpi-latency-pct');
  const latencyDetailEl = document.getElementById('kpi-latency-detail');

  const sandboxStatusEl = document.getElementById('kpi-sandbox-status');
  const prepatchBadgeEl = document.getElementById('kpi-prepatch-badge');
  const sandboxDetailEl = document.getElementById('kpi-sandbox-detail');

  if (!v1 && !v2) {
    tokenDeltaEl.textContent = '—';
    costDeltaEl.textContent = '';
    barV1.style.width = '0%';
    barV2.style.width = '0%';
    tokenDetail.textContent = t(state.lang, 'notRunYet');
    brokenDeltaEl.textContent = '—';
    brokenExcEl.hidden = true;
    brokenDetailEl.textContent = t(state.lang, 'notRunYet');
    latencyDeltaEl.textContent = '—';
    latencyPctEl.textContent = '';
    latencyDetailEl.textContent = t(state.lang, 'notRunYet');
    sandboxStatusEl.textContent = '—';
    prepatchBadgeEl.textContent = '';
    sandboxDetailEl.textContent = t(state.lang, 'notRunYet');
    return;
  }

  // 1. Input Token Reduction
  if (v1 && v2 && comp) {
    const in1 = v1.metrics.input_tokens;
    const in2 = v2.metrics.input_tokens;
    const redPct = comp.input_token_reduction_pct;
    tokenDeltaEl.textContent = `${redPct >= 0 ? '-' : '+'}${Math.abs(redPct).toFixed(1)}%`;
    tokenDeltaEl.className = `kpi-value ${redPct >= 0 ? 'value-emerald' : 'value-amber'}`;
    const costPct = comp.cost_reduction_pct;
    costDeltaEl.textContent = `${t(state.lang, 'kpiCostSaved')}: -${Math.abs(costPct).toFixed(1)}% (${formatUsd(v1.metrics.estimated_cost_usd)} → ${formatUsd(v2.metrics.estimated_cost_usd)})`;

    const maxIn = Math.max(in1, in2, 1);
    barV1.style.width = `${Math.max(4, Math.round((in1 / maxIn) * 100))}%`;
    barV2.style.width = `${Math.max(4, Math.round((in2 / maxIn) * 100))}%`;
    tokenDetail.textContent = `v1: ${formatNumber(in1)} tok vs v2: ${formatNumber(in2)} tok`;
  } else {
    const single = v2 || v1;
    const label = v2 ? 'v2' : 'v1';
    tokenDeltaEl.textContent = `${formatNumber(single.metrics.input_tokens)} tok`;
    tokenDeltaEl.className = `kpi-value ${v2 ? 'value-cyan' : 'value-amber'}`;
    costDeltaEl.textContent = formatUsd(single.metrics.estimated_cost_usd);
    barV1.style.width = v1 ? '100%' : '0%';
    barV2.style.width = v2 ? '100%' : '0%';
    tokenDetail.textContent = `${label}: ${formatNumber(single.metrics.input_tokens)} in / ${formatNumber(single.metrics.output_tokens)} out`;
  }

  // 2. Broken Tool Calls
  const err1 = v1?.metrics?.broken_tool_calls ?? null;
  const err2 = v2?.metrics?.broken_tool_calls ?? null;
  const firstErrType = v1?.captured_errors?.[0]?.exception_type || v2?.captured_errors?.[0]?.exception_type || null;

  if (v1 && v2) {
    brokenDeltaEl.textContent = `${err1} → ${err2}`;
    brokenDeltaEl.className = `kpi-value ${err2 === 0 ? 'value-emerald' : 'value-crimson'}`;
    if (firstErrType) {
      brokenExcEl.textContent = firstErrType;
      brokenExcEl.className = 'mono-chip chip-crimson';
      brokenExcEl.hidden = false;
    } else {
      brokenExcEl.hidden = true;
    }
    brokenDetailEl.textContent =
      err2 === 0
        ? t(state.lang, 'kpiBrokenToolsClean')
        : `${err2} ${t(state.lang, 'kpiBrokenToolsSingle')}`;
  } else {
    const singleErr = err2 ?? err1 ?? 0;
    brokenDeltaEl.textContent = `${singleErr}`;
    brokenDeltaEl.className = `kpi-value ${singleErr === 0 ? 'value-emerald' : 'value-crimson'}`;
    if (firstErrType) {
      brokenExcEl.textContent = firstErrType;
      brokenExcEl.className = 'mono-chip chip-crimson';
      brokenExcEl.hidden = false;
    } else {
      brokenExcEl.hidden = true;
    }
    brokenDetailEl.textContent =
      singleErr === 0 ? t(state.lang, 'kpiBrokenToolsClean') : `${singleErr} ${t(state.lang, 'kpiBrokenToolsSingle')}`;
  }

  // 3. Latency & Spans
  if (v1 && v2) {
    const d1 = v1.metrics.duration_ms;
    const d2 = v2.metrics.duration_ms;
    const delta = d2 - d1;
    const pct = d1 > 0 ? Math.abs(((d1 - d2) / d1) * 100).toFixed(0) : '0';
    latencyDeltaEl.textContent = `${delta <= 0 ? '-' : '+'}${formatNumber(Math.abs(delta))} ms`;
    latencyDeltaEl.className = `kpi-value ${delta <= 0 ? 'value-cyan' : 'value-amber'}`;
    latencyPctEl.textContent = `${pct}% ${t(state.lang, delta <= 0 ? 'kpiFaster' : 'kpiSlower')}`;
    latencyDetailEl.textContent = `v1: ${formatNumber(d1)} ms (${v1.metrics.llm_calls} ${t(state.lang, 'kpiLlmCalls')} · ${v1.metrics.span_count} ${t(state.lang, 'kpiSpans')}) vs v2: ${formatNumber(d2)} ms (${v2.metrics.llm_calls} · ${v2.metrics.span_count})`;
  } else {
    const single = v2 || v1;
    latencyDeltaEl.textContent = `${formatNumber(single.metrics.duration_ms)} ms`;
    latencyDeltaEl.className = 'kpi-value value-cyan';
    latencyPctEl.textContent = `${single.metrics.span_count} ${t(state.lang, 'kpiSpans')}`;
    latencyDetailEl.textContent = `${single.metrics.llm_calls} ${t(state.lang, 'kpiLlmCalls')} · ${single.metrics.tool_calls} tools`;
  }

  // 4. Sandbox Verification
  const primary = v2 || v1;
  const bothPass = v1 && v2 ? v1.sandbox_verification?.passed && v2.sandbox_verification?.passed : primary.sandbox_verification?.passed;
  const exitCode = primary.sandbox_verification?.exit_code ?? 0;
  sandboxStatusEl.textContent = `${t(state.lang, bothPass ? 'sandboxPassed' : 'sandboxFailed')} · ${t(state.lang, 'sandboxExit')} ${exitCode}`;
  sandboxStatusEl.className = `kpi-value ${bothPass ? 'value-emerald' : 'value-crimson'}`;

  const prePatchOk = Boolean(primary.sandbox_verification?.pre_patch_failed);
  prepatchBadgeEl.textContent = t(state.lang, prePatchOk ? 'sandboxPrePatchConfirmed' : 'sandboxPrePatchMissing');
  prepatchBadgeEl.className = prePatchOk ? 'mono-chip chip-emerald' : 'mono-chip chip-amber';
  sandboxDetailEl.textContent = v1 && v2 ? t(state.lang, 'sandboxBothVerified') : t(state.lang, 'sandboxSingleVerified');
}

function renderConversationControls() {
  const bucket = getFixtureTurnState();
  const hasTurn2 = Boolean(bucket.turn_2);
  const btnTurn1 = document.getElementById('btn-turn-1');
  const btnTurn2 = document.getElementById('btn-turn-2');
  const cumBanner = document.getElementById('cumulative-banner');
  const cumNumbers = document.getElementById('cumulative-numbers');

  if (btnTurn2) {
    btnTurn2.hidden = !hasTurn2;
    btnTurn2.classList.toggle('active', state.activeTurn === 'turn_2');
    btnTurn2.setAttribute('aria-selected', String(state.activeTurn === 'turn_2'));
  }
  if (btnTurn1) {
    btnTurn1.classList.toggle('active', state.activeTurn === 'turn_1');
    btnTurn1.setAttribute('aria-selected', String(state.activeTurn === 'turn_1'));
  }

  if (cumBanner && cumNumbers) {
    if (hasTurn2 && bucket.turn_1?.v1 && bucket.turn_1?.v2 && bucket.turn_2?.v1 && bucket.turn_2?.v2) {
      const v1TotalIn = bucket.turn_1.v1.metrics.input_tokens + bucket.turn_2.v1.metrics.input_tokens;
      const v2TotalIn = bucket.turn_1.v2.metrics.input_tokens + bucket.turn_2.v2.metrics.input_tokens;
      const savedPct = v1TotalIn > 0 ? ((1 - v2TotalIn / v1TotalIn) * 100).toFixed(1) : '0.0';
      cumBanner.hidden = false;
      cumNumbers.innerHTML = `v1: <strong>${formatNumber(v1TotalIn)}</strong> tok (${escapeHtml(t(state.lang, 'cumulativeExplainV1'))}) vs v2: <strong class="value-emerald">${formatNumber(v2TotalIn)}</strong> tok (${escapeHtml(t(state.lang, 'cumulativeExplainV2'))}) · <strong>-${savedPct}%</strong>`;
    } else {
      cumBanner.hidden = true;
    }
  }
}

function computeSpanDepths(spans) {
  const byId = new Map(spans.map((s) => [s.span_id, s]));
  const depthMemo = new Map();

  function getDepth(spanId, seen = new Set()) {
    if (depthMemo.has(spanId)) return depthMemo.get(spanId);
    const span = byId.get(spanId);
    if (!span || !span.parent_span_id || !byId.has(span.parent_span_id) || seen.has(spanId)) {
      depthMemo.set(spanId, 0);
      return 0;
    }
    seen.add(spanId);
    const d = Math.min(4, getDepth(span.parent_span_id, seen) + 1);
    depthMemo.set(spanId, d);
    return d;
  }

  for (const s of spans) getDepth(s.span_id);
  return depthMemo;
}

function classifySpan(span) {
  if (span.status && span.status !== 'ok') return { pillClass: 'error', barClass: 'error', isBloat: false, isError: true };
  const inTok = Number(span.attributes?.['gen_ai.usage.input_tokens'] || 0);
  if (span.op === 'gen_ai.chat') {
    const isBloat = inTok > 4000;
    return { pillClass: 'chat', barClass: isBloat ? 'bloat' : 'chat', isBloat, isError: false };
  }
  if (span.op === 'gen_ai.invoke_agent') return { pillClass: 'invoke', barClass: 'invoke', isBloat: false, isError: false };
  if (span.op === 'gen_ai.execute_tool') return { pillClass: 'tool', barClass: 'tool', isBloat: false, isError: false };
  return { pillClass: 'invoke', barClass: 'invoke', isBloat: false, isError: false };
}

function shortOpName(op) {
  if (!op) return 'span';
  return op.replace('gen_ai.', '');
}

function renderWaterfallTrack(variant, run, scaleMaxMs) {
  const trackTitle = t(state.lang, variant === 'v1' ? 'trackV1Title' : 'trackV2Title');
  if (!run) {
    return `
      <div class="waterfall-track" data-variant="${variant}">
        <div class="track-header">
          <div class="track-title-cluster">
            <span class="track-title">${escapeHtml(trackTitle)}</span>
          </div>
        </div>
        <div class="track-empty">${escapeHtml(t(state.lang, 'trackSingleEmpty'))}</div>
      </div>
    `;
  }

  const spans = Array.isArray(run.spans) ? run.spans : [];
  const depths = computeSpanDepths(spans);
  const safeMax = Math.max(scaleMaxMs, Number(run.metrics?.duration_ms || 0), 1);
  const midMs = Math.round(safeMax / 2);

  const errCount = Number(run.metrics?.broken_tool_calls || 0);
  const errChip =
    errCount > 0
      ? `<span class="mono-chip chip-crimson">${errCount} ${escapeHtml(t(state.lang, 'badgeErr'))}</span>`
      : `<span class="mono-chip chip-emerald">0 err</span>`;

  const rowsHtml = spans
    .map((span) => {
      const depth = depths.get(span.span_id) || 0;
      const cls = classifySpan(span);
      const isSelected = state.selectedSpan?.variant === variant && state.selectedSpan?.spanId === span.span_id;
      const offsetMs = Math.max(0, Number(span.offset_ms || 0));
      const durMs = Math.max(0, Number(span.duration_ms || 0));
      const leftPct = Math.max(0, Math.min(98.5, (offsetMs / safeMax) * 100));
      const widthPct = Math.max(1.4, Math.min(100 - leftPct, (durMs / safeMax) * 100));

      const inTok = span.attributes?.['gen_ai.usage.input_tokens'];
      const outTok = span.attributes?.['gen_ai.usage.output_tokens'];
      const piiCount = Number(span.attributes?.['tracepatch.pii_scrubbed_count'] || 0);

      let indents = '';
      for (let i = 0; i < depth; i += 1) {
        indents += '<span class="tree-guide" aria-hidden="true"></span>';
      }

      const flags = [];
      if (cls.isError) {
        flags.push(`<span class="err-chip">${escapeHtml(t(state.lang, 'badgeErr'))}</span>`);
      }
      if (span.op === 'gen_ai.chat' && Number.isFinite(Number(inTok))) {
        const tokText = t(state.lang, 'tokensInOut', {
          in: formatNumber(inTok),
          out: formatNumber(outTok ?? 0),
        });
        flags.push(`<span class="token-chip${cls.isBloat ? ' bloat' : ''}">${escapeHtml(tokText)}</span>`);
      }
      if (piiCount > 0) {
        flags.push(`<span class="pii-chip">${escapeHtml(t(state.lang, 'badgePii'))}</span>`);
      }

      return `
        <button
          id="span-row-${variant}-${escapeHtml(span.span_id)}"
          type="button"
          class="span-row${isSelected ? ' selected' : ''}${cls.isError ? ' is-error' : ''}"
          data-variant="${variant}"
          data-span-id="${escapeHtml(span.span_id)}"
          aria-pressed="${isSelected ? 'true' : 'false'}"
        >
          <span class="span-info">
            ${depth > 0 ? `<span class="tree-indent">${indents}</span>` : ''}
            <span class="op-pill ${cls.pillClass}">${escapeHtml(shortOpName(span.op))}</span>
            <span class="span-name" title="${escapeHtml(span.name)}">${escapeHtml(span.name)}</span>
            <span class="span-flags">${flags.join('')}</span>
          </span>
          <span class="timeline-lane" aria-hidden="true">
            <span class="timeline-bar ${cls.barClass}" style="left: ${leftPct.toFixed(2)}%; width: ${widthPct.toFixed(2)}%;"></span>
          </span>
          <span class="span-duration">${escapeHtml(formatNumber(durMs))} ms</span>
        </button>
      `;
    })
    .join('');

  return `
    <div class="waterfall-track" data-variant="${variant}">
      <div class="track-header">
        <div class="track-title-cluster">
          <span class="track-title">${escapeHtml(run.release || trackTitle)}</span>
          ${errChip}
        </div>
        <div class="track-metrics-summary">
          <span>${escapeHtml(formatNumber(run.metrics?.duration_ms))} ms</span>
          <span>·</span>
          <span>${escapeHtml(formatNumber(run.metrics?.input_tokens))} in</span>
          <span>·</span>
          <span>trace:${escapeHtml((run.trace_id || '').slice(0, 8))}</span>
        </div>
      </div>
      <div class="waterfall-ruler" aria-hidden="true">
        <span>${escapeHtml(t(state.lang, 'colSpanName'))}</span>
        <span class="ruler-scale">
          <span class="ruler-tick">0 ms</span>
          <span class="ruler-tick">${escapeHtml(formatNumber(midMs))} ms</span>
          <span class="ruler-tick">${escapeHtml(formatNumber(safeMax))} ms</span>
        </span>
        <span class="ruler-dur">${escapeHtml(t(state.lang, 'colDuration'))}</span>
      </div>
      <div class="span-list">
        ${rowsHtml}
      </div>
    </div>
  `;
}

function renderWaterfall() {
  const turnData = getActiveTurnData();
  const v1 = turnData?.v1 || null;
  const v2 = turnData?.v2 || null;

  const body = document.querySelector('.trace-workbench-body');
  const container = document.getElementById('waterfall-container');
  if (!body || !container) return;

  document.querySelectorAll('#view-mode-tabs .seg-tab').forEach((btn) => {
    const active = btn.getAttribute('data-view') === state.viewMode;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', String(active));
  });

  if (state.viewMode === 'split') {
    body.setAttribute('data-view', 'split');
    container.classList.add('is-split');
    const maxMs = Math.max(Number(v1?.metrics?.duration_ms || 0), Number(v2?.metrics?.duration_ms || 0), 1);
    container.innerHTML = renderWaterfallTrack('v1', v1, maxMs) + renderWaterfallTrack('v2', v2, maxMs);
  } else {
    body.setAttribute('data-view', 'single');
    container.classList.remove('is-split');
    const targetVariant = state.viewMode;
    const run = targetVariant === 'v1' ? v1 : v2;
    const maxMs = Math.max(Number(run?.metrics?.duration_ms || 0), 1);
    container.innerHTML = renderWaterfallTrack(targetVariant, run, maxMs);
  }

  renderInspector();
}

function formatAttrValue(val) {
  if (val === null || val === undefined) return 'null';
  if (typeof val === 'object') {
    try {
      return JSON.stringify(val, null, 2);
    } catch {
      return String(val);
    }
  }
  const str = String(val);
  if ((str.startsWith('{') && str.endsWith('}')) || (str.startsWith('[') && str.endsWith(']'))) {
    try {
      return JSON.stringify(JSON.parse(str), null, 2);
    } catch {
      return str;
    }
  }
  return str;
}

function renderInspector() {
  const turnData = getActiveTurnData();
  const body = document.getElementById('inspector-body');
  const pill = document.getElementById('inspector-variant-pill');
  if (!body || !pill) return;

  if (!state.selectedSpan || !turnData) {
    pill.textContent = '';
    body.innerHTML = `<p class="inspector-empty">${escapeHtml(t(state.lang, 'inspectorEmpty'))}</p>`;
    return;
  }

  const run = turnData[state.selectedSpan.variant];
  const span = run?.spans?.find((s) => s.span_id === state.selectedSpan.spanId);
  if (!run || !span) {
    pill.textContent = '';
    body.innerHTML = `<p class="inspector-empty">${escapeHtml(t(state.lang, 'inspectorEmpty'))}</p>`;
    return;
  }

  pill.textContent = `${run.release} · ${span.op}`;

  const matchingErrors = (run.captured_errors || []).filter((e) => e.span_id === span.span_id);
  const runErrors = run.captured_errors || [];

  const convId = span.attributes?.['gen_ai.conversation.id'] || run.conversation_id || getConversationId();
  const attrsEntries = Object.entries(span.attributes || {});
  const hasPiiRedacted =
    Number(span.attributes?.['tracepatch.pii_scrubbed_count'] || 0) > 0 ||
    attrsEntries.some(([, v]) => String(v).includes('[REDACTED]'));

  let errorHtml = '';
  if (matchingErrors.length > 0) {
    errorHtml = matchingErrors
      .map(
        (err) => `
          <div class="error-card">
            <div class="error-card-top">
              <span class="error-type">${escapeHtml(err.exception_type)}</span>
              <span class="mono-chip chip-crimson">${escapeHtml(t(state.lang, 'inspectorErrorBadge'))}</span>
            </div>
            <p class="error-message">${highlightRedactedHtml(escapeHtml(err.message))}</p>
            <div class="error-event-meta">event_id: ${escapeHtml(err.event_id)} · tool: ${escapeHtml(err.tool_name)}</div>
          </div>
        `
      )
      .join('');
  } else if (runErrors.length > 0) {
    const firstErr = runErrors[0];
    errorHtml = `
      <div class="id-list">
        <div class="id-row">
          <span class="id-key">${escapeHtml(firstErr.exception_type)}</span>
          <button type="button" class="btn btn-xs btn-secondary" id="btn-jump-error-span" data-variant="${escapeHtml(state.selectedSpan.variant)}" data-span-id="${escapeHtml(firstErr.span_id)}">
            ${escapeHtml(firstErr.tool_name)} ↗
          </button>
        </div>
      </div>
    `;
  }

  const attrRowsHtml = attrsEntries
    .map(([k, v]) => {
      const formatted = formatAttrValue(v);
      const renderedVal = highlightRedactedHtml(escapeHtml(formatted));
      return `
        <tr>
          <td class="attr-key-cell">${escapeHtml(k)}</td>
          <td class="attr-val-cell">${renderedVal}</td>
        </tr>
      `;
    })
    .join('');

  body.innerHTML = `
    <div class="inspector-split">
      <div class="inspector-meta-block">
        <div>
          <h4 class="inspector-section-title">${escapeHtml(t(state.lang, 'inspectorCoreIds'))}</h4>
          <div class="id-list">
            <div class="id-row"><span class="id-key">trace_id</span><span class="id-val">${escapeHtml(span.trace_id)}</span></div>
            <div class="id-row"><span class="id-key">span_id</span><span class="id-val">${escapeHtml(span.span_id)}</span></div>
            <div class="id-row"><span class="id-key">parent_span_id</span><span class="id-val">${escapeHtml(span.parent_span_id || 'null (root segment)')}</span></div>
            <div class="id-row"><span class="id-key">gen_ai.conversation.id</span><span class="id-val">${escapeHtml(convId)}</span></div>
            <div class="id-row"><span class="id-key">status / offset</span><span class="id-val">${escapeHtml(span.status)} · +${escapeHtml(formatNumber(span.offset_ms))} ms (${escapeHtml(formatNumber(span.duration_ms))} ms)</span></div>
          </div>
        </div>
        ${
          errorHtml
            ? `<div><h4 class="inspector-section-title">${escapeHtml(t(state.lang, 'inspectorCapturedErrors'))}</h4>${errorHtml}</div>`
            : ''
        }
      </div>

      <div>
        <h4 class="inspector-section-title">${escapeHtml(t(state.lang, 'inspectorAttributes'))}</h4>
        ${hasPiiRedacted ? `<div class="pii-banner">${escapeHtml(t(state.lang, 'inspectorPiiNotice'))}</div>` : ''}
        <div class="attr-table-wrap">
          <table class="attr-table">
            <thead>
              <tr>
                <th>${escapeHtml(t(state.lang, 'attrKey'))}</th>
                <th>${escapeHtml(t(state.lang, 'attrValue'))}</th>
              </tr>
            </thead>
            <tbody>
              ${attrRowsHtml}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;

  document.getElementById('btn-jump-error-span')?.addEventListener('click', (ev) => {
    const btn = ev.currentTarget;
    state.selectedSpan = {
      variant: btn.getAttribute('data-variant'),
      spanId: btn.getAttribute('data-span-id'),
    };
    renderWaterfall();
  });
}

function renderColorizedDiff(diffText) {
  const lines = String(diffText || '').split('\n');
  return lines
    .map((line) => {
      let cls = 'diff-line-ctx';
      if (line.startsWith('+++') || line.startsWith('---')) cls = 'diff-line-meta';
      else if (line.startsWith('@@')) cls = 'diff-line-hunk';
      else if (line.startsWith('+')) cls = 'diff-line-add';
      else if (line.startsWith('-')) cls = 'diff-line-del';
      return `<span class="diff-line ${cls}">${escapeHtml(line || ' ')}</span>`;
    })
    .join('');
}

function renderPatchAndSandbox() {
  const turnData = getActiveTurnData();
  if (!turnData) return;

  if (!turnData[state.patchVariant]) {
    state.patchVariant = turnData.v2 ? 'v2' : 'v1';
  }
  const run = turnData[state.patchVariant] || turnData.v2 || turnData.v1;

  document.querySelectorAll('#patch-variant-tabs .seg-tab').forEach((btn) => {
    const v = btn.getAttribute('data-variant');
    const active = v === state.patchVariant;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', String(active));
    btn.disabled = !turnData[v];
  });

  const rcEl = document.getElementById('root-cause-text');
  const diffEl = document.getElementById('patch-diff-view');
  const cmdEl = document.getElementById('sandbox-command');
  const prePill = document.getElementById('sandbox-prepatch-pill');
  const postPill = document.getElementById('sandbox-postpatch-pill');
  const stdoutEl = document.getElementById('sandbox-stdout');

  if (!run) return;

  if (rcEl) rcEl.textContent = run.root_cause || '';
  if (diffEl) diffEl.innerHTML = renderColorizedDiff(run.patch_diff || '');

  const sb = run.sandbox_verification || {};
  if (cmdEl) cmdEl.textContent = sb.command || 'pytest -q';
  if (prePill) {
    prePill.textContent = t(state.lang, sb.pre_patch_failed ? 'prePatchPillOk' : 'prePatchPillNo');
    prePill.className = sb.pre_patch_failed ? 'mono-chip chip-amber' : 'mono-chip muted-chip';
  }
  if (postPill) {
    postPill.textContent = sb.passed
      ? t(state.lang, 'postPatchPillPass')
      : t(state.lang, 'postPatchPillFail', { code: sb.exit_code ?? 1 });
    postPill.className = sb.passed ? 'mono-chip chip-emerald' : 'mono-chip chip-crimson';
  }
  if (stdoutEl) stdoutEl.textContent = sb.stdout || '';
}

function renderAllDataViews() {
  renderConversationHeader();
  renderTelemetry();
  renderConversationControls();
  renderWaterfall();
  renderPatchAndSandbox();
}

// ---------------------------------------------------------------------------
// Actions & Pipeline Execution
// ---------------------------------------------------------------------------

function setRunningState(running, textKey = 'runningStatus') {
  state.isRunning = running;
  const bar = document.getElementById('execution-bar');
  const textEl = document.getElementById('execution-bar-text');
  if (bar) bar.hidden = !running;
  if (textEl) textEl.textContent = t(state.lang, textKey);

  ['btn-run-compare', 'btn-run-v1', 'btn-run-v2', 'btn-send-followup'].forEach((id) => {
    const btn = document.getElementById(id);
    if (btn) btn.disabled = running;
  });
}

function applySnapshotComparison(fixtureId, turnKey) {
  const snap = state.fallbackData?.comparisons?.[fixtureId]?.[turnKey];
  if (!snap) return false;
  const bucket = getFixtureTurnState(fixtureId);
  bucket[turnKey] = structuredClone(snap);
  return true;
}

async function selectFixture(fixtureId) {
  if (!fixtureId) return;
  state.activeFixtureId = fixtureId;
  state.activeTurn = 'turn_1';
  state.patchVariant = 'v2';

  renderFixtures();
  syncFollowupSuggestion(true);

  const bucket = getFixtureTurnState(fixtureId);
  if (!bucket.turn_1) {
    if (state.mode === 'static' || !state.health || state.health.llm_mode !== 'deterministic') {
      applySnapshotComparison(fixtureId, 'turn_1');
    } else {
      await runCompare('turn_1');
      return;
    }
  }

  state.selectedSpan = chooseInitialSpan(getActiveTurnData());
  renderAllDataViews();
}

async function runCompare(targetTurn = state.activeTurn, followupPrompt = null) {
  const fixture = getActiveFixture();
  if (!fixture || state.isRunning) return;
  hideToast();

  if (state.mode !== 'live') {
    setRunningState(true, 'replayingStatus');
    if (state.customCiLog.trim()) {
      showToast(t(state.lang, 'noticeStaticCustomLog'), 'warn');
    }
    await new Promise((r) => setTimeout(r, 140));
    applySnapshotComparison(fixture.id, targetTurn);
    state.activeTurn = targetTurn;
    state.viewMode = 'split';
    state.patchVariant = 'v2';
    state.selectedSpan = chooseInitialSpan(getActiveTurnData());
    setRunningState(false);
    renderAllDataViews();
    return;
  }

  setRunningState(true, 'runningStatus');
  try {
    const convId = getConversationId(fixture.id);
    const result = await postCompare({
      fixture_id: fixture.id,
      conversation_id: convId,
      followup_prompt: followupPrompt,
      custom_ci_log: state.customCiLog.trim() || null,
    });
    const bucket = getFixtureTurnState(fixture.id);
    bucket[targetTurn] = result;
    state.activeTurn = targetTurn;
    state.viewMode = 'split';
    state.patchVariant = 'v2';
    state.selectedSpan = chooseInitialSpan(result);
    renderAllDataViews();
  } catch (err) {
    if (err.message === 'AUTH_REQUIRED') {
      showToast(t(state.lang, 'noticeAuthRequired'), 'error');
    } else {
      showToast(t(state.lang, 'noticeApiError', { msg: err.message }), 'error');
    }
    if (!getActiveTurnData()) {
      applySnapshotComparison(fixture.id, targetTurn);
      state.selectedSpan = chooseInitialSpan(getActiveTurnData());
      renderAllDataViews();
    }
  } finally {
    setRunningState(false);
  }
}

async function runSingleVariant(variant) {
  const fixture = getActiveFixture();
  if (!fixture || state.isRunning) return;
  hideToast();

  if (state.mode !== 'live') {
    setRunningState(true, 'replayingStatus');
    await new Promise((r) => setTimeout(r, 120));
    const snap = state.fallbackData?.comparisons?.[fixture.id]?.[state.activeTurn];
    if (snap && snap[variant]) {
      const bucket = getFixtureTurnState(fixture.id);
      const existing = bucket[state.activeTurn] || { fixture_id: fixture.id, conversation_id: getConversationId(fixture.id) };
      existing[variant] = structuredClone(snap[variant]);
      existing.comparison = computeComparisonSummary(existing.v1, existing.v2);
      bucket[state.activeTurn] = existing;
    }
    state.viewMode = variant;
    state.patchVariant = variant;
    const activeData = getActiveTurnData();
    const run = activeData?.[variant];
    if (run?.spans?.length) {
      const errSpan = run.spans.find((s) => s.status !== 'ok');
      state.selectedSpan = { variant, spanId: (errSpan || run.spans[0]).span_id };
    }
    setRunningState(false);
    renderAllDataViews();
    return;
  }

  setRunningState(true, 'runningStatus');
  try {
    const convId = getConversationId(fixture.id);
    const followup =
      state.activeTurn === 'turn_2' ? document.getElementById('followup-input')?.value?.trim() || null : null;
    const run = await postSingleRun({
      fixture_id: fixture.id,
      variant,
      conversation_id: convId,
      followup_prompt: followup,
      custom_ci_log: state.customCiLog.trim() || null,
    });
    const bucket = getFixtureTurnState(fixture.id);
    const existing = bucket[state.activeTurn] || { fixture_id: fixture.id, conversation_id: convId };
    existing[variant] = run;
    existing.comparison = computeComparisonSummary(existing.v1, existing.v2);
    bucket[state.activeTurn] = existing;
    state.viewMode = variant;
    state.patchVariant = variant;
    if (run?.spans?.length) {
      const errSpan = run.spans.find((s) => s.status !== 'ok');
      state.selectedSpan = { variant, spanId: (errSpan || run.spans[0]).span_id };
    }
    renderAllDataViews();
  } catch (err) {
    if (err.message === 'AUTH_REQUIRED') {
      showToast(t(state.lang, 'noticeAuthRequired'), 'error');
    } else {
      showToast(t(state.lang, 'noticeApiError', { msg: err.message }), 'error');
    }
  } finally {
    setRunningState(false);
  }
}

async function handleFollowupSubmit(event) {
  event.preventDefault();
  const input = document.getElementById('followup-input');
  const prompt = input?.value?.trim() || '';
  if (!prompt) return;

  if (state.mode !== 'live') {
    const fixture = getActiveFixture();
    const expectedEn = fixture?.suggested_followup || '';
    const expectedZh = fixture?.suggested_followup_zh || '';
    if (prompt !== expectedEn && prompt !== expectedZh) {
      showToast(t(state.lang, 'noticeStaticFollowupNote'), 'info');
    }
  }
  await runCompare('turn_2', prompt);
}

// ---------------------------------------------------------------------------
// Event Wiring & Keyboard Navigation
// ---------------------------------------------------------------------------

function setupTablistKeyboard(containerSelector) {
  const container = document.querySelector(containerSelector);
  if (!container) return;
  container.addEventListener('keydown', (ev) => {
    if (ev.key !== 'ArrowLeft' && ev.key !== 'ArrowRight') return;
    const tabs = Array.from(container.querySelectorAll('[role="tab"]:not([hidden]):not(:disabled)'));
    const idx = tabs.indexOf(document.activeElement);
    if (idx === -1 || tabs.length < 2) return;
    ev.preventDefault();
    const nextIdx = ev.key === 'ArrowRight' ? (idx + 1) % tabs.length : (idx - 1 + tabs.length) % tabs.length;
    tabs[nextIdx].focus();
    tabs[nextIdx].click();
  });
}

function toggleSettingsPopover(open) {
  const popover = document.getElementById('settings-popover');
  const btn = document.getElementById('btn-settings');
  if (!popover || !btn) return;
  const shouldOpen = open ?? popover.hidden;
  popover.hidden = !shouldOpen;
  btn.setAttribute('aria-expanded', String(shouldOpen));
  if (shouldOpen) {
    document.getElementById('input-judge-passcode')?.focus();
  }
}

function bindEvents() {
  // Language & Theme
  document.getElementById('btn-lang')?.addEventListener('click', () => {
    state.lang = state.lang === 'en' ? 'zh' : 'en';
    localStorage.setItem(STORAGE_KEYS.lang, state.lang);
    applyTranslations();
  });

  document.getElementById('btn-theme')?.addEventListener('click', () => {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    localStorage.setItem(STORAGE_KEYS.theme, state.theme);
    applyTheme();
  });

  // Session Copy & Reset
  document.getElementById('btn-copy-session')?.addEventListener('click', async () => {
    const id = getConversationId();
    try {
      await navigator.clipboard.writeText(id);
      showToast(`${t(state.lang, 'copiedShort')}: ${id}`, 'info');
    } catch {
      // ignore clipboard denial
    }
  });

  document.getElementById('btn-new-session')?.addEventListener('click', () => {
    if (!state.activeFixtureId) return;
    const nextId = generateConversationId(state.activeFixtureId);
    state.conversationIds[state.activeFixtureId] = nextId;
    const bucket = getFixtureTurnState(state.activeFixtureId);
    bucket.turn_2 = null;
    state.activeTurn = 'turn_1';
    if (state.mode !== 'live') {
      applySnapshotComparison(state.activeFixtureId, 'turn_1');
      if (bucket.turn_1?.v1) bucket.turn_1.v1.conversation_id = nextId;
      if (bucket.turn_1?.v2) bucket.turn_1.v2.conversation_id = nextId;
    }
    renderAllDataViews();
    showToast(t(state.lang, 'noticeSessionReset', { id: nextId }), 'info');
  });

  // Settings Popover
  document.getElementById('btn-settings')?.addEventListener('click', () => toggleSettingsPopover());
  document.getElementById('btn-close-settings')?.addEventListener('click', () => toggleSettingsPopover(false));
  document.getElementById('btn-apply-settings')?.addEventListener('click', () => toggleSettingsPopover(false));

  document.getElementById('input-judge-passcode')?.addEventListener('input', (ev) => {
    state.judgePasscode = ev.target.value;
    sessionStorage.setItem(STORAGE_KEYS.passcode, state.judgePasscode);
  });

  document.getElementById('input-custom-ci-log')?.addEventListener('input', (ev) => {
    state.customCiLog = ev.target.value;
  });

  document.getElementById('btn-clear-custom-log')?.addEventListener('click', () => {
    state.customCiLog = '';
    const area = document.getElementById('input-custom-ci-log');
    if (area) area.value = '';
  });

  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      const popover = document.getElementById('settings-popover');
      if (popover && !popover.hidden) {
        toggleSettingsPopover(false);
        document.getElementById('btn-settings')?.focus();
      }
    }
  });

  document.addEventListener('click', (ev) => {
    const anchor = document.querySelector('.settings-anchor');
    const popover = document.getElementById('settings-popover');
    if (popover && !popover.hidden && anchor && !anchor.contains(ev.target)) {
      toggleSettingsPopover(false);
    }
  });

  // Fixtures & Raw Log Drawer
  document.getElementById('fixture-grid')?.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-fixture-id]');
    if (!btn) return;
    selectFixture(btn.getAttribute('data-fixture-id'));
  });

  document.getElementById('btn-preview-raw-log')?.addEventListener('click', () => {
    state.rawLogExpanded = !state.rawLogExpanded;
    renderRawLogPreview();
  });

  // Execution Actions
  document.getElementById('btn-run-compare')?.addEventListener('click', () => runCompare(state.activeTurn));
  document.getElementById('btn-run-v1')?.addEventListener('click', () => runSingleVariant('v1'));
  document.getElementById('btn-run-v2')?.addEventListener('click', () => runSingleVariant('v2'));

  // Multi-Turn Controls
  document.getElementById('turn-tabs')?.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-turn]');
    if (!btn) return;
    state.activeTurn = btn.getAttribute('data-turn');
    state.selectedSpan = chooseInitialSpan(getActiveTurnData());
    renderAllDataViews();
  });

  document.getElementById('followup-form')?.addEventListener('submit', handleFollowupSubmit);

  // Waterfall View Mode & Span Row Selection
  document.getElementById('view-mode-tabs')?.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-view]');
    if (!btn) return;
    state.viewMode = btn.getAttribute('data-view');
    renderWaterfall();
  });

  document.getElementById('waterfall-container')?.addEventListener('click', (ev) => {
    const row = ev.target.closest('.span-row');
    if (!row) return;
    state.selectedSpan = {
      variant: row.getAttribute('data-variant'),
      spanId: row.getAttribute('data-span-id'),
    };
    renderWaterfall();
  });

  // Patch Variant Tabs & Copy Patch
  document.getElementById('patch-variant-tabs')?.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-variant]');
    if (!btn || btn.disabled) return;
    state.patchVariant = btn.getAttribute('data-variant');
    renderPatchAndSandbox();
  });

  document.getElementById('btn-copy-patch')?.addEventListener('click', async () => {
    const turnData = getActiveTurnData();
    const run = turnData?.[state.patchVariant] || turnData?.v2 || turnData?.v1;
    if (!run?.patch_diff) return;
    try {
      await navigator.clipboard.writeText(run.patch_diff);
      const btn = document.getElementById('btn-copy-patch');
      if (btn) {
        btn.textContent = t(state.lang, 'copiedShort');
        setTimeout(() => {
          btn.textContent = t(state.lang, 'copyPatchBtn');
        }, 1600);
      }
    } catch {
      // ignore clipboard errors
    }
  });

  // Keyboard tablists
  setupTablistKeyboard('#fixture-grid');
  setupTablistKeyboard('#turn-tabs');
  setupTablistKeyboard('#view-mode-tabs');
  setupTablistKeyboard('#patch-variant-tabs');
}

// ---------------------------------------------------------------------------
// Initialization
// ---------------------------------------------------------------------------

async function init() {
  applyTheme();
  bindEvents();

  const passcodeInput = document.getElementById('input-judge-passcode');
  if (passcodeInput && state.judgePasscode) {
    passcodeInput.value = state.judgePasscode;
  }

  // Always load fallback snapshot safely so static/offline or non-deterministic previews render cleanly
  try {
    state.fallbackData = await fetchFallbackSnapshot();
  } catch (err) {
    state.fallbackData = null;
  }

  try {
    const health = await probeHealth();
    state.health = health;
    state.mode = 'live';
    try {
      const liveFixtures = await fetchLiveFixtures();
      state.fixtures = liveFixtures.length ? liveFixtures : state.fallbackData?.fixtures || [];
    } catch (fxErr) {
      state.fixtures = state.fallbackData?.fixtures || [];
      if (fxErr.message === 'AUTH_REQUIRED') {
        showToast(t(state.lang, 'noticeAuthRequired'), 'warn');
      }
    }
  } catch {
    state.mode = 'static';
    state.fixtures = state.fallbackData?.fixtures || [];
  }

  state.activeFixtureId = state.fixtures[0]?.id || null;
  applyTranslations();

  if (state.activeFixtureId) {
    await selectFixture(state.activeFixtureId);
  }
}

init();
