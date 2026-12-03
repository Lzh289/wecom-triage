/* 共享工具：请求、格式化、卡片渲染。无框架，无构建步骤。 */

const TIER_LABEL = { P0: "立刻回", P1: "今天回", P2: "有空看", P3: "可忽略" };

/* 开场动画：注入一屏 "For better communication"，字母从左到右逐个出现，
   约 2 秒后自动消失。动画全由 CSS 驱动，这里只负责插入和在结束后移除节点。 */
const INTRO_TEXT = "For better communication";

function playIntro() {
  const reduce = window.matchMedia
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduce || document.getElementById("intro")) return;

  // 每个字母一个 span，靠 --d 拉开出现时间；空格用 &nbsp; 保持不被合并。
  const letters = Array.from(INTRO_TEXT).map((ch, i) => {
    const glyph = ch === " " ? "&nbsp;" : esc(ch);
    return `<span class="intro-letter" style="--d:${i * 42}ms">${glyph}</span>`;
  }).join("");

  const el = document.createElement("div");
  el.id = "intro";
  el.className = "intro";
  el.innerHTML = `<div class="intro-text">${letters}</div>`;
  document.body.appendChild(el);

  const remove = () => el.remove();
  el.addEventListener("animationend", (ev) => {
    if (ev.animationName === "intro-out") remove();
  });
  setTimeout(remove, 3400);        // 兜底：动画事件没触发也要清掉
}

let tokenPromise = null;
async function api(path, body) {
  let token;
  if (body !== undefined) {
    if (!tokenPromise) tokenPromise = api("/api/bootstrap").then(data => data.token)
      .catch(error => { tokenPromise = null; throw error; });
    token = await tokenPromise;
  }
  const opt = body === undefined
    ? {}
    : { method: "POST", headers: { "Content-Type": "application/json", "X-Triage-Token": token }, body: JSON.stringify(body) };
  const res = await fetch(path, opt);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `请求失败 (${res.status})`);
  return data;
}

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function ageText(minutes) {
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${Math.floor(minutes)} 分钟前`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)} 小时前`;
  return `${Math.floor(minutes / 1440)} 天前`;
}

function toast(msg, isErr) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.className = "toast show" + (isErr ? " err" : "");
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = "toast"; }, 2400);
}

/* 渲染一条理由：乘数类单独展示，封顶类默认折叠在内 */
function reasonRows(signals) {
  if (!signals || !signals.length) return "";
  // kind 决定展示顺序：乘数最优先（否则分项加不出总分），
  // note 是不计分的说明（如「免打扰时段」），cap 是内部截断修正，排最后。
  const order = { multiplier: 0, note: 1, delta: 2, cap: 3 };
  const sorted = [...signals].sort((a, b) => {
    const k = order[a.kind] - order[b.kind];
    return k !== 0 ? k : Math.abs(b.delta) - Math.abs(a.delta);
  });
  return sorted.map(s => {
    if (s.kind === "multiplier") {
      return `<div class="reason-row"><span class="d"></span>
        <span>${esc(s.name)} <span class="note">${esc(s.note)}</span></span></div>`;
    }
    const cls = s.delta > 0 ? "pos" : (s.delta < 0 ? "neg" : "");
    const val = s.delta === 0 ? "" : (s.delta > 0 ? `+${s.delta}` : `${s.delta}`);
    return `<div class="reason-row"><span class="d ${cls}">${val}</span>
      <span>${esc(s.name)}${s.note ? ` <span class="note">${esc(s.note)}</span>` : ""}</span></div>`;
  }).join("");
}

/* 渲染一个会话卡片。index 用来做依次浮现的延迟（最多错开 8 张）。 */
function sessionCard(s, opts, index) {
  const minutes = Math.max(0, (Date.now() / 1000 - s.last_time) / 60);
  const pct = Math.max(2, Math.min(100, s.score));
  const actions = opts && opts.actions === false ? "" : `
    <div class="actions">
      <button data-open="${esc(s.username)}" title="在这里阅读不会影响企业微信的已读状态">看消息</button>
      <button data-handle="${esc(s.username)}" title="只在本机隐藏，企业微信里仍是未读">本机忽略</button>
    </div>`;
  return `<div class="card t-${s.tier}" style="--i:${Math.min(index || 0, 8)}">
    <div class="card-head">
      <span class="badge ${s.tier}">${s.tier}</span>
      <span class="name">${esc(s.name)}</span>
      ${s.is_group ? '<span class="meta" style="margin-left:6px">群</span>' : ""}
      <span class="meta">${s.unread} 条未读 · ${ageText(minutes)}</span>
    </div>
    <div class="preview">${esc(s.preview) || '<span style="color:#5a6274">（无文本内容）</span>'}</div>
    <div class="scorebar s-${s.tier}"><i style="width:${pct}%"></i></div>
    <details class="reasons">
      <summary>${s.score.toFixed(0)} 分 · ${TIER_LABEL[s.tier] || ""}　看理由</summary>
      ${reasonRows(s.signals)}
    </details>
    ${actions}
  </div>`;
}

/* 把会话列表按私聊/群聊分两栏渲染 */
function renderColumns(sessions, container, opts) {
  const priv = sessions.filter(s => !s.is_group);
  const grp = sessions.filter(s => s.is_group);
  const block = (title, items, emptyText) => `
    <div>
      <h2 class="col-title">${title}（${items.length}）</h2>
      ${items.length ? items.map((s, i) => sessionCard(s, opts, i)).join("")
                     : `<div class="empty">${emptyText}</div>`}
    </div>`;
  container.innerHTML = block("私聊 · 谁在等我", priv, "没有待回复的私聊")
                       + block("群聊 · 值得看的少数几条", grp, "群聊里没有值得打扰你的消息");
}


/* 采集失败且原因是「数据库加密」时，给出能照做的引导，而不是只弹一句红字。 */
function showEncryptedGuide(detail) {
  const el = document.getElementById("encrypted-guide");
  if (!el) return;
  const note = document.getElementById("encrypted-guide-detail");
  if (note) note.textContent = detail || "";
  el.hidden = false;
}

function bindEncryptedGuide() {
  const close = document.getElementById("encrypted-guide-close");
  if (!close) return;
  close.addEventListener("click", function () {
    const el = document.getElementById("encrypted-guide");
    if (el) el.hidden = true;
  });
}

/* 没有 DOM 的环境（前端单测）不应该报错 */
if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindEncryptedGuide);
  } else {
    bindEncryptedGuide();
  }
}
