/* 充电站新计费试行回查台前端逻辑 */
"use strict";

const $ = (sel) => document.querySelector(sel);
const fmt = (n) => Number(n).toLocaleString("zh-CN");

async function api(path, options = {}) {
  const res = await fetch(path, options);
  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    /* 非 JSON 响应 */
  }
  return { status: res.status, data };
}

function setMsg(el, text, kind) {
  el.textContent = text || "";
  el.className = "msg " + (kind || "");
}

function readFileText(input) {
  return new Promise((resolve, reject) => {
    const f = input.files && input.files[0];
    if (!f) {
      reject(new Error("请先选择 CSV 文件"));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("文件读取失败"));
    reader.readAsText(f, "utf-8");
  });
}

function parsePriceList(text) {
  text = text.trim();
  if (!text) throw new Error("请输入 24 个小时的电价");
  let arr;
  if (text.startsWith("[")) {
    arr = JSON.parse(text);
  } else {
    arr = text.split(/[,\s]+/).filter((s) => s.length > 0).map(Number);
  }
  if (
    !Array.isArray(arr) ||
    arr.length !== 24 ||
    arr.some((v) => !Number.isInteger(v) || v < 0)
  ) {
    throw new Error("需要恰好 24 个非负整数（分/kWh）");
  }
  return arr;
}

/* ------------------------------------------------------------------ */
/* 状态渲染                                                            */
/* ------------------------------------------------------------------ */

async function refreshState() {
  const { data } = await api("/api/state");
  if (!data) return;
  $("#tag-prices").textContent = data.has_prices ? "已设定" : "未设定";
  $("#tag-flow").textContent = data.has_flow
    ? `第 ${data.flow.version.version} 版 · ${data.flow.orders.length} 单`
    : "未上传";
  $("#tag-ledger").textContent = data.has_ledger
    ? `${data.ledger_order_ids.length} 单`
    : "未上传";
  const ul = $("#events-list");
  ul.innerHTML = "";
  for (const e of data.events || []) {
    const li = document.createElement("li");
    li.innerHTML = `<span class="ts">${e.ts}</span>[${e.type}] ${e.summary}`;
    ul.appendChild(li);
  }
  if (!(data.events || []).length) {
    ul.innerHTML = "<li class='hint'>暂无操作</li>";
  }
}

/* ------------------------------------------------------------------ */
/* 电价                                                                */
/* ------------------------------------------------------------------ */

$("#btn-prices").onclick = async () => {
  const msg = $("#prices-msg");
  let prices;
  try {
    prices = parsePriceList($("#prices-input").value);
  } catch (e) {
    setMsg(msg, e.message, "err");
    return;
  }
  const { status, data } = await api("/api/prices", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prices }),
  });
  if (status === 200) {
    setMsg(msg, "电价已设定", "ok");
  } else {
    setMsg(msg, (data && data.error) || "设定失败", "err");
  }
  await refreshState();
};

/* ------------------------------------------------------------------ */
/* 流水 / 现行账上传                                                    */
/* ------------------------------------------------------------------ */

async function uploadCsv(path, inputId, msgEl, label) {
  let text;
  try {
    text = await readFileText($(inputId));
  } catch (e) {
    setMsg(msgEl, e.message, "err");
    return;
  }
  const { status, data } = await api(path, {
    method: "POST",
    headers: { "Content-Type": "text/csv; charset=utf-8" },
    body: text,
  });
  if (status === 200 && data.ok) {
    setMsg(
      msgEl,
      `${label}成功：${data.orders} 单` +
        (data.regenerated ? "，名单已按新账重新生成" : ""),
      "ok"
    );
    if (data.regenerated) renderResult(data.regenerated);
  } else if (data && data.kept_previous) {
    setMsg(
      msgEl,
      `换报失败，已沿用上份：${data.error}` +
        (data.previous_version ? `（上份为第 ${data.previous_version} 版）` : ""),
      "err"
    );
  } else {
    setMsg(msgEl, (data && data.error) || `${label}失败`, "err");
  }
  await refreshState();
}

$("#btn-flow").onclick = () =>
  uploadCsv("/api/flow", "#flow-file", $("#flow-msg"), "流水上传");
$("#btn-ledger").onclick = () =>
  uploadCsv("/api/ledger", "#ledger-file", $("#ledger-msg"), "现行账上传");

/* ------------------------------------------------------------------ */
/* 样例                                                                */
/* ------------------------------------------------------------------ */

$("#btn-sample").onclick = async () => {
  const { data } = await api("/api/sample?n=24");
  if (!data) return;
  $("#prices-input").value = JSON.stringify(data.prices);
  setMsg($("#prices-msg"), "已填入样例电价，点「设定电价」保存", "ok");
  $("#run-msg").textContent =
    "样例 CSV 已生成；可点「一键上传样例三件套」直接演示，" +
    `构造时新程序段为位置 ${data.truth.segment[0]}~${data.truth.segment[1]}`;
  window.__sample = data;
};

$("#btn-sample-upload").onclick = async () => {
  if (!window.__sample) {
    const r = await api("/api/sample?n=24");
    window.__sample = r.data;
  }
  const s = window.__sample;
  const postCsv = (path, text) =>
    api(path, {
      method: "POST",
      headers: { "Content-Type": "text/csv; charset=utf-8" },
      body: text,
    });
  const r1 = await api("/api/prices", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prices: s.prices }),
  });
  const r2 = await postCsv("/api/flow", s.flow_csv);
  const r3 = await postCsv("/api/ledger", s.ledger_csv);
  setMsg($("#prices-msg"), r1.status === 200 ? "样例电价已设定" : "电价设定失败",
    r1.status === 200 ? "ok" : "err");
  setMsg($("#flow-msg"), `样例流水已上传：${r2.data.orders} 单`, "ok");
  setMsg($("#ledger-msg"), `样例现行账已上传：${r3.data.orders} 单`, "ok");
  await refreshState();
  if (r3.data.regenerated) renderResult(r3.data.regenerated);
};

/* ------------------------------------------------------------------ */
/* 复算                                                                */
/* ------------------------------------------------------------------ */

$("#btn-run").onclick = async () => {
  const msg = $("#run-msg");
  const { status, data } = await api("/api/result");
  if (status !== 200) {
    setMsg(msg, (data && data.error) || "复算失败", "err");
    $("#result").innerHTML = "";
    return;
  }
  setMsg(msg, "复算完成", "ok");
  renderResult(data);
};

function diffCell(diff) {
  if (diff === 0) return '<td class="diff-zero">0</td>';
  const cls = diff > 0 ? "diff-pos" : "diff-neg";
  return `<td class="${cls}">${diff > 0 ? "+" : ""}${fmt(diff)}</td>`;
}

function renderResult(data) {
  const box = $("#result");
  if (!data.ready) {
    box.innerHTML =
      `<div class="result-box failed"><b>账目未齐备，暂不出名单。</b>` +
      `缺单 ${data.missing_orders.length} 笔：` +
      `<code>${data.missing_orders.join(", ")}</code>` +
      `<br><span class="hint">流水 ${data.n_flow} 单 / 现行账 ${data.n_ledger} 单，` +
      `补齐现行账后重新复算。</span></div>`;
    return;
  }
  const seg = data.segment;
  const segText = seg.empty
    ? "空段（整日未启用新程序，全部按旧口径）"
    : `位置 ${seg.left}~${seg.right}（订单 ${seg.left_order} → ${seg.right_order}）` +
      (seg.all_day ? "，即整日启用" : "");
  let html =
    `<div class="result-box applied">` +
    `<p><b>最少无法解释笔数：<span class="big">${fmt(data.min_unexplained)}</span>` +
    ` / ${data.n_orders} 笔</b>` +
    `（整日未启用时为 ${fmt(data.baseline_unexplained)} 笔）</p>` +
    `<p>一套达到最少笔数的切法：<b>${segText}</b></p>` +
    `<p><b>所有最优切法下都无法解释、必须回查的订单（${data.n_must_review} 笔）：</b>` +
    (data.must_review.length
      ? `<code>${data.must_review.join(", ")}</code>`
      : '<span class="hint">无（每笔都能在某种最优切法下被解释）</span>') +
    `</p></div>`;

  html +=
    `<div class="scroll-x"><table class="grid"><thead><tr>` +
    `<th class="l">#</th><th class="l">订单号</th><th>实收(分)</th>` +
    `<th>旧口径应收</th><th>新口径应收</th><th>实收-旧</th><th>实收-新</th>` +
    `<th>本切法口径</th><th>本切法可解释</th></tr></thead><tbody>`;
  const reviewSet = new Set(data.must_review);
  for (const o of data.orders) {
    const trClass = reviewSet.has(o.order_id)
      ? "review-row"
      : o.program === "new" ? "new-row" : "";
    html +=
      `<tr class="${trClass}">` +
      `<td class="l">${o.pos}</td>` +
      `<td class="l">${o.order_id}${reviewSet.has(o.order_id) ? " ★" : ""}</td>` +
      `<td>${fmt(o.received)}</td>` +
      `<td>${fmt(o.old_bill)}</td>` +
      `<td>${fmt(o.new_bill)}</td>` +
      diffCell(o.old_diff) +
      diffCell(o.new_diff) +
      `<td>${o.program === "new" ? "新程序" : "旧程序"}</td>` +
      `<td>${o.explained ? "✓" : '<span class="diff-neg">✗</span>'}</td>` +
      `</tr>`;
  }
  html += "</tbody></table></div>";
  html +=
    '<p class="hint">★ = 必查订单（所有最优切法下都无法解释）；' +
    "绿色行为展示切法中走新程序的连续段；差额单位均为分。</p>";
  box.innerHTML = html;
}

refreshState();
