/* 静态站渲染逻辑:读 data.json,前端完成筛选/搜索/分页。
   数据量级(几千条)下全量内存过滤完全够用,不需要后端。
   - 筛选/页码/标签页状态写入 URL query,可分享、可回退(评审 #8)
   - data.json 加载失败显示错误与重试入口,不再永远"加载中"
   - 链接只放行 http(s),防止 javascript: 伪协议注入 */
"use strict";

const PER_PAGE = 30;
const TAGS = ["后端", "前端", "算法/大模型", "客户端", "测试", "数据",
              "运维/SRE", "安全", "产品/运营", "硬件/嵌入式"];

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sourceName = (s) => (s === "nowcoder" ? "牛客" : s === "shixiseng" ? "实习僧" : s);
const safeUrl = (u) => (/^https?:\/\//i.test(String(u)) ? esc(u) : "#");
const formatDay = (iso) => {
  const d = new Date(iso);
  return isNaN(d) ? esc(String(iso || "").slice(0, 10))
    : d.toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai" });
};
function chip(text, cls = "chip") {
  return `<span class="${cls}">${esc(text)}</span>`;
}

let DATA = null;
let state = { tab: "jobs", jq: "", jcity: "", jtag: "", jsource: "", jp: 1,
              pq: "", pp: 1, jfav: false };

function readStateFromUrl() {
  const q = new URLSearchParams(location.search);
  state.tab = q.get("tab") === "posts" || q.get("tab") === "stats" ? q.get("tab") : "jobs";
  state.jq = q.get("q") || ""; state.jcity = q.get("city") || "";
  state.jtag = q.get("tag") || ""; state.jsource = q.get("source") || "";
  state.jp = Math.max(1, parseInt(q.get("page"), 10) || 1);
  state.pq = q.get("pq") || "";
  state.pp = Math.max(1, parseInt(q.get("ppage"), 10) || 1);
  state.jfav = q.get("fav") === "1";
}

function writeStateToUrl() {
  const q = new URLSearchParams();
  if (state.tab !== "jobs") q.set("tab", state.tab);
  if (state.jq) q.set("q", state.jq);
  if (state.jcity) q.set("city", state.jcity);
  if (state.jtag) q.set("tag", state.jtag);
  if (state.jsource) q.set("source", state.jsource);
  if (state.jp > 1) q.set("page", state.jp);
  if (state.pq) q.set("pq", state.pq);
  if (state.pp > 1) q.set("ppage", state.pp);
  if (state.jfav) q.set("fav", "1");
  const qs = q.toString();
  // pushState 而非 replaceState:浏览器后退可以逐步回退筛选(评审二)
  history.pushState(null, "", location.pathname + (qs ? "?" + qs : ""));
}

function pagerHtml(page, pages, param) {
  if (pages <= 1) return "";
  const link = (p, label) =>
    `<a href="#" data-pager="${param}:${p}">${label}</a>`;
  return `${page > 1 ? link(page - 1, "上一页") : ""}
    <span>${page} / ${pages}</span>
    ${page < pages ? link(page + 1, "下一页") : ""}`;
}

/* "上次访问后新增"标记(评审五引入,评审六重构):
   按 src_id 记录已读集合,而不是整站时间戳——
   时间戳会被任何筛选/翻页/切 tab 提前消费掉;
   已读集合只在岗位 tab 真正可见时写入,直接打开 ?tab=posts 不消费。 */
const SEEN_KEY = "ir_seen_jobs";
function loadSeen() {
  try { return new Set(JSON.parse(localStorage.getItem(SEEN_KEY) || "[]")); }
  catch (e) { return new Set(); }
}
function persistSeen(seen) {
  try {
    // 只保留最近 2000 个,防止 localStorage 无限膨胀(评审七 #4 的上限)
    localStorage.setItem(SEEN_KEY, JSON.stringify([...seen].slice(-2000)));
  } catch (e) { /* 隐私模式等场景静默降级 */ }
}

/* 收藏(评审七:与新标共用 localStorage,无需后端)
   ir_favorites 存 src_id 集合;导出为客户端生成 CSV(BOM + 引号转义)。 */
const FAV_KEY = "ir_favorites";
function loadFavs() {
  try { return new Set(JSON.parse(localStorage.getItem(FAV_KEY) || "[]")); }
  catch (e) { return new Set(); }
}
function persistFavs(favs) {
  try { localStorage.setItem(FAV_KEY, JSON.stringify([...favs])); }
  catch (e) { /* 忽略 */ }
}

function renderJobs() {
  const kw = state.jq.trim().toLowerCase();
  const favs = loadFavs();
  const all = DATA.jobs.filter((j) =>
    (!kw || (j.title + " " + j.company).toLowerCase().includes(kw)) &&
    (!state.jcity || j.city === state.jcity) &&
    (!state.jtag || (j.tags || "").split(",").includes(state.jtag)) &&
    (!state.jsource || j.source === state.jsource) &&
    (!state.jfav || favs.has(j.src_id)));

  // 跨源合并(评审六):规范化 key(公司+标题+城市)相同的岗位合成一张卡,
  // 其余来源以"另见"链接保留——两源收录同一岗位时不再显示两条
  const primaryByKey = new Map();
  const cards = [];
  for (const j of all) {
    const k = j.dedup_key || "";
    if (k && primaryByKey.has(k)) {
      primaryByKey.get(k).alts.push(j);
    } else {
      const card = Object.assign({}, j, { alts: [] });
      if (k) primaryByKey.set(k, card);
      cards.push(card);
    }
  }
  $("job-total").textContent = all.length === cards.length
    ? `共 ${all.length} 条`
    : `共 ${all.length} 条(含同岗合并后 ${cards.length} 条)`;
  const seen = loadSeen();
  // 薪资速览:筛选结果里结构化日薪的平均值(周期非"天"的岗位不参与)
  const daily = all.filter((j) => j.salary_period === "天" && j.salary_max);
  $("job-avg").textContent = daily.length >= 3
    ? `平均 ${Math.round(daily.reduce((s, j) =>
        s + ((j.salary_min || j.salary_max) + j.salary_max) / 2, 0) / daily.length)} 元/天(${daily.length} 条)`
    : "";
  const pages = Math.max(1, Math.ceil(cards.length / PER_PAGE));
  state.jp = Math.min(state.jp, pages);
  const rows = cards.slice((state.jp - 1) * PER_PAGE, state.jp * PER_PAGE);

  $("job-list").innerHTML = rows.length ? rows.map((j) => `
    <div class="card">
      <div class="row-main">
        <a class="title" href="${safeUrl(j.url)}" target="_blank" rel="noopener">${esc(j.title)}</a>
        <span class="row-main-right">
          <span class="salary">${esc(j.salary || "薪资面议")}</span>
          <button type="button" class="fav-btn${favs.has(j.src_id) ? " on" : ""}"
                  data-fav="${esc(j.src_id)}" title="收藏/取消收藏">
            ${favs.has(j.src_id) ? "★" : "☆"}
          </button>
        </span>
      </div>
      <div class="meta">
        <span class="company">${esc(j.company || "—")}</span>
        ${j.city ? chip(j.city) : ""}
        ${j.days_per_week ? chip(j.days_per_week) : ""}
        ${j.duration ? chip(j.duration) : ""}
        ${(j.tags || "").split(",").filter(Boolean).map((t) => chip(t, "chip chip-tag")).join("")}
        ${chip(sourceName(j.source), "chip chip-src")}
        ${j.alts.map((a) => `<a class="chip chip-src" href="${safeUrl(a.url)}" target="_blank" rel="noopener" title="同一岗位的另一个来源">另见 ${sourceName(a.source)}</a>`).join("")}
        ${!seen.has(j.src_id) ? chip("新", "chip chip-new") : ""}
        <span class="seen">收录于 ${formatDay(j.first_seen_at)}</span>
      </div>
    </div>`).join("")
    : `<p class="empty">没有匹配的岗位</p>`;
  // 已读标记:仅当岗位 tab 真正可见、且用户看到了这几行时才写入
  if (state.tab === "jobs" && rows.length) {
    const updated = loadSeen();
    rows.forEach((j) => updated.add(j.src_id));
    persistSeen(updated);
  }
  $("job-pager").innerHTML = pagerHtml(state.jp, pages, "jp");
}

function renderPosts() {
  const kw = state.pq.trim().toLowerCase();
  // 全文检索:标题/公司/摘要/正文都在搜索范围内(评审二:FTS5 同款语义)
  const all = DATA.posts.filter((p) =>
    !kw || ((p.title + " " + (p.company || "")).toLowerCase() + " "
      + (p.excerpt || "").toLowerCase() + " " + (p.content || "").toLowerCase()).includes(kw));
  $("post-total").textContent = `共 ${all.length} 条`;
  const pages = Math.max(1, Math.ceil(all.length / PER_PAGE));
  state.pp = Math.min(state.pp, pages);
  const rows = all.slice((state.pp - 1) * PER_PAGE, state.pp * PER_PAGE);

  $("post-list").innerHTML = rows.length ? rows.map((p) => `
    <div class="card">
      <a class="title" href="${safeUrl(p.url)}" target="_blank" rel="noopener">${esc(p.title)}</a>
      <p class="excerpt">${esc(p.excerpt)}</p>
      <div class="meta">
        ${p.company ? `<span class="company">${esc(p.company)}</span>` : ""}
        ${p.category ? chip(p.category, "chip chip-tag") : ""}
        ${p.author ? chip(p.author) : ""}
        ${p.publish_time ? chip(formatDay(p.publish_time)) : ""}
        ${chip(sourceName(p.source) + "面经", "chip chip-src")}
        <span class="seen">收录于 ${formatDay(p.first_seen_at)}</span>
      </div>
    </div>`).join("")
    : `<p class="empty">没有匹配的面经</p>`;
  $("post-pager").innerHTML = pagerHtml(state.pp, pages, "pp");
}

function applyStateToControls() {
  $("job-q").value = state.jq; $("job-city").value = state.jcity;
  $("job-tag").value = state.jtag; $("job-source").value = state.jsource;
  $("job-fav").checked = state.jfav;
  $("post-q").value = state.pq;
  document.querySelectorAll("nav a[data-tab]").forEach((a) =>
    a.classList.toggle("active", a.dataset.tab === state.tab));
  $("tab-jobs").hidden = state.tab !== "jobs";
  $("tab-posts").hidden = state.tab !== "posts";
  $("tab-stats").hidden = state.tab !== "stats";
}

function renderStats() {
  renderSalaryByCity();
  renderTrend();
}

function renderSalaryByCity() {
  const daily = DATA.jobs.filter((j) => j.salary_period === "天" && j.salary_max);
  const byCity = {};
  for (const j of daily) {
    if (!j.city) continue;
    const mid = ((j.salary_min || j.salary_max) + j.salary_max) / 2;
    (byCity[j.city] = byCity[j.city] || []).push(mid);
  }
  const ranked = Object.entries(byCity)
    .map(([city, vals]) => [city, Math.round(vals.reduce((a, b) => a + b, 0) / vals.length), vals.length])
    .sort((a, b) => b[1] - a[1]).slice(0, 10);
  const max = ranked.length ? ranked[0][1] : 0;
  $("chart-salary").innerHTML = ranked.length ? ranked.map(([city, avg, n]) => `
    <div class="bar-row">
      <span class="bar-label">${esc(city)}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${max ? Math.round(avg / max * 100) : 0}%"></div></div>
      <span class="bar-value">${avg} 元/天 · ${n} 条</span>
    </div>`).join("")
    : `<p class="empty">还没有结构化薪资数据</p>`;
}

function renderTrend() {
  const days = [];
  const today = new Date();
  for (let i = 29; i >= 0; i--) {
    const d = new Date(today.getTime() - i * 86400000);
    days.push(d.toISOString().slice(0, 10));
  }
  const counts = Object.fromEntries(days.map((d) => [d, 0]));
  for (const j of DATA.jobs) {
    const day = (j.first_seen_at || "").slice(0, 10);
    if (day in counts) counts[day] += 1;
  }
  const vals = days.map((d) => counts[d]);
  const maxV = Math.max(1, ...vals);
  const W = 640, H = 140, PAD = 24;
  const pts = vals.map((v, i) =>
    `${PAD + i * ((W - PAD * 2) / (vals.length - 1))},${H - PAD - v / maxV * (H - PAD * 2)}`);
  const labels = days.map((d, i) => (i % 7 === 0 || i === vals.length - 1)
    ? `<text x="${PAD + i * ((W - PAD * 2) / (vals.length - 1))}" y="${H - 6}" font-size="10" fill="#8a8a92" text-anchor="middle">${d.slice(5)}</text>` : "").join("");
  $("chart-trend").innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" role="img" aria-label="近30天岗位收录趋势">
      <polyline points="${pts.join(" ")}" fill="none" stroke="#2f6bff" stroke-width="2"/>
      ${vals.map((v, i) => `<circle cx="${pts[i].split(",")[0]}" cy="${pts[i].split(",")[1]}" r="2.5" fill="#2f6bff"/>`).join("")}
      <text x="${W - PAD}" y="${PAD - 6}" font-size="11" fill="#8a8a92" text-anchor="end">单日最高 ${maxV} 条</text>
      ${labels}
    </svg>`;
}

function renderAll(pushUrl) {
  applyStateToControls();
  if (pushUrl !== false) writeStateToUrl();  // popstate 回退时不重复入栈
  if (DATA) { renderJobs(); renderPosts(); renderStats(); }
}

window.addEventListener("popstate", () => {
  readStateFromUrl();
  renderAll(false);
});

function exportFavorites() {
  const favs = loadFavs();
  const rows = DATA.jobs.filter((j) => favs.has(j.src_id));
  if (!rows.length) { alert("还没有收藏的岗位——点击岗位卡片右上角的 ☆ 收藏"); return; }
  const header = "title,company,city,salary,days_per_week,duration,url,first_seen_at";
  const lines = rows.map((j) =>
    [j.title, j.company, j.city, j.salary, j.days_per_week, j.duration,
     j.url, j.first_seen_at]
      .map((v) => `"${String(v ?? "").replace(/"/g, '""')}"`).join(","));
  // BOM 让 Excel 直接打开不乱码
  const blob = new Blob(["\uFEFF" + header + "\n" + lines.join("\n")],
                        { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "收藏岗位.csv";
  a.click();
  URL.revokeObjectURL(a.href);
}

function showError(message) {
  $("meta-line").innerHTML =
    `${esc(message)} <button id="retry-btn" type="button">重试</button>`;
  $("job-list").innerHTML = "";
  $("post-list").innerHTML = "";
  $("retry-btn").addEventListener("click", init);
}

async function loadData() {
  $("meta-line").textContent = "数据加载中…";
  try {
    const resp = await fetch("data.json");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    DATA = await resp.json();
    // 快照时间(UTC)转北京时间展示,对中文访客更直观(评审四 #5)
    const genDate = new Date((DATA.generated_at || "").replace(" ", "T"));
    const genAt = isNaN(genDate) ? (DATA.generated_at || "")
      : genDate.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
    $("meta-line").textContent =
      `岗位 ${DATA.stats.jobs_total} 条 · 面经 ${DATA.stats.posts_total} 条 · 快照生成于 ${genAt}(北京时间,Actions 每日自动更新)`;
    const cities = [...new Set(DATA.jobs.map((j) => j.city).filter(Boolean))].sort();
    $("job-city").insertAdjacentHTML("beforeend",
      cities.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join(""));
    $("job-tag").insertAdjacentHTML("beforeend",
      TAGS.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join(""));
    renderAll();
  } catch (err) {
    showError(`数据加载失败:${err.message}。请刷新或点击重试;若持续失败请到 GitHub 提 issue。`);
  }
}

let listenersBound = false;

function init() {
  readStateFromUrl();
  if (!listenersBound) {  // 重试只重新拉数据,不重复注册监听
    listenersBound = true;
    $("job-filter").addEventListener("submit", (e) => {
      e.preventDefault();
      state.jq = $("job-q").value; state.jp = 1; renderAll();
    });
    $("post-filter").addEventListener("submit", (e) => {
      e.preventDefault();
      state.pq = $("post-q").value; state.pp = 1; renderAll();
    });
    for (const id of ["job-city", "job-tag", "job-source"]) {
      $(id).addEventListener("change", () => {
        state.jcity = $("job-city").value; state.jtag = $("job-tag").value;
        state.jsource = $("job-source").value; state.jp = 1;
        renderAll();
      });
    }
    $("job-fav").addEventListener("change", () => {
      state.jfav = $("job-fav").checked; state.jp = 1; renderAll();
    });
    $("mark-all-seen").addEventListener("click", () => {
      const kw = state.jq.trim().toLowerCase();
      const favs = loadFavs();
      const matched = DATA.jobs.filter((j) =>
        (!kw || (j.title + " " + j.company).toLowerCase().includes(kw)) &&
        (!state.jcity || j.city === state.jcity) &&
        (!state.jtag || (j.tags || "").split(",").includes(state.jtag)) &&
        (!state.jsource || j.source === state.jsource) &&
        (!state.jfav || favs.has(j.src_id)));
      const seen = loadSeen();
      matched.forEach((j) => seen.add(j.src_id));
      persistSeen(seen);
      renderJobs();
    });
    $("export-fav").addEventListener("click", exportFavorites);
    $("job-list").addEventListener("click", (e) => {
      const btn = e.target.closest(".fav-btn");
      if (!btn) return;
      const favs = loadFavs();
      if (favs.has(btn.dataset.fav)) favs.delete(btn.dataset.fav);
      else favs.add(btn.dataset.fav);
      persistFavs(favs);
      renderJobs();  // 星标即时翻转,不影响筛选状态
    });
    $("job-pager").addEventListener("click", (e) => {
      if (e.target.dataset.pager) { e.preventDefault();
        state.jp = +e.target.dataset.pager.split(":")[1]; renderAll(); }
    });
    $("post-pager").addEventListener("click", (e) => {
      if (e.target.dataset.pager) { e.preventDefault();
        state.pp = +e.target.dataset.pager.split(":")[1]; renderAll(); }
    });
    document.querySelectorAll("nav a[data-tab]").forEach((a) =>
      a.addEventListener("click", (e) => {
        e.preventDefault();
        state.tab = a.dataset.tab; renderAll();
      }));
  }
  loadData();
}

init();
