"use strict";

const $ = (id) => document.getElementById(id);
const messages = $("messages");
const SAMPLES = [
  "Can someone under 18 who signed a contract cancel it?",
  "How much unpaid leave may eligible workers take for family or medical reasons?",
  "Who introduced the term deep ecology?",
  "What protection do workers have against employer punishment if they report safety problems?",
];

/** Tiny DOM helper: el("div", {class: "x"}, "text", childNode). Text is always inserted as text (no HTML injection). */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) node.append(c);
  return node;
}

function scrollDown() { messages.scrollTop = messages.scrollHeight; }
function addUser(text) { messages.append(el("div", { class: "msg user" }, text)); scrollDown(); }
function addBot(...nodes) {
  const wrap = el("div", { class: "msg bot" }, el("div", { class: "bubble" }, ...nodes));
  messages.append(wrap); scrollDown(); return wrap;
}

/** Passage text with the best sentence wrapped in <mark>. */
function passageNode(text, best) {
  const p = el("p", { class: "passage" });
  const i = best ? text.indexOf(best) : -1;
  if (i < 0) { p.append(text); return p; }
  p.append(text.slice(0, i), el("mark", {}, best), text.slice(i + best.length));
  return p;
}

function sourceLine(r) {
  const parts = [r.book, `trang ${r.page}`];
  if (r.chapter != null) parts.push(`chương ${r.chapter}`);
  if (r.section) parts.push(`mục “${r.section}”`);
  return parts.join(" · ");
}

function pdfButtons(r) {
  return el("div", { class: "btn-row" },
    el("button", { class: "btn-primary", type: "button", onclick: () => openPdf(r) }, "📄 Xem trong PDF"),
    el("a", { class: "btn-link", href: r.pdf_url, target: "_blank", rel: "noopener" }, "Mở PDF gốc ↗"));
}

function renderAnswer(data) {
  const [top, ...rest] = data.results;
  if (!top) { addBot(el("p", {}, "Không tìm thấy đoạn nào trong phạm vi đã chọn.")); return; }
  const nodes = [
    el("div", { class: "answer-label" }, "Câu gần nhất trong sách"),
    el("p", { class: "answer" }, `“${top.best_sentence || top.text.slice(0, 200)}”`),
    el("div", { class: "source" }, sourceLine(top)),
    pdfButtons(top),
  ];
  const all = el("details", { class: "more" }, el("summary", {}, `Xem cả ${data.results.length} đoạn tìm được`));
  for (const r of data.results) {
    all.append(el("div", { class: "card" },
      el("div", { class: "card-head" }, el("strong", {}, `#${r.rank} · ${sourceLine(r)}`),
        el("span", { class: "score" }, `độ giống ${r.score}`)),
      passageNode(r.text, r.best_sentence), pdfButtons(r)));
  }
  nodes.push(all, el("div", { class: "foot" },
    `Cấu hình: ${data.config}. Đây là kết quả tìm kiếm, không phải câu trả lời do LLM viết; hãy mở PDF để kiểm chứng.`));
  addBot(...nodes);
}

async function ask(question) {
  addUser(question);
  const thinking = addBot(el("span", { class: "hint" }, "Đang tìm trong giáo trình…"));
  $("send").disabled = true;
  try {
    const res = await fetch("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, strategy: $("strategy").value, document_id: $("book").value || null }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    thinking.remove();
    renderAnswer(await res.json());
  } catch (err) {
    thinking.remove();
    addBot(el("p", {}, `Lỗi khi tìm kiếm: ${err.message}. Kiểm tra server và Docker đang chạy.`));
  } finally {
    $("send").disabled = false; $("input").focus();
  }
}

/* ---------------- PDF popup ---------------- */
const modal = $("modal");
const view = { doc: null, page: 1, total: 1, chunk: null, strategy: "B", evidencePage: 1, token: 0, url: null, title: "" };

function openPdf(r) {
  Object.assign(view, { doc: r.document_id, page: r.page, chunk: r.chunk_id, evidencePage: r.page,
                        strategy: $("strategy").value, title: r.book });
  $("modal-title").textContent = r.book;
  $("modal-sub").textContent = sourceLine(r).replace(`${r.book} · `, "");
  modal.hidden = false;
  document.body.style.overflow = "hidden";
  loadPage();
}

function closePdf() {
  modal.hidden = true; document.body.style.overflow = "";
  if (view.url) { URL.revokeObjectURL(view.url); view.url = null; }
  $("page-img").removeAttribute("src");
}

async function loadPage() {
  const mine = ++view.token;
  $("modal-body").classList.add("loading");
  $("open-pdf").href = `/pdf/${view.doc}#page=${view.page}`;
  const q = new URLSearchParams({ doc: view.doc, page: view.page, strategy: view.strategy, chunk: view.chunk });
  try {
    const res = await fetch(`/api/page?${q}`);
    if (mine !== view.token) return;                    // a newer page was requested meanwhile
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    view.total = Number(res.headers.get("X-Page-Count")) || view.total;
    const marks = Number(res.headers.get("X-Highlights")) || 0;
    const blob = await res.blob();
    if (mine !== view.token) return;
    if (view.url) URL.revokeObjectURL(view.url);
    view.url = URL.createObjectURL(blob);
    $("page-img").src = view.url;
    $("pageinfo").textContent = `Trang ${view.page} / ${view.total}`;
    $("prev").disabled = view.page <= 1;
    $("next").disabled = view.page >= view.total;
    $("modal-note").textContent = view.page !== view.evidencePage
      ? `Bạn đang xem trang lân cận. Trang chứa bằng chứng là trang ${view.evidencePage}.`
      : marks > 0 ? "Vùng tô vàng là đoạn sách mà hệ thống đã truy xuất."
                  : "Không xác định được vị trí tô vàng trên trang này; đoạn truy xuất nằm trên trang này.";
  } catch (err) {
    if (mine === view.token) $("modal-note").textContent = `Không tải được trang: ${err.message}`;
  } finally {
    if (mine === view.token) $("modal-body").classList.remove("loading");
  }
}

$("prev").addEventListener("click", () => { if (view.page > 1) { view.page--; loadPage(); } });
$("next").addEventListener("click", () => { if (view.page < view.total) { view.page++; loadPage(); } });
modal.addEventListener("click", (e) => { if (e.target.closest("[data-close]")) closePdf(); });
document.addEventListener("keydown", (e) => {
  if (modal.hidden) return;
  if (e.key === "Escape") closePdf();
  if (e.key === "ArrowLeft") $("prev").click();
  if (e.key === "ArrowRight") $("next").click();
});

/* ---------------- init ---------------- */
$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("input").value.trim();
  if (q.length < 2) return;
  $("input").value = "";
  ask(q);
});

(async function init() {
  try {
    for (const b of await (await fetch("/api/books")).json()) $("book").append(el("option", { value: b.id }, b.title));
  } catch { /* the chat itself will show the error */ }
  const chips = el("div", { class: "chips" });
  for (const s of SAMPLES) chips.append(el("button", { class: "chip", type: "button", onclick: () => ask(s) }, s));
  addBot(el("p", {}, "Xin chào! Hỏi mình về nội dung 3 giáo trình: Introduction to Philosophy (chương 9–10), Business Ethics (chương 6–7), Business Law I (chương 6, 7, 9)."),
         el("p", { class: "hint" }, "Mỗi kết quả có nút “Xem trong PDF” để mở đúng trang với đoạn bằng chứng được tô vàng. Thử một câu mẫu:"),
         chips);
  $("input").focus();
})();
