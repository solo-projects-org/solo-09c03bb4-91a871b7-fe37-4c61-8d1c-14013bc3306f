/* 铝板厚度预警参数遴选 —— 前端交互（原生 JS，无构建步骤） */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  datasets: [],
  currentId: null,
  data: null,
  search: null, // 最近一次搜索结果
};

/* ------------------------------------------------------------- 通用 */

function toast(message, kind = "") {
  const el = $("#toast");
  el.textContent = message;
  el.className = "toast show" + (kind ? " " + kind : "");
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => {
    el.className = "toast" + (kind ? " " + kind : "");
  }, 3200);
}

function showMsg(el, text, kind = "info") {
  if (!text) {
    el.hidden = true;
    el.textContent = "";
    el.className = "msg";
    return;
  }
  el.hidden = false;
  el.textContent = text;
  el.className = "msg " + kind;
}

async function api(path, options = {}) {
  const opts = { headers: {}, ...options };
  if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== "string") {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, opts);
  const contentType = resp.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await resp.json() : await resp.text();
  if (!resp.ok) {
    const err = new Error((payload && payload.error) || `请求失败（HTTP ${resp.status}）`);
    err.status = resp.status;
    err.payload = payload;
    throw err;
  }
  return payload;
}

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function fmtDev(raw) {
  const n = parseFloat(raw);
  if (!Number.isFinite(n)) return esc(raw);
  return n > 0 ? "+" + trimNum(raw) : trimNum(raw);
}
function trimNum(raw) {
  // 保留 CSV 中的小数书写，但去掉多余的尾随零观感（仅用于展示）
  return String(raw);
}

function devClass(raw) {
  const n = parseFloat(raw);
  if (!Number.isFinite(n)) return "";
  return n > 0 ? "d-pos" : n < 0 ? "d-neg" : "d-zero";
}

function chipsHtml(measurements) {
  return measurements
    .map((m) => {
      const cls = devClass(m.deviation);
      return `<span class="chip" title="测次 ${m.meas_no}：偏差 ${esc(m.deviation)} μm">
        <b>#${m.meas_no}</b><span class="${cls}">${fmtDev(m.deviation)}</span></span>`;
    })
    .join("");
}

function runBlocksHtml(runs) {
  return runs
    .map((r) => {
      const span = r.end > r.start ? `#${r.start}–#${r.end}` : `#${r.start}`;
      return `<span class="run-block" title="连号同值区间：测次 ${r.start}–${r.end} 连续 ${r.count} 条，厚度偏差均为 ${esc(r.deviation)} μm">
        <b>${span}</b><span class="${devClass(r.deviation)}">${fmtDev(r.deviation)}</span>
        <em>×${r.count}</em>
      </span>`;
    })
    .join("");
}

function labelText(label) {
  if (!label) return "未标注";
  if (label.kind === "stable") return "稳定";
  return `区间 [${label.start}, ${label.end}]`;
}

function minMaxMeasNo(nums) {
  // 不用 Math.min(...nums)：长卷（数万测次）展开参数会超出引擎实参上限
  let lo = Infinity;
  let hi = -Infinity;
  for (const n of nums) {
    if (n < lo) lo = n;
    if (n > hi) hi = n;
  }
  return { lo: Number.isFinite(lo) ? lo : 0, hi: Number.isFinite(hi) ? hi : 0 };
}

/* ------------------------------------------------------------- 档案列表 */

async function loadDatasets(selectId) {
  const list = await api("/api/datasets");
  state.datasets = list;
  const sel = $("#datasetSelect");
  if (!list.length) {
    sel.innerHTML = '<option value="">（暂无档案，请上传或载入样例）</option>';
    return;
  }
  sel.innerHTML = list
    .map((d) => `<option value="${d.id}">${esc(d.name)} · ${d.segment_count}段 · 已标${d.labeled_count}/${d.segment_count}</option>`)
    .join("");
  const target = selectId ?? (state.currentId && list.some((d) => d.id === state.currentId)
    ? state.currentId : list[0].id);
  sel.value = String(target);
  await loadState(Number(sel.value));
}

async function loadState(id) {
  state.currentId = id;
  state.search = null;
  const data = await api(`/api/datasets/${id}/state`);
  state.data = data;
  renderSummary();
  renderSegments();
  renderSearchReset();
  await refreshPreview();
  $("#labelCard").hidden = false;
  $("#searchCard").hidden = false;
  $("#downloadCard").hidden = false;
}

function renderSummary() {
  const d = state.data.dataset;
  const segs = state.data.segments;
  const measCount = segs.reduce((n, s) => n + s.measurements.length, 0);
  const box = $("#datasetSummary");
  box.hidden = false;
  box.innerHTML = `
    <span><strong>${esc(d.name)}</strong></span>
    <span>档案编号 <strong>#${d.id}</strong></span>
    <span>换辊段 <strong>${segs.length}</strong> 段</span>
    <span>测次记录 <strong>${measCount}</strong> 条</span>
    <span>标注进度 <strong>${state.data.labeled_count}/${segs.length}</strong></span>
    <span>创建于 ${esc(d.created_at || "")}</span>
  `;
  const p = $("#labelProgress");
  const total = segs.length;
  const done = state.data.labeled_count;
  p.textContent = `${done} / ${total} 段已标注`;
  p.className = "badge " + (done === total ? "badge-ok" : "badge-warn");
}

/* ------------------------------------------------------------- ② 标注渲染 */

function renderSegments() {
  const list = $("#segmentList");
  list.innerHTML = state.data.segments
    .map((s) => {
      const label = s.label;
      const nums = s.measurements.map((m) => m.meas_no);
      const { lo: minNo, hi: maxNo } = minMaxMeasNo(nums);
      const runs = Array.isArray(s.runs) ? s.runs : [];
      const hasRuns = runs.length > 0;

      // 新档案的整数长卷：默认按连号同值区间成组展示，避免上万芯片卡死页面；
      // 仍可展开「逐测次查看实测」查看/核对每一条原始记录。
      const bodyHtml = hasRuns
        ? `<div class="runs">${runBlocksHtml(runs)}</div>
           <details class="meas-detail">
             <summary>逐测次查看实测（${s.measurements.length} 条）</summary>
             <div class="chips meas-chips" data-filled="0"></div>
           </details>`
        : `<div class="chips">${chipsHtml(s.measurements)}</div>`;

      const badge = label
        ? `<span class="label-badge badge ${label.kind === "stable" ? "badge-ok" : "badge-info"}">${esc(labelText(label))}${label.updated_at ? ` · ${esc(label.updated_at)}` : ""}</span>`
        : `<span class="label-badge badge badge-muted">未标注</span>`;

      const datalistId = `measlist-${s.id}`;
      const options = nums.map((n) => `<option value="${n}"></option>`).join("");

      return `
      <article class="seg-card ${label ? "has-label" : "no-label"}" data-sid="${s.id}">
        <div class="seg-head">
          <h3>换辊段 ${esc(s.seg_key)}</h3>
          <span class="seg-meta">${s.measurements.length} 个测次 · 测次号 ${minNo}–${maxNo}${hasRuns ? ` · ${runs.length} 个连号同值区间` : ""}</span>
          ${badge}
        </div>
        ${bodyHtml}
        <div class="label-form">
          <label class="radio"><input type="radio" name="kind-${s.id}" value="stable" ${label && label.kind === "stable" ? "checked" : ""}> 稳定（全程不报警）</label>
          <label class="radio"><input type="radio" name="kind-${s.id}" value="interval" ${label && label.kind === "interval" ? "checked" : ""}> 区间：首报测次在</label>
          <input type="number" class="li-start" min="1" step="1" list="${datalistId}" placeholder="起" value="${label && label.kind === "interval" ? label.start : ""}" aria-label="区间起点测次号">
          <span>～</span>
          <input type="number" class="li-end" min="1" step="1" list="${datalistId}" placeholder="止" value="${label && label.kind === "interval" ? label.end : ""}" aria-label="区间终点测次号">
          <datalist id="${datalistId}">${options}</datalist>
          <button class="btn primary small save-label" type="button">保存标注</button>
          <button class="btn ghost small clear-label" type="button" ${label ? "" : "disabled"}>清除</button>
          <span class="label-msg" role="status"></span>
        </div>
      </article>`;
    })
    .join("");

  // 逐测次明细在首次展开时才渲染芯片（长卷下保持首屏轻快）
  $$(".meas-detail", list).forEach((detail) => {
    detail.addEventListener("toggle", () => {
      if (!detail.open) return;
      const box = $(".meas-chips", detail);
      if (!box || box.dataset.filled === "1") return;
      const card = detail.closest(".seg-card");
      const seg = state.data.segments.find((x) => x.id === Number(card.dataset.sid));
      if (seg) box.innerHTML = chipsHtml(seg.measurements);
      box.dataset.filled = "1";
    });
  });
}

async function saveLabel(card) {
  const sid = Number(card.dataset.sid);
  const msgEl = $(".label-msg", card);
  const kind = $(`input[name="kind-${sid}"]:checked`, card)?.value;
  if (!kind) {
    msgEl.className = "label-msg error";
    msgEl.textContent = "请先选择「稳定」或「区间」";
    return;
  }
  const body = { kind };
  if (kind === "interval") {
    body.start = Number($(".li-start", card).value);
    body.end = Number($(".li-end", card).value);
    if (!Number.isInteger(body.start) || !Number.isInteger(body.end)) {
      msgEl.className = "label-msg error";
      msgEl.textContent = "请填写整数测次区间（含首尾）";
      return;
    }
  }
  const btn = $(".save-label", card);
  btn.disabled = true;
  try {
    await api(`/api/segments/${sid}/label`, { method: "PUT", body });
    msgEl.className = "label-msg success";
    msgEl.textContent = "已保存（可再次修改更正）";
    toast("标注已保存");
    // 重新拉取状态，保证页面与数据库一致
    await loadState(state.currentId);
    await refreshDatasetOptions();
    showMsg($("#searchMsg"), "标注已更新，上次搜索结果已失效，请重新搜索参数。", "info");
  } catch (err) {
    msgEl.className = "label-msg error";
    msgEl.textContent = err.message;
    btn.disabled = false;
  }
}

async function clearLabel(card) {
  const sid = Number(card.dataset.sid);
  try {
    await api(`/api/segments/${sid}/label`, { method: "DELETE" });
    toast("标注已清除");
    await loadState(state.currentId);
    await refreshDatasetOptions();
    showMsg($("#searchMsg"), "标注已更新，上次搜索结果已失效，请重新搜索参数。", "info");
  } catch (err) {
    toast(err.message, "err");
  }
}

/* ------------------------------------------------------------- ③ 搜索 */

function renderSearchReset() {
  state.search = null;
  $("#searchResult").hidden = true;
  $("#kRows").innerHTML = "";
  const statsBox = $("#searchStats");
  if (statsBox) {
    statsBox.hidden = true;
    statsBox.innerHTML = "";
  }
  showMsg($("#searchMsg"), "");
}

function renderSearchStats(stats) {
  const box = $("#searchStats");
  if (!box) return;
  if (!stats) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const fmt = (n) => Number(n || 0).toLocaleString("zh-CN");
  const items = [
    `搜索耗时 <strong>${stats.elapsed_ms ?? "—"}</strong> ms`,
    `读取实测记录 <strong>${fmt(stats.measurement_records_read)}</strong> 条`,
    `读取连号同值区间 <strong>${fmt(stats.run_intervals_read)}</strong> 个`,
    `区间闭式运算访问 <strong>${fmt(stats.run_arithmetic_visits)}</strong> 步`,
  ];
  if (stats.fast_segments) items.push(`<strong>${stats.fast_segments}</strong> 段走同值区间加速`);
  if (stats.pointwise_segments) items.push(`<strong>${stats.pointwise_segments}</strong> 段逐点计算`);
  items.push(`本次逐点累计 <strong>${fmt(stats.pointwise_accumulations)}</strong> 次`);
  if (stats.baseline_pointwise_accumulations) {
    items.push(`旧逐点口径约需 <strong>${fmt(stats.baseline_pointwise_accumulations)}</strong> 次累计`);
  }
  box.innerHTML =
    '<span class="stats-title">加速 / 读取统计</span>' +
    items.map((t) => `<span class="stat-chip">${t}</span>`).join("");
  box.hidden = false;
}

async function runSearch() {
  const kMax = Number($("#kMax").value);
  const hMax = Number($("#hMax").value);
  const msgEl = $("#searchMsg");
  if (!Number.isInteger(kMax) || kMax < 0 || kMax > 200) {
    showMsg(msgEl, "k 搜索上限必须是 0～200 的整数（k 最多枚举到 200）", "error");
    return;
  }
  if (!Number.isInteger(hMax) || hMax < 1) {
    showMsg(msgEl, "h 搜索上限必须是正整数", "error");
    return;
  }
  const btn = $("#searchBtn");
  btn.disabled = true;
  btn.textContent = "搜索中…";
  try {
    const result = await api(`/api/datasets/${state.currentId}/search`, {
      method: "POST",
      body: { k_max: kMax, h_max: hMax },
    });
    state.search = result;
    renderSearchResult(result);
  } catch (err) {
    showMsg(msgEl, err.message, "error");
    if (err.payload?.unlabeled) {
      toast(`还有 ${err.payload.unlabeled.length} 段未标注`, "err");
      const first = $(`.seg-card[data-sid]`);
      // 滚动到第一个未标注卡片
      const cards = $$(".seg-card");
      const target = cards.find((c) => !c.classList.contains("has-label"));
      target?.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "开始搜索";
  }
}

function renderSearchResult(result) {
  const box = $("#searchResult");
  box.hidden = false;
  showMsg($("#searchMsg"), "");
  renderSearchStats(result.stats);
  const sel = state.data?.selection;
  $("#searchSummary").innerHTML =
    `在 k = 0 … ${result.k_max}（共 ${result.k_candidates} 个非负 k）、h = 1 … ${result.h_max} 范围内，` +
    `<strong>${result.feasible_count}</strong> 个 k 能同时满足全部 ${state.data.segments.length} 段标注。` +
    (result.feasible_count === 0
      ? '<br><span class="badge badge-bad">没有可行参数：请放宽 h 上限，或核对/更正标注区间。</span>'
      : "点击「选择该组」保存参数，随后可在第④步下载报告。");

  const tbody = $("#kRows");
  if (!result.results.length) {
    tbody.innerHTML = `<tr class="empty-row"><td colspan="4">当前标注下无可行 (k, h)，请检查标注是否过严或更正后重新搜索。</td></tr>`;
    return;
  }

  tbody.innerHTML = result.results
    .map((r) => {
      const selected = sel && sel.k === r.k;
      const chosenH = selected && Number.isInteger(Number(sel.h)) &&
        Number(sel.h) >= r.h_min && Number(sel.h) <= r.h_max ? Number(sel.h) : r.h_min;
      return `
      <tr class="${selected ? "selected-row" : ""}" data-k="${r.k}">
        <td><strong>k = ${r.k}</strong></td>
        <td><span class="range-text">h ∈ [${r.h_min}, ${r.h_max}]</span>
            <span class="hint">（共 ${r.h_max - r.h_min + 1} 个正整数 h）</span></td>
        <td><input type="number" class="h-input" min="${r.h_min}" max="${r.h_max}" step="1"
             value="${chosenH}" aria-label="k=${r.k} 时选择 h"></td>
        <td><button class="btn primary small choose-k" type="button" data-k="${r.k}"
             data-hmin="${r.h_min}" data-hmax="${r.h_max}">${selected ? "重新选择该组" : "选择该组"}</button></td>
      </tr>`;
    })
    .join("");
}

async function chooseParameter(btn) {
  const row = btn.closest("tr");
  const k = Number(btn.dataset.k);
  const hInput = $(".h-input", row);
  const h = Number(hInput.value);
  const hMin = Number(btn.dataset.hmin);
  const hMax = Number(btn.dataset.hmax);
  if (!Number.isInteger(h) || h < hMin || h > hMax) {
    toast(`h 必须是 [${hMin}, ${hMax}] 内的整数`, "err");
    hInput.focus();
    return;
  }
  btn.disabled = true;
  try {
    await api(`/api/datasets/${state.currentId}/selection`, {
      method: "PUT",
      body: { k, h },
    });
    toast(`已保存参数 k=${k}，h=${h}`);
    if (state.data) state.data.selection = { k, h };
    await refreshPreview();
    if (state.search) renderSearchResult(state.search);
    $("#downloadCard").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    btn.disabled = false;
    if (err.payload?.mismatches) {
      renderValidation({ selection: { k, h }, valid: false, mismatches: err.payload.mismatches, checks: [] });
      $("#downloadCard").scrollIntoView({ behavior: "smooth", block: "start" });
    }
    toast(err.message, "err");
  }
}

async function refreshDatasetOptions() {
  try {
    const list = await api("/api/datasets");
    state.datasets = list;
    const sel = $("#datasetSelect");
    sel.innerHTML = list
      .map((d) => `<option value="${d.id}">${esc(d.name)} · ${d.segment_count}段 · 已标${d.labeled_count}/${d.segment_count}</option>`)
      .join("");
    sel.value = String(state.currentId);
  } catch (_) { /* 下拉计数刷新失败不影响主流程 */ }
}

/* ------------------------------------------------------------- ④ 已选与校验 */

async function refreshPreview() {
  if (!state.currentId) return;
  try {
    const preview = await api(`/api/datasets/${state.currentId}/preview`);
    renderSelection(preview);
    renderValidation(preview);
  } catch (err) {
    $("#selectionBox").innerHTML = "";
    $("#validationBox").innerHTML = "";
  }
}

function renderSelection(preview) {
  const box = $("#selectionBox");
  if (!preview.selection) {
    box.innerHTML = `
      <div class="selection-card">
        <h3>尚未保存参数组</h3>
        <p class="selection-meta">请在第③步搜索结果中选择一个 k，并在其 h 范围内选定整数 h，点击「选择该组」。</p>
      </div>`;
    return;
  }
  const s = preview.selection;
  box.innerHTML = `
    <div class="selection-card">
      <h3>当前已保存参数组</h3>
      <p class="selection-meta">
        <code>k = ${s.k}</code>（每测次扣减 ${s.k} μm）　<code>h = ${s.h}</code>（累计报警阈值 ${s.h} μm）
        　保存于 ${esc(s.updated_at || "")}
      </p>
    </div>`;
}

function renderValidation(preview) {
  const box = $("#validationBox");
  const msgEl = $("#downloadMsg");
  if (!preview.selection) {
    box.innerHTML = `<div class="validation-banner pending">还没有可下载的参数组。</div>`;
    showMsg(msgEl, "");
    return;
  }
  if (preview.valid) {
    const rows = preview.checks
      .map(
        (c) => `<tr>
          <td><strong>${esc(c.seg_key)}</strong></td>
          <td>${esc(c.label_text)}</td>
          <td><span class="${c.first_alarm === null ? "badge badge-muted" : "badge badge-info"}">${esc(c.first_alarm_text)}</span></td>
          <td>${esc(c.max_accum)}</td>
          <td><span class="badge badge-ok">符合</span></td>
        </tr>`
      )
      .join("");
    box.innerHTML = `
      <div class="validation-banner valid">
        <h3>✓ 所选参数仍满足全部已保存标注，可以下载</h3>
        <div class="table-wrap preview-table">
          <table class="grid">
            <thead><tr><th>换辊段号</th><th>标注要求</th><th>该参数下首报测次</th><th>段内最大累计(μm)</th><th>核对</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>`;
    showMsg(msgEl, `已按当前保存标注重新核验：${preview.checks.length} 段全部符合。`, "success");
  } else {
    const items = preview.mismatches
      .map((m) => `<li><b>段 ${esc(m.seg_key)}：</b>${esc(m.reason)}</li>`)
      .join("");
    box.innerHTML = `
      <div class="validation-banner invalid">
        <h3>✕ 所选参数已失效：更正后的标注与其不符，下载将被拒绝</h3>
        <ul class="mismatch-list">${items}</ul>
        <p style="margin:10px 0 0;font-size:13px;">请回到第②步更正标注，或在第③步重新搜索并选择参数；也可点击「重新校验已选参数」刷新结果。</p>
      </div>`;
    showMsg(msgEl, "存在不符段，请先处理上方红框中的问题。", "error");
  }
}

async function downloadReport() {
  const msgEl = $("#downloadMsg");
  if (!state.currentId) return;
  showMsg(msgEl, "正在按已保存标注生成报告…", "info");
  try {
    const resp = await fetch(`/api/datasets/${state.currentId}/download`);
    if (!resp.ok) {
      const data = await resp.json().catch(() => ({}));
      showMsg(msgEl, data.error || "下载被拒绝", "error");
      if (data.mismatches) {
        renderValidation({
          selection: data.selection || state.data?.selection,
          valid: false,
          mismatches: data.mismatches,
          checks: [],
        });
      }
      toast("下载被拒绝：参数与当前标注不符", "err");
      return;
    }
    const blob = await resp.blob();
    const disposition = resp.headers.get("Content-Disposition") || "";
    let filename = "铝板厚度预警报告.csv";
    const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
    if (star) filename = decodeURIComponent(star[1]);
    else {
      const plain = /filename="?([^";]+)"?/i.exec(disposition);
      if (plain) filename = plain[1];
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    showMsg(msgEl, `报告已生成并开始下载：${filename}（内容基于当前数据库中同一份已保存标注）`, "success");
    toast("班组报告已下载", "ok");
    await refreshPreview();
  } catch (err) {
    showMsg(msgEl, "下载失败：" + err.message, "error");
  }
}

/* ------------------------------------------------------------- 上传 / 样例 */

async function uploadCsv() {
  const fileInput = $("#csvFile");
  const msgEl = $("#uploadMsg");
  if (!fileInput.files || !fileInput.files[0]) {
    showMsg(msgEl, "请先选择 CSV 文件", "error");
    return;
  }
  const fd = new FormData();
  fd.append("file", fileInput.files[0]);
  const btn = $("#uploadBtn");
  btn.disabled = true;
  btn.textContent = "解析中…";
  try {
    const res = await api("/api/datasets/upload", { method: "POST", body: fd });
    showMsg(msgEl, `上传成功：${res.name}，${res.segment_count} 个换辊段、${res.measurement_count} 条测次记录。请继续逐段标注。`, "success");
    toast("CSV 上传解析成功", "ok");
    fileInput.value = "";
    await loadDatasets(res.id);
    $("#labelCard").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    showMsg(msgEl, err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "上传并解析";
  }
}

async function loadSample() {
  const btn = $("#sampleBtn");
  btn.disabled = true;
  try {
    const res = await api("/api/datasets/sample", { method: "POST" });
    toast(`已载入内置样例（${res.segment_count} 个换辊段、${res.measurement_count} 条测次，含配套复核标注）`, "ok");
    await loadDatasets(res.id);
    // 样例自带完整标注，直接用默认上限跑一次搜索，便于一键试跑
    await runSearch();
    $("#searchCard").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    toast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------- 事件绑定 */

function bindEvents() {
  $("#uploadBtn").addEventListener("click", uploadCsv);
  $("#sampleBtn").addEventListener("click", loadSample);
  $("#datasetSelect").addEventListener("change", (e) => {
    if (e.target.value) loadState(Number(e.target.value));
  });
  $("#searchBtn").addEventListener("click", runSearch);
  $("#downloadBtn").addEventListener("click", downloadReport);
  $("#recheckBtn").addEventListener("click", async () => {
    await refreshPreview();
    toast("已按当前保存标注重新校验");
  });

  // 标注卡片内事件委托
  $("#segmentList").addEventListener("click", (e) => {
    const saveBtn = e.target.closest(".save-label");
    const clearBtn = e.target.closest(".clear-label");
    const card = e.target.closest(".seg-card");
    if (!card) return;
    if (saveBtn) saveLabel(card);
    if (clearBtn && !clearBtn.disabled) clearLabel(card);
  });

  // 选择参数行事件委托
  $("#kRows").addEventListener("click", (e) => {
    const btn = e.target.closest(".choose-k");
    if (btn) chooseParameter(btn);
  });

  // 回车触发保存 / 搜索
  $("#segmentList").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches(".li-start, .li-end")) {
      const card = e.target.closest(".seg-card");
      saveLabel(card);
    }
  });
  $("#kMax").addEventListener("keydown", (e) => e.key === "Enter" && runSearch());
  $("#hMax").addEventListener("keydown", (e) => e.key === "Enter" && runSearch());
}

document.addEventListener("DOMContentLoaded", async () => {
  bindEvents();
  try {
    await loadDatasets();
  } catch (err) {
    showMsg($("#uploadMsg"), "初始化失败：" + err.message, "error");
  }
});
