"use strict";
// Video library tab: finished videos grouped by day, with status, caption/hashtags,
// preview, download and removal. Uses $, h, api, toast from app.js.

let libItems = [];
let libStatuses = {};
let libView = "production";
const libCardCache = new Map();
const UNPOSTED = ["pending", "not_posted"];
// Hundreds of videos on one page made it slow (cards, posters) on phones and through the tunnel.
const LIB_PAGE_SIZE = 24;
let libPage = 1;

// ------------------------------------------------------------ tabs
function showView(view) {
  libView = view;
  document.querySelectorAll(".view-tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.view === view));
  $("viewProduction").classList.toggle("hidden", view !== "production");
  $("productionActions").classList.toggle("hidden", view !== "production");
  $("viewLibrary").classList.toggle("hidden", view !== "library");
  localStorageSet("acv-view", view);
  if (view === "library") loadLibrary();
  else if (typeof poll === "function") poll(); // task list was paused while hidden
}
document.querySelectorAll(".view-tab").forEach((tab) => tab.addEventListener("click", () => showView(tab.dataset.view)));

// ------------------------------------------------------------ data
async function loadLibrary() {
  try {
    const data = await api("/api/library");
    libItems = data.items;
    libStatuses = data.statuses;
    fillLibFilters();
    renderLibrary();
  } catch (error) {
    toast("Không tải được thư viện: " + error.message);
  }
}

function captionText(item) {
  return [item.caption, (item.hashtags || []).join(" ")].filter(Boolean).join("\n\n");
}

function formatDay(day) {
  const d = new Date(day + "T00:00:00");
  if (isNaN(d)) return day;
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const diff = Math.round((today - d) / 86400000);
  const label = d.toLocaleDateString("vi-VN", {weekday: "long", day: "2-digit", month: "2-digit", year: "numeric"});
  return diff === 0 ? "Hôm nay · " + label : diff === 1 ? "Hôm qua · " + label : label;
}

function fillSelect(select, values, labelFn) {
  const current = select.value;
  const first = select.options[0];
  select.replaceChildren(first);
  values.forEach((value) => select.append(h("option", {value}, labelFn(value))));
  if ([...select.options].some((o) => o.value === current)) select.value = current;
}

function fillLibFilters() {
  const days = [...new Set(libItems.map((i) => i.date))].sort().reverse();
  fillSelect($("libDate"), days, formatDay);
  fillSelect($("libStatus"), Object.keys(libStatuses), (s) => libStatuses[s]);
  const products = [...new Set(libItems.map((i) => i.product))].sort();
  fillSelect($("libProduct"), products, (p) => {
    const item = libItems.find((i) => i.product === p);
    return item && item.product_name && item.product_name !== p ? p + " — " + item.product_name : p;
  });
  const waiting = libItems.filter((i) => i.status === "pending").length;
  $("libBadge").textContent = waiting;
  $("libBadge").classList.toggle("hidden", !waiting);
}

function filteredItems() {
  const day = $("libDate").value;
  const status = $("libStatus").value;
  const product = $("libProduct").value;
  const q = $("libSearch").value.trim().toLowerCase();
  return libItems.filter((i) =>
    (!day || i.date === day) && (!status || i.status === status) && (!product || i.product === product) &&
    (!q || [i.product, i.product_name, i.title, i.caption, (i.hashtags || []).join(" ")].join(" ").toLowerCase().includes(q)));
}

// ------------------------------------------------------------ actions
async function setStatus(item, status) {
  const updated = await api("/api/library/" + item.id, {
    method: "PATCH", headers: {"Content-Type": "application/json"}, body: JSON.stringify({status}),
  });
  Object.assign(item, updated, {status_label: libStatuses[updated.status]});
  return item;
}

async function downloadItem(item) {
  if (!item.file_exists) return toast("File video không còn trên ổ đĩa.");
  if (item.status === "error") {
    if (!confirm("Video này đang bị đánh dấu LỖI:\n" + (item.error_reason || "") + "\n\nVẫn tải về?")) return;
  } else if (item.status === "posted") {
    if (!confirm("Video này ĐÃ ĐƯỢC ĐĂNG" + (item.status_changed_at ? " (" + item.status_changed_at.replace("T", " ") + ")" : "") +
      ".\nBạn có muốn tải tiếp không?")) return;
  } else if (UNPOSTED.includes(item.status)) {
    const markPosted = confirm("Tải video \"" + (item.title || item.product) + "\".\n\n" +
      "Tự động chuyển trạng thái sang \"Đã đăng\"?\n" +
      "• OK: tải về và đánh dấu Đã đăng\n• Huỷ: chỉ tải về, giữ trạng thái \"" + libStatuses[item.status] + "\"");
    if (markPosted) {
      try { await setStatus(item, "posted"); } catch (error) { toast("Không đổi được trạng thái: " + error.message); }
    }
  }
  const link = h("a", {href: "/api/library/" + item.id + "/file", download: ""});
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(loadLibrary, 1500); // refresh download count / status
}

async function copyCaption(item) {
  const text = captionText(item);
  if (!text) return toast("Video này chưa có caption.");
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = h("textarea", {style: "position:fixed;opacity:0"});
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast("Đã copy caption + hashtag.");
}

async function removeItem(item) {
  if (!confirm("Xoá video \"" + (item.title || item.product) + "\" khỏi thư viện?\nFile video vẫn được giữ trong thư mục output.")) return;
  try {
    await api("/api/library/" + item.id, {method: "DELETE"});
    libItems = libItems.filter((i) => i.id !== item.id);
    libCardCache.delete(item.id);
    fillLibFilters();
    renderLibrary();
  } catch (error) {
    toast("Không xoá được: " + error.message);
  }
}

// ------------------------------------------------------------ render
// Videos load only when their card scrolls into view (a day can hold dozens of them);
// the 9:16 frame is reserved by CSS so cards never jump.
const shortTime = (iso) => (iso || "").replace("T", " ").slice(0, 16);

function libCard(item) {
  const sig = JSON.stringify([item.status, item.caption, item.hashtags, item.downloads, item.file_exists, item.video_url, item.error_reason]);
  const cached = libCardCache.get(item.id);
  if (cached && cached.sig === sig) return cached.node;
  stopPlayerIn(cached && cached.node); // the card is rebuilt: do not leave its video playing unseen

  const statusSelect = h("select", {title: "Đổi trạng thái"},
    Object.entries(libStatuses).map(([value, label]) => h("option", {value, selected: value === item.status}, label)));
  statusSelect.addEventListener("change", async () => {
    if (statusSelect.value === "error") {
      // A faulty video always needs a reason (it goes to the error log).
      const saved = await askErrorReason(item);
      if (!saved) statusSelect.value = item.status;
      return;
    }
    try { await setStatus(item, statusSelect.value); renderLibrary(); fillLibFilters(); }
    catch (error) { toast(error.message); statusSelect.value = item.status; }
  });

  let media;
  if (item.file_exists) {
    media = videoPlayer(item.video_url);
  } else {
    media = h("div", {class: "nofile"}, "File video không còn trên ổ đĩa");
  }
  const caption = item.caption
    ? h("div", {class: "lib-caption", title: "Bấm để xem đầy đủ"}, item.caption)
    : h("div", {class: "lib-caption none"}, "Chưa có caption");
  if (item.caption) caption.addEventListener("click", () => caption.classList.toggle("open"));

  const node = h("article", {class: "lib-card s-" + item.status},
    h("div", {class: "lib-thumb"},
      media,
      h("span", {class: "lib-status"}, libStatuses[item.status] || item.status),
      item.downloads ? h("span", {class: "lib-dl", title: "Lần tải cuối: " + shortTime(item.last_download_at)}, "⬇ " + item.downloads) : null),
    h("div", {class: "lib-body"},
      h("div", {class: "lib-title", title: item.title}, item.title || ("Kịch bản " + (item.variant_index || ""))),
      h("div", {class: "lib-meta"}, "KB" + (item.variant_index || "?") + " · " + shortTime(item.created_at).slice(11) +
        (item.account ? " · " + item.account.split("@")[0] : "") +
        ((item.mode || {}).engine === "dola" ? "" : (item.mode || {}).engine === "muse" ? " · Muse" : "")),
      item.status === "error" && item.error_reason ? h("div", {class: "lib-error", title: "Bấm để sửa lý do",
        onclick: () => askErrorReason(item)},
        h("b", {}, "⚠ Lỗi · " + (item.error_by || "?") + " · " + shortTime(item.error_at)), item.error_reason) : null,
      caption,
      (item.hashtags || []).length ? h("div", {class: "lib-tags", title: item.hashtags.join(" ")}, item.hashtags.join(" ")) : null),
    h("div", {class: "lib-foot"},
      statusSelect,
      h("div", {class: "lib-btns"},
        h("button", {type: "button", class: "primary", onclick: () => downloadItem(item)}, "⬇ Tải về"),
        h("button", {type: "button", title: "Copy caption + hashtag", onclick: () => copyCaption(item)}, "📋"),
        h("button", {type: "button", title: "Tạo lại video này (Muse hoặc Dola)", onclick: () => openRegenerate(item)}, "↻"),
        h("button", {type: "button", class: "danger", title: "Xoá khỏi thư viện", onclick: () => removeItem(item)}, "🗑"))));
  libCardCache.set(item.id, {sig, node});
  return node;
}

function groupBy(items, key) {
  const map = new Map();
  items.forEach((item) => map.set(key(item), [...(map.get(key(item)) || []), item]));
  return map;
}

function statusCounts(items) {
  return Object.keys(libStatuses)
    .map((s) => [s, items.filter((i) => i.status === s).length])
    .filter(([, n]) => n)
    .map(([s, n]) => h("span", {class: "tag st-" + s}, n + " " + libStatuses[s].toLowerCase()));
}

function libPager(pages) {
  if (pages <= 1) return [];
  const go = (page) => {
    libPage = page;
    renderLibrary();
    $("libSummary").scrollIntoView({behavior: "smooth", block: "start"});
  };
  const nums = [...new Set([1, libPage - 1, libPage, libPage + 1, pages])].filter((n) => n >= 1 && n <= pages).sort((a, b) => a - b);
  const buttons = [];
  nums.forEach((n, i) => {
    if (i && n - nums[i - 1] > 1) buttons.push(h("span", {class: "gap"}, "…"));
    buttons.push(h("button", {type: "button", class: n === libPage ? "active" : "", onclick: () => go(n)}, String(n)));
  });
  return [
    h("button", {type: "button", disabled: libPage <= 1, onclick: () => go(libPage - 1)}, "‹ Trước"),
    ...buttons,
    h("button", {type: "button", disabled: libPage >= pages, onclick: () => go(libPage + 1)}, "Sau ›"),
  ];
}

function renderLibrary() {
  const all = filteredItems();
  const pages = Math.max(1, Math.ceil(all.length / LIB_PAGE_SIZE));
  libPage = Math.min(Math.max(1, libPage), pages);
  const items = all.slice((libPage - 1) * LIB_PAGE_SIZE, libPage * LIB_PAGE_SIZE);
  const allByDay = groupBy(all, (i) => i.date);
  $("libPagerTop").replaceChildren(...libPager(pages));
  $("libPager").replaceChildren(...libPager(pages));
  $("libPageInfo").textContent = pages > 1
    ? "Trang " + libPage + "/" + pages + " · video " + ((libPage - 1) * LIB_PAGE_SIZE + 1) + "–" + ((libPage - 1) * LIB_PAGE_SIZE + items.length) + " / " + all.length
    : "";
  $("libEmpty").classList.toggle("hidden", libItems.length > 0);
  const count = (s) => all.filter((i) => i.status === s).length;
  $("libSummary").replaceChildren(
    h("div", {class: "stat"}, h("b", {}, all.length), "Video"),
    ...Object.entries(libStatuses).map(([s, label]) => h("div", {class: "stat st s-" + s}, h("b", {class: "st-" + s}, count(s)), label)));

  // Day -> product -> cards. Sections and cards are reused so a playing <video> keeps playing.
  const list = $("libList");
  const byDay = groupBy(items, (i) => i.date);
  const sections = [...byDay.keys()].sort().reverse().map((day) => {
    const dayItems = byDay.get(day);
    let section = list.querySelector(':scope > [data-day="' + day + '"]');
    if (!section) {
      section = h("section", {class: "lib-day", "data-day": day},
        h("div", {class: "lib-day-head"}, h("h2"), h("span")), h("div", {class: "lib-day-body"}));
    }
    section.querySelector(".lib-day-head h2").textContent = formatDay(day);
    const wholeDay = allByDay.get(day) || dayItems; // counts cover the whole day, not just this page
    section.querySelector(".lib-day-head span").replaceChildren(wholeDay.length + " video · ", ...statusCounts(wholeDay));
    const body = section.querySelector(".lib-day-body");
    const byProduct = groupBy(dayItems, (i) => i.product);
    const groups = [...byProduct.keys()].sort().map((product) => {
      const productItems = byProduct.get(product).sort((a, b) => (a.variant_index || 0) - (b.variant_index || 0));
      let group = body.querySelector(':scope > [data-product="' + CSS.escape(product) + '"]');
      if (!group) {
        group = h("div", {class: "lib-product", "data-product": product},
          h("div", {class: "lib-product-head"}, h("h3"), h("span", {class: "count"})), h("div", {class: "lib-row"}));
      }
      const name = productItems[0].product_name;
      group.querySelector("h3").textContent = name && name !== product ? name : product;
      group.querySelector(".count").replaceChildren(product + " · " + productItems.length + " video ", ...statusCounts(productItems));
      syncChildren(group.querySelector(".lib-row"), productItems.map(libCard));
      return group;
    });
    body.classList.add("lib-day");
    syncChildren(body, groups);
    return section;
  });
  syncChildren(list, sections);
  // A video playing on a card that is no longer shown (other page / filter) would keep downloading.
  if (activePlayer && !document.body.contains(activePlayer.box)) activePlayer.stop();
}

// ------------------------------------------------------------ faulty video
const ERROR_REASONS = [
  "Video không đúng sản phẩm mẫu", "Bao bì / nhãn bị sai", "Mở thùng sai (rạch sai đường, nhảy cảnh)",
  "Chuyển động giật, vô lý", "Lộ mặt người", "Có chữ / mã QR", "Sai thời lượng / ghép lỗi", "Âm thanh / hình mờ",
];
const errorDialog = $("errorDialog");
let errorResolve = null;

function askErrorReason(item) {
  $("errorVideoName").textContent = (item.product_name || item.product) + " · KB" + (item.variant_index || "?") + " · " + (item.title || "");
  $("errorReason").value = item.status === "error" ? (item.error_reason || "") : "";
  $("errorError").textContent = "";
  $("errorChips").replaceChildren(...ERROR_REASONS.map((reason) => h("button", {type: "button", class: "chip", onclick: (e) => {
    const box = $("errorReason");
    box.value = box.value.trim() ? box.value.trim() + "; " + reason : reason;
    e.currentTarget.classList.add("on");
    box.focus();
  }}, reason)));
  errorDialog.dataset.itemId = item.id;
  errorDialog.showModal();
  $("errorReason").focus();
  return new Promise((resolve) => { errorResolve = resolve; });
}

function finishError(saved) {
  if (errorDialog.open) errorDialog.close();
  if (errorResolve) { errorResolve(saved); errorResolve = null; }
}

$("errorForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const reason = $("errorReason").value.trim();
  if (!reason) { $("errorError").textContent = "Hãy nhập lý do video lỗi."; return; }
  const item = libItems.find((i) => i.id === errorDialog.dataset.itemId);
  $("errorSave").disabled = true;
  try {
    const updated = await api("/api/library/" + item.id, {
      method: "PATCH", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({status: "error", error_reason: reason}),
    });
    Object.assign(item, updated, {status_label: libStatuses[updated.status]});
    toast("Đã đánh dấu video lỗi và ghi vào log.");
    finishError(true);
    renderLibrary();
    fillLibFilters();
  } catch (error) {
    $("errorError").textContent = error.message;
  } finally {
    $("errorSave").disabled = false;
  }
});
$("errorCancel").addEventListener("click", () => finishError(false));
errorDialog.addEventListener("cancel", () => finishError(false)); // Esc key

// ------------------------------------------------------------ error log viewer
async function showErrorLog(day) {
  try {
    const data = await api("/api/library/errors" + (day ? "?date=" + encodeURIComponent(day) : ""));
    const select = $("errorLogDay");
    select.replaceChildren(...(data.days.length ? data.days : [""]).map((d) =>
      h("option", {value: d, selected: d === data.date}, d ? formatDay(d) : "Chưa có log lỗi")));
    $("errorLogText").textContent = data.text || "Chưa có video nào bị đánh dấu lỗi" + (data.date ? " trong ngày này." : ".");
    if (!$("errorLogDialog").open) $("errorLogDialog").showModal();
  } catch (error) {
    toast(error.message);
  }
}
$("btnErrorLog").addEventListener("click", () => showErrorLog());
$("errorLogDay").addEventListener("change", (e) => showErrorLog(e.target.value));
$("errorLogClose").addEventListener("click", () => $("errorLogDialog").close());
$("errorLogCopy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("errorLogText").textContent); toast("Đã copy log."); }
  catch { toast("Không copy được — hãy bôi đen và copy thủ công."); }
});

const refilter = () => { libPage = 1; renderLibrary(); };
["libDate", "libStatus", "libProduct"].forEach((id) => $(id).addEventListener("change", refilter));
$("libSearch").addEventListener("input", refilter);
$("libReload").addEventListener("click", loadLibrary);

// New videos land in the library while a run is going: refresh it in the background.
setInterval(() => { if (libView === "library" && !document.hidden) loadLibrary(); }, 15000);
loadLibrary();
if (localStorageGet("acv-view") === "library") showView("library");


// ------------------------------------------------------------ remake a video (Muse or Dola)
const regenDialog = $("regenDialog");
let regenItem = null;

function updateRegenHint() {
  const engine = document.querySelector('input[name="regenEngine"]:checked').value;
  const scenes = regenItem && regenItem.image_source !== "product";
  const redo = scenes && $("regenImages").checked;
  $("regenHint").textContent = !scenes
    ? "Video này tạo thẳng từ ảnh sản phẩm: " + (engine === "dola" ? "Dola" : "Muse") + " dựng lại video từ ảnh sản phẩm gốc."
    : redo ? "Muse tạo lại toàn bộ ảnh cảnh, sau đó " + (engine === "dola" ? "Dola" : "Muse") + " dựng video."
    : "Dùng lại các ảnh cảnh đã tạo, chỉ dựng lại video bằng " + (engine === "dola" ? "Dola" : "Muse") + ".";
}

function openRegenerate(item) {
  regenItem = item;
  $("regenVideoName").textContent = (item.product_name || item.product) + " · KB" + (item.variant_index || "?") + " — " + (item.title || "");
  const scenes = item.image_source !== "product";
  $("regenImagesRow").classList.toggle("hidden", !scenes);
  $("regenImages").checked = false;
  $("regenError").textContent = "";
  updateRegenHint();
  regenDialog.showModal();
}

document.querySelectorAll('input[name="regenEngine"]').forEach((el) => el.addEventListener("change", updateRegenHint));
$("regenImages").addEventListener("change", updateRegenHint);
$("regenCancel").addEventListener("click", () => regenDialog.close());
$("regenForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const engine = document.querySelector('input[name="regenEngine"]:checked').value;
  $("regenSave").disabled = true;
  try {
    const task = await api("/api/library/" + regenItem.id + "/regenerate", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({engine, redo_images: regenItem.image_source !== "product" && $("regenImages").checked}),
    });
    regenDialog.close();
    if (typeof setOpen === "function") setOpen(task.run.id, true);
    toast("Đã tạo task " + task.run.id + " để tạo lại video — theo dõi ở tab Sản xuất. Video mới sẽ vào thư viện khi xong.");
  } catch (error) {
    $("regenError").textContent = error.message;
  } finally {
    $("regenSave").disabled = false;
  }
});

