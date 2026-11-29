/* 静态站渲染逻辑:读 data.json,前端完成筛选/搜索/分页。
   数据量级(几千条)下全量内存过滤完全够用,不需要后端。 */
"use strict";

const PER_PAGE = 30;
const TAGS = ["后端", "前端", "算法/大模型", "客户端", "测试", "数据",
              "运维/SRE", "安全", "产品/运营", "硬件/嵌入式"];
let DATA = null;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sourceName = (s) => (s === "nowcoder" ? "牛客" : s === "shixiseng" ? "实习僧" : s);

function chip(text, cls = "chip") {
  return `<span class="${cls}">${esc(text)}</span>`;
}

function renderJobs() {
  const q = $("job-q").value.trim().toLowerCase();
  const city = $("job-city").value;
  const tag = $("job-tag").value;
  const source = $("job-source").value;
  const all = DATA.jobs.filter((j) =>
    (!q || (j.title + " " + j.company).toLowerCase().includes(q)) &&
    (!city || j.city === city) &&
    (!tag || (j.tags || "").split(",").includes(tag)) &&
    (!source || j.source === source));

  $("job-total").textContent = `共 ${all.length} 条`;
  const pages = Math.max(1, Math.ceil(all.length / PER_PAGE));
  const page = Math.min(currentJobPage, pages);
  currentJobPage = page;
  const rows = all.slice((page - 1) * PER_PAGE, page * PER_PAGE);

  $("job-list").innerHTML = rows.length ? rows.map((j) => `
    <div class="card">
      <div class="row-main">
        <a class="title" href="${esc(j.url)}" target="_blank" rel="noopener">${esc(j.title)}</a>
        <span class="salary">${esc(j.salary || "薪资面议")}</span>
      </div>
      <div class="meta">
        <span class="company">${esc(j.company || "—")}</span>
        ${j.city ? chip(j.city) : ""}
        ${j.days_per_week ? chip(j.days_per_week) : ""}
        ${j.duration ? chip(j.duration) : ""}
        ${(j.tags || "").split(",").filter(Boolean).map((t) => chip(t, "chip chip-tag")).join("")}
        ${chip(sourceName(j.source), "chip chip-src")}
        <span class="seen">收录于 ${esc((j.first_seen_at || "").slice(0, 10))}</span>
      </div>
    </div>`).join("")
    : `<p class="empty">没有匹配的岗位</p>`;

  $("job-pager").innerHTML = pages > 1 ? `
    ${page > 1 ? `<a href="#" data-p="${page - 1}">上一页</a>` : ""}
    <span>${page} / ${pages}</span>
    ${page < pages ? `<a href="#" data-p="${page + 1}">下一页</a>` : ""}` : "";
}

function renderPosts() {
  const q = $("post-q").value.trim().toLowerCase();
  const all = DATA.posts.filter((p) =>
    !q || ((p.title + " " + (p.company || "")) + " " + p.excerpt).toLowerCase().includes(q));
  $("post-total").textContent = `共 ${all.length} 条`;
  const pages = Math.max(1, Math.ceil(all.length / PER_PAGE));
  const page = Math.min(currentPostPage, pages);
  currentPostPage = page;
  const rows = all.slice((page - 1) * PER_PAGE, page * PER_PAGE);

  $("post-list").innerHTML = rows.length ? rows.map((p) => `
    <div class="card">
      <a class="title" href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.title)}</a>
      <p class="excerpt">${esc(p.excerpt)}</p>
      <div class="meta">
        ${p.company ? `<span class="company">${esc(p.company)}</span>` : ""}
        ${p.category ? chip(p.category, "chip chip-tag") : ""}
        ${p.author ? chip(p.author) : ""}
        ${p.publish_time ? chip(p.publish_time) : ""}
        ${chip(sourceName(p.source) + "面经", "chip chip-src")}
        <span class="seen">收录于 ${esc((p.first_seen_at || "").slice(0, 10))}</span>
      </div>
    </div>`).join("")
    : `<p class="empty">没有匹配的面经</p>`;

  $("post-pager").innerHTML = pages > 1 ? `
    ${page > 1 ? `<a href="#" data-p="${page - 1}">上一页</a>` : ""}
    <span>${page} / ${pages}</span>
    ${page < pages ? `<a href="#" data-p="${page + 1}">下一页</a>` : ""}` : "";
}

let currentJobPage = 1;
let currentPostPage = 1;

function switchTab(name) {
  document.querySelectorAll("nav a[data-tab]").forEach((a) =>
    a.classList.toggle("active", a.dataset.tab === name));
  $("tab-jobs").hidden = name !== "jobs";
  $("tab-posts").hidden = name !== "posts";
}

async function init() {
  const resp = await fetch("data.json");
  DATA = await resp.json();
  const genAt = (DATA.generated_at || "").replace("T", " ");
  $("meta-line").textContent =
    `岗位 ${DATA.stats.jobs_total} 条 · 面经 ${DATA.stats.posts_total} 条 · 快照生成于 ${genAt}(Actions 每日自动更新)`;

  const cities = [...new Set(DATA.jobs.map((j) => j.city).filter(Boolean))].sort();
  $("job-city").insertAdjacentHTML("beforeend",
    cities.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join(""));
  $("job-tag").insertAdjacentHTML("beforeend",
    TAGS.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join(""));

  $("job-filter").addEventListener("submit", (e) => { e.preventDefault(); currentJobPage = 1; renderJobs(); });
  $("post-filter").addEventListener("submit", (e) => { e.preventDefault(); currentPostPage = 1; renderPosts(); });
  for (const id of ["job-city", "job-tag", "job-source"]) {
    $(id).addEventListener("change", () => { currentJobPage = 1; renderJobs(); });
  }
  $("job-pager").addEventListener("click", (e) => {
    if (e.target.dataset.p) { e.preventDefault(); currentJobPage = +e.target.dataset.p; renderJobs(); }
  });
  $("post-pager").addEventListener("click", (e) => {
    if (e.target.dataset.p) { e.preventDefault(); currentPostPage = +e.target.dataset.p; renderPosts(); }
  });
  document.querySelectorAll("nav a[data-tab]").forEach((a) =>
    a.addEventListener("click", (e) => { e.preventDefault(); switchTab(a.dataset.tab); }));

  renderJobs();
  renderPosts();
}

init();
