"use strict";
const $ = (id) => document.getElementById(id);
let settings = {};
let products = [];
let accounts = [];
const selected = new Set(JSON.parse(localStorageGet("acv-selected") || "[]"));

function localStorageGet(key) { try { return localStorage.getItem(key); } catch { return null; } }
function localStorageSet(key, value) { try { localStorage.setItem(key, value); } catch { /* ignore */ } }

async function api(url, options = {}) {
  const response = await fetch(url, options);
  if (response.status === 401) {
    // Session expired or logged out elsewhere: back to the login page.
    window.location.replace("/login");
    throw new Error("Chưa đăng nhập");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || ("HTTP " + response.status));
  return data;
}

function toast(text) {
  const el = $("toast");
  el.textContent = text;
  el.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.add("hidden"), 5000);
}

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

// ------------------------------------------------------------ video player
// Cards show a small poster image (first frame, made once by the server); the video
// itself is only loaded when ▶ is pressed, and only one plays at a time. Loading every
// video just for its first frame kept the browser's connections busy, so other
// requests (e.g. a status change) had to wait for them.
let activePlayer = null;

function stopPlayerIn(node) {
  if (node && activePlayer && node.contains(activePlayer.box)) activePlayer.stop();
}

function videoPlayer(url, {className = "player"} = {}) {
  const box = h("div", {class: className, role: "button", tabindex: "0", title: "Bấm để xem video"});
  const poster = h("img", {src: "/api/poster?file=" + encodeURIComponent(url), loading: "lazy", alt: ""});
  poster.addEventListener("error", () => poster.remove());
  box.append(poster, h("span", {class: "play-btn"}, "▶"));
  const start = () => {
    if (activePlayer && activePlayer.box !== box) activePlayer.stop();
    const video = h("video", {src: url, controls: true, autoplay: true, playsinline: true, preload: "auto"});
    box.replaceChildren(video);
    box.classList.add("playing");
    box.removeAttribute("role");
    activePlayer = {
      box,
      stop() {
        // Drop the source so the download stops and its connection is freed.
        video.pause();
        video.removeAttribute("src");
        video.load();
        box.classList.remove("playing");
        box.setAttribute("role", "button");
        box.replaceChildren(poster, h("span", {class: "play-btn"}, "▶"));
        box.addEventListener("click", start, {once: true});
        if (activePlayer && activePlayer.box === box) activePlayer = null;
      },
    };
  };
  box.addEventListener("click", start, {once: true});
  box.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && !box.classList.contains("playing")) { e.preventDefault(); box.click(); } });
  return box;
}

// ------------------------------------------------------------ settings
function fillSettings() {
  document.querySelectorAll("[data-key]").forEach((el) => {
    const key = el.dataset.key;
    if (el.type === "checkbox") el.checked = Boolean(settings[key]);
    else if (key === "vs_api_key" || key === "dola_api_key") {
      el.value = "";
      el.placeholder = settings[key + "_set"]
        ? "đã lưu " + (settings[key + "_hint"] || "") + " — để trống = giữ nguyên"
        : key === "vs_api_key" ? "chưa có key (VideoScript sẽ dùng OPENCODE_API_KEY trong .env nếu có)"
        : "chưa có key — tạo trong dashboard Dola → API Keys";
    } else el.value = settings[key] ?? "";
  });
  updateImageHint();
  updateEngineBox();
  renderAssign();
}

// ------------------------------------------------------------ settings panel (collapsible) + Dola
const fieldValue = (key) => {
  const el = document.querySelector('[data-key="' + key + '"]');
  return !el ? settings[key] : el.type === "checkbox" ? el.checked : el.value;
};
const DOLA_LENGTHS = [10, 15, 30];

function dolaSeconds() {
  const chosen = Number(fieldValue("dola_duration")) || 0;
  if (DOLA_LENGTHS.includes(chosen)) return chosen;
  const script = Number(fieldValue("vs_video_duration")) || 15;
  return DOLA_LENGTHS.find((d) => d >= script) || 30;
}

function updateEngineBox() {
  const dola = fieldValue("video_engine") === "dola";
  $("dolaBox").classList.toggle("hidden", !dola);
  const script = Number(fieldValue("vs_video_duration")) || 15;
  const seconds = dolaSeconds();
  $("dolaHint").textContent = "→ Kịch bản " + script + "s → video Dola " + seconds + "s" +
    (seconds !== script ? " (Dola chỉ làm 10/15/30s; nên đặt thời lượng kịch bản 15 hoặc 30s cho khớp)" : "") +
    ". Seedance 2.0 khung 9:16 dài 30s tốn 1 credit, các độ dài khác 2 credit.";
  const parts = [
    dola ? "Dola" : "Muse",
    script + "s",
    (fieldValue("vs_num_scenes") || "?") + " cảnh",
    (fieldValue("vs_num_videos") || "?") + " kịch bản/SP",
    fieldValue("skip_images") ? "không tạo ảnh" : "tạo ảnh trước (Muse)",
    (fieldValue("threads") || "?") + " video song song",
  ];
  $("settingsSummary").textContent = parts.join(" · ");
  if (dola) loadDolaStatus();
}

let dolaStatusAt = 0;
async function loadDolaStatus(force = false) {
  if (!force && Date.now() - dolaStatusAt < 15000) return;
  dolaStatusAt = Date.now();
  try {
    const s = await api("/api/dola/status");
    $("dolaStatus").replaceChildren(!s.online
      ? h("span", {class: "tag bad", title: s.error || ""}, "Không kết nối được Dola")
      : !s.key_set ? h("span", {class: "tag warn"}, "Thiếu API key")
      : h("span", {class: "tag ok"}, "Đang chạy · " + s.ready + "/" + s.accounts + " tài khoản sẵn sàng"));
  } catch (error) {
    $("dolaStatus").textContent = error.message;
  }
}

function setSettingsOpen(open) {
  $("settingsPanel").classList.toggle("hidden", !open);
  $("settingsToggle").setAttribute("aria-expanded", String(open));
  $("settingsCaret").textContent = open ? "▾" : "▸";
  localStorageSet("acv-settings-open", open ? "1" : "0");
}
$("settingsToggle").addEventListener("click", () => setSettingsOpen($("settingsPanel").classList.contains("hidden")));
setSettingsOpen(localStorageGet("acv-settings-open") === "1");

let saveTimer = null;
function scheduleSave() {
  $("saveState").textContent = "Đang lưu…";
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSettings, 500);
}

async function saveSettings() {
  const body = {};
  document.querySelectorAll("[data-key]").forEach((el) => {
    const key = el.dataset.key;
    body[key] = el.type === "checkbox" ? el.checked
      : el.type === "number" ? Number(el.value) : el.value;
  });
  try {
    const previousDirs = [settings.products_dir, settings.muse_accounts_dir, settings.videoscript_url, settings.dola_url];
    settings = await api("/api/settings", {
      method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    $("saveState").textContent = "Đã lưu cấu hình";
    if (body.vs_api_key || body.dola_api_key) fillSettings();
    if (previousDirs[0] !== settings.products_dir) loadProducts();
    if (previousDirs[1] !== settings.muse_accounts_dir) loadAccounts();
    if (previousDirs[2] !== settings.videoscript_url) loadVsOptions();
    if (previousDirs[3] !== settings.dola_url || body.dola_api_key) loadDolaStatus(true);
    renderAssign();
  } catch (error) {
    $("saveState").textContent = "Lỗi lưu: " + error.message;
  }
}

function updateImageHint() {
  const scenes = Number(document.querySelector('[data-key="vs_num_scenes"]').value) || 5;
  if (document.querySelector('[data-key="skip_images"]').checked) {
    $("imageHint").textContent = "→ Chế độ không tạo ảnh: bỏ qua bước ảnh, Muse dựng video thẳng từ ảnh sản phẩm gốc.";
  } else $("imageHint").textContent = "→ Mỗi kịch bản cần " + (scenes + 1) +
    " ảnh (" + scenes + " cảnh + ảnh mở thùng 1B). Muse làm tối đa 4 ảnh/lượt, tool sẽ tự gửi tiếp cho đủ.";
  const duration = Number(document.querySelector('[data-key="vs_video_duration"]').value) || 15;
  const clipSec = Number(document.querySelector('[data-key="vs_muse_clip_seconds"]').value) || 10;
  // Mirrors VideoScript: the video is cut into blocks of this length, each block is one
  // 10s Muse generation (used in full), the last shorter block keeps only its first seconds.
  const mode = document.querySelector('[data-key="vs_muse_mode"]').value;
  if (mode === "shot") {
    $("clipHint").textContent = "→ " + scenes + " lượt tạo video/kịch bản (mỗi cảnh 1 lượt, bắt đầu từ đúng ảnh của cảnh đó; " +
      "cảnh mở thùng neo cả ảnh 1A → 1B). Giữ sản phẩm sát ảnh nhất nhưng tốn lượt tạo hơn.";
    return;
  }
  const block = Math.min(10, Math.max(3, clipSec));
  const parts = [];
  for (let t = 0; t < duration - 1e-6; t += block) parts.push(Math.min(block, duration - t));
  $("clipHint").textContent = "→ " + parts.length + " lượt tạo video/kịch bản: " +
    parts.map((p, i) => "clip " + (i + 1) + (p >= 9.95 ? " trọn 10s" : " lấy " + p + "s đầu")).join(", ") +
    ". Không tăng tốc; các cảnh theo đúng mốc giây của prompt Grok, mở thùng 5–6s đầu video.";
}

document.querySelectorAll("[data-key]").forEach((el) => {
  el.addEventListener(el.tagName === "SELECT" || el.type === "checkbox" ? "change" : "input", () => {
    if (["vs_num_scenes", "vs_video_duration", "vs_muse_clip_seconds", "vs_muse_mode", "skip_images"].includes(el.dataset.key)) updateImageHint();
    if (["threads", "account_max_chats"].includes(el.dataset.key)) renderAssign();
    updateEngineBox();
    scheduleSave();
  });
});

async function loadVsOptions() {
  try {
    const data = await api("/api/videoscript/options");
    $("vsStatus").innerHTML = "";
    $("vsStatus").append(data.online
      ? h("span", {class: "tag ok"}, "VideoScript đang chạy")
      : h("span", {class: "tag bad"}, "Không kết nối được VideoScript — hãy chạy node server.js"));
    const bg = $("bgSelect");
    bg.replaceChildren(h("option", {value: "auto"}, "Tự động"));
    for (const item of data.backgrounds || []) {
      bg.append(h("option", {value: item.id}, (item.icon ? item.icon + " " : "") + (item.theme_name || item.id)));
    }
    const bag = $("bagSelect");
    bag.replaceChildren(h("option", {value: "random"}, "Ngẫu nhiên"));
    for (const item of data.bag_shapes || []) bag.append(h("option", {value: item.id}, item.name_vi || item.id));
    bg.value = settings.vs_background_option || "auto";
    bag.value = settings.vs_packaging_shape || "random";
  } catch (error) {
    $("vsStatus").textContent = error.message;
  }
}

// ------------------------------------------------------------ products
async function loadProducts() {
  const data = await api("/api/products");
  products = data.products;
  $("productsDir").textContent = data.exists
    ? "Thư mục: " + data.dir + " · " + products.length + " sản phẩm"
    : "Không tìm thấy thư mục: " + data.dir;
  for (const name of [...selected]) if (!products.some(p => p.name === name)) selected.delete(name);
  renderProducts();
}

function renderProducts() {
  const grid = $("productGrid");
  grid.replaceChildren();
  for (const product of products) {
    const isSel = selected.has(product.name);
    const card = h("div", {class: "product" + (isSel ? " selected" : ""), title: product.display_name ? product.name + " — " + product.display_name : product.name},
      h("input", {type: "checkbox", checked: isSel, disabled: !product.image_count}),
      product.thumb ? h("img", {src: product.thumb, loading: "lazy", alt: ""}) : h("div", {class: "pname"}, "(không có ảnh)"),
      h("div", {class: "pname", title: product.notes || product.name},
        (product.display_name || product.name) + " · " + product.image_count + " ảnh"),
      h("button", {type: "button", class: "product-edit", title: "Quản lý ảnh sản phẩm",
        onclick: (event) => { event.stopPropagation(); openProductDialog(product.name); }}, "✎"));
    card.addEventListener("click", () => {
      if (!product.image_count) return;
      if (selected.has(product.name)) selected.delete(product.name); else selected.add(product.name);
      localStorageSet("acv-selected", JSON.stringify([...selected]));
      renderProducts();
    });
    grid.append(card);
  }
  $("selCount").textContent = selected.size + "/" + products.length + " đã chọn";
}

$("selAll").addEventListener("click", () => {
  products.filter(p => p.image_count).forEach(p => selected.add(p.name));
  localStorageSet("acv-selected", JSON.stringify([...selected]));
  renderProducts();
});
$("selNone").addEventListener("click", () => {
  selected.clear();
  localStorageSet("acv-selected", "[]");
  renderProducts();
});
$("reloadProducts").addEventListener("click", loadProducts);
document.querySelectorAll('input[name="mode"]').forEach((el) => el.addEventListener("change", () => {
  const random = document.querySelector('input[name="mode"]:checked').value === "random";
  $("randomBox").classList.toggle("hidden", !random);
  $("manualBox").classList.toggle("hidden", random);
}));

// ------------------------------------------------------------ accounts
async function loadAccounts() {
  const data = await api("/api/accounts");
  accounts = data.accounts;
  const list = $("accountList");
  list.replaceChildren();
  if (!accounts.length) {
    list.append(h("p", {class: "small muted"}, "Chưa có tài khoản. Đăng nhập Muse trong MuseAI-API trước."));
  }
  for (const account of accounts) {
    const tag = account.usable ? h("span", {class: "tag ok"}, "Dùng được")
      : !account.enabled ? h("span", {class: "tag idle"}, "Đang tắt")
      : h("span", {class: "tag bad"}, "Chưa đăng nhập");
    list.append(h("div", {class: "account"}, h("span", {}, account.label),
      h("span", {}, h("span", {class: "small muted", "data-busy": account.id}), " ", tag)));
  }
  renderAccountUsage(Object.fromEntries(accounts.map(a => [a.id, a.busy || 0])));
  renderAssign();
}

function renderAccountUsage(usage) {
  const max = Number(document.querySelector('[data-key="account_max_chats"]').value) || 1;
  document.querySelectorAll("[data-busy]").forEach((el) => {
    const busy = usage[el.dataset.busy] || 0;
    el.textContent = busy ? "đang dùng " + busy + "/" + max + " chat" : "";
  });
}

function renderAssign() {
  const box = $("assignPreview");
  box.replaceChildren();
  const usable = accounts.filter(a => a.usable).length;
  const threads = Number(document.querySelector('[data-key="threads"]').value) || 1;
  const perAccount = Number(document.querySelector('[data-key="account_max_chats"]').value) || 1;
  if (!usable) return;
  box.append(
    h("span", {}, "• Mỗi task chạy tối đa " + threads + " video cùng lúc."),
    h("span", {}, "• Mọi task (của mọi người) dùng chung " + usable + " tài khoản, mỗi tài khoản tối đa " +
      perAccount + " chat → tối đa " + usable * perAccount + " video song song trên toàn hệ thống."),
    h("span", {}, "• Hết chỗ thì video xếp hàng \"Chờ tài khoản\", tài khoản nào rảnh sẽ nhận trước."));
}
$("reloadAccounts").addEventListener("click", loadAccounts);

document.querySelectorAll("[data-template]").forEach((button) => button.addEventListener("click", async () => {
  const key = button.dataset.template;
  let templates;
  try {
    templates = await api("/api/settings/templates");
  } catch (error) {
    return toast("Không lấy được mẫu (" + error.message + "). Hãy khởi động lại server AutoCreateVideo rồi F5.");
  }
  const field = document.querySelector('[data-key="' + key + '"]');
  if (field.value.trim() && !confirm("Thay nội dung hiện tại bằng mẫu khuyến nghị?")) return;
  field.value = templates[key];
  scheduleSave();
}));

// ------------------------------------------------------------ tasks: create
$("btnStart").addEventListener("click", async () => {
  const mode = document.querySelector('input[name="mode"]:checked').value;
  const body = mode === "random"
    ? {mode, count: Number($("randomCount").value) || 1}
    : {mode, products: [...selected]};
  if (mode === "manual" && !body.products.length) return toast("Hãy chọn ít nhất 1 sản phẩm.");
  clearTimeout(saveTimer);
  await saveSettings();
  $("btnStart").disabled = true;
  try {
    const task = await api("/api/tasks", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    setOpen(task.run.id, true);
    toast("Đã tạo task " + task.run.id + " (" + task.run.products.length + " sản phẩm).");
    await refreshTasks();
    const node = taskCache.get(task.run.id);
    if (node) node.node.scrollIntoView({behavior: "smooth", block: "start"});
  } catch (error) { toast(error.message); }
  finally { $("btnStart").disabled = false; }
});

// ------------------------------------------------------------ tasks: one product / video
const STAGE_TAG = {
  script_queued: ["Chờ kịch bản", "idle"], script: ["Đang viết kịch bản", "run"],
  scripted: ["Đã có kịch bản", "run"], producing: ["Đang sản xuất", "run"],
  done: ["Hoàn tất", "ok"], partial: ["Xong một phần", "warn"], failed: ["Lỗi", "bad"],
  queued: ["Chờ luồng", "idle"], images: ["Đang tạo ảnh", "run"], video: ["Đang tạo video", "run"],
  stopped: ["Đã dừng", "warn"],
};
const tag = (stage) => {
  const [label, cls] = STAGE_TAG[stage] || [stage, "idle"];
  return h("span", {class: "tag " + cls}, label);
};

function variantSteps(variant) {
  const noImages = Boolean(variant.skip_images);
  const order = noImages ? ["script", "video", "done"] : ["script", "images1", "images2", "video", "done"];
  let current;
  if (variant.stage === "queued") current = noImages ? "video" : "images1";
  else if (variant.stage === "images") current = variant.image_rounds > 1 ? "images2" : "images1";
  else if (variant.stage === "video") current = "video";
  else if (variant.stage === "done") current = "end";
  else current = noImages || variant.video ? "video" : variant.images.length >= variant.image_target ? "video"
    : variant.image_rounds > 1 ? "images2" : "images1";
  const failed = ["failed", "stopped"].includes(variant.stage);
  const idx = current === "end" ? order.length : order.indexOf(current);
  const labels = {
    script: "Kịch bản", images1: "Ảnh lượt 1",
    images2: "Ảnh lượt tiếp" + (variant.image_rounds > 1 ? " (" + (variant.image_rounds - 1) + ")" : ""),
    video: "Video", done: "Xong",
  };
  return h("div", {class: "steps"}, order.map((step, i) => {
    let cls = "stp";
    if (i < idx) cls += " done";
    else if (i === idx) cls += failed ? " fail" : (variant.stage === "queued" ? "" : " active");
    return h("span", {class: cls}, labels[step]);
  }));
}

const variantCache = new Map();
function variantNode(run, product, variant) {
  const sig = JSON.stringify([variant.stage, variant.message, variant.images.length, variant.video,
    variant.error, variant.logs_count, variant.worker, variant.account_label, variant.engine,
    (variant.clips || []).length, Boolean(variant.skip_images)]);
  const cached = variantCache.get(variant.id);
  if (cached && cached.sig === sig) return cached.node;
  stopPlayerIn(cached && cached.node);
  const count = variant.images.length;
  const thumbs = h("div", {class: "thumbs"});
  const slotKeys = ["1A", "1B"];
  for (let i = 2; i < variant.image_target; i++) slotKeys.push(String(i));
  const byKey = new Map(variant.images.filter(img => img.key).map(img => [img.key, img]));
  const loose = variant.images.filter(img => !img.key);
  for (const key of slotKeys) {
    const img = byKey.get(key) || loose.shift();
    thumbs.append(img
      ? h("a", {href: img.url, target: "_blank", title: img.label || ("Ảnh " + key)},
          h("img", {src: img.url, loading: "lazy", alt: img.label || ("Ảnh " + key)}))
      : h("div", {class: "ph"}, "Ảnh " + key));
  }
  const node = h("div", {class: "variant"},
    h("div", {class: "vhead"},
      h("span", {class: "vtitle"}, variant.title),
      h("span", {},
        variant.engine ? h("span", {class: "tag engine-" + variant.engine}, variant.engine === "dola" ? "Dola" : "Muse") : null, " ",
        variant.worker ? h("span", {class: "tag idle"}, "Luồng " + variant.worker + (variant.account_label ? " · " + variant.account_label : "")) : null,
        " ", tag(variant.stage))),
    variant.concept ? h("div", {class: "small muted"}, variant.concept) : null,
    variantSteps(variant),
    h("div", {class: "vmsg"}, variant.message || ""),
    variant.skip_images ? h("div", {class: "small muted"}, "Không tạo ảnh — video tạo thẳng từ ảnh sản phẩm gốc") : null,
    variant.skip_images ? null : h("div", {class: "bar"}, h("i", {style: "width:" + Math.round(100 * Math.min(count, variant.image_target) / variant.image_target) + "%"})),
    variant.skip_images ? null : h("div", {class: "small muted"}, "Ảnh: " + count + "/" + variant.image_target),
    variant.skip_images ? null : thumbs,
    variant.video ? videoPlayer(variant.video, {className: "player task-player"}) : null,
    variant.video ? h("a", {href: variant.video, download: ""}, "Tải video ↓") : null,
    (variant.clips || []).length ? h("div", {class: "small muted"}, "Clip cảnh Muse đã trả: ",
      variant.clips.map((clip, i) => [i ? " · " : "", h("a", {href: clip.url, target: "_blank"},
        "clip " + (i + 1) + (clip.seconds ? " (" + Math.round(clip.seconds) + "s)" : ""))])) : null,
    variant.error ? h("div", {class: "verror"}, variant.error) : null,
    logDetails(run, variant));
  variantCache.set(variant.id, {sig, node});
  return node;
}

// Prompts, Muse reply and log are not part of the task refresh (they are most of its size):
// fetched when the user opens them.
function logDetails(run, variant) {
  const body = h("div", {}, h("pre", {}, "Đang tải…"));
  const box = h("details", {class: "log"}, h("summary", {}, "Prompt & nhật ký"), body);
  box.addEventListener("toggle", async () => {
    if (!box.open) return;
    try {
      const data = await api("/api/tasks/" + encodeURIComponent(run.id) + "/variants/" + encodeURIComponent(variant.id));
      body.replaceChildren(
        h("pre", {}, "PROMPT ẢNH:\n" + (data.image_prompt || "") + "\n\nPROMPT VIDEO:\n" + (data.video_prompt || "")),
        data.muse_reply ? h("pre", {}, "PHẢN HỒI MUSE GẦN NHẤT:\n" + data.muse_reply) : null,
        h("pre", {}, (data.logs || []).join("\n")));
    } catch (error) {
      body.replaceChildren(h("pre", {}, "Không tải được: " + error.message));
    }
  });
  return box;
}

const productCache = new Map();
function productNode(run, product) {
  let entry = productCache.get(product.id);
  if (!entry) {
    entry = {head: h("div"), list: h("div")};
    entry.node = h("article", {class: "pcard"}, entry.head, entry.list);
    productCache.set(product.id, entry);
  }
  const display = productLabel(product.name, product.product_name);
  // replaceChildren() would render null as the text "null", so build via h().
  entry.head.replaceChildren(...h("div", {},
    h("div", {class: "phead"},
      h("h3", {}, display),
      h("span", {}, product.scripts_url ? h("a", {href: product.scripts_url, target: "_blank", class: "small"}, "scripts.json") : null,
        product.variants.some(v => v.video) ? [" · ", h("a", {href: "/api/tasks/" + encodeURIComponent(run.id) + "/download?product=" + encodeURIComponent(product.name), class: "small"}, "Tải video sản phẩm ⬇")] : null,
        " ", tag(product.stage))),
    h("div", {class: "pmsg"}, product.message || ""),
    product.error ? h("div", {class: "verror"}, product.error) : null).childNodes);
  syncChildren(entry.list, product.variants.map((variant) => variantNode(run, product, variant)));
  return entry.node;
}

function productLabel(slug, analysedName) {
  const known = products.find(p => p.name === slug);
  const name = (known && known.display_name) || analysedName;
  return name && name !== slug ? slug + " — " + name : slug;
}

// ------------------------------------------------------------ tasks: list + history
let taskState = null;
let taskLimit = 20;
const taskCache = new Map();
const taskOpen = JSON.parse(localStorageGet("acv-task-open") || "{}");

function isOpen(task, index) {
  if (task.id in taskOpen) return taskOpen[task.id];
  return task.running || index === 0; // default: running tasks and the newest one
}
function setOpen(id, open) {
  taskOpen[id] = open;
  // Keep the remembered choices small.
  const keys = Object.keys(taskOpen);
  if (keys.length > 100) keys.slice(0, keys.length - 100).forEach(k => delete taskOpen[k]);
  localStorageSet("acv-task-open", JSON.stringify(taskOpen));
}

const TASK_STATUS = {running: ["Đang chạy", "run"], finished: ["Hoàn tất", "ok"], stopped: ["Đã dừng", "warn"]};
const fmtTime = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString("vi-VN", {hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit"});
};

function taskStatusTag(task) {
  const s = task.summary || {};
  let [label, cls] = TASK_STATUS[task.running ? "running" : task.status] || [task.status, "idle"];
  if (!task.running && task.status === "finished" && s.failed) [label, cls] = [s.done ? "Xong, có lỗi" : "Lỗi", s.done ? "warn" : "bad"];
  return h("span", {class: "tag " + cls}, label);
}

async function taskAction(event, fn) {
  event.stopPropagation();
  const button = event.currentTarget;
  button.disabled = true;
  try { await fn(); await refreshTasks(); }
  catch (error) { if (error.message !== "Đã huỷ") toast(error.message); }
  finally { button.disabled = false; }
}

function taskHead(task, open) {
  const s = task.summary || {};
  const pct = s.variants ? Math.round(100 * s.done / s.variants) : 0;
  const id = encodeURIComponent(task.id);
  const names = (s.product_names || task.products || []);
  const actions = h("span", {class: "task-actions"},
    task.running ? h("button", {type: "button", class: "danger small-btn", onclick: (e) => taskAction(e, async () => {
      if (!confirm("Dừng task " + task.id + "?")) throw new Error("Đã huỷ");
      await api("/api/tasks/" + id + "/stop", {method: "POST"});
    })}, "■ Dừng") : null,
    !task.running && s.failed ? h("button", {type: "button", class: "ghost small-btn", onclick: (e) => taskAction(e, async () => {
      clearTimeout(saveTimer);
      await saveSettings();
      await api("/api/tasks/" + id + "/retry", {method: "POST"});
      setOpen(task.id, true);
    })}, "↻ Chạy lại mục lỗi") : null,
    s.done ? h("a", {class: "ghost small-btn button-like", href: "/api/tasks/" + id + "/download",
      title: "Tải mọi video đã xong của task (file .zip)", onclick: (e) => e.stopPropagation()}, "⬇ Tải " + s.done + " video") : null,
    !task.running ? h("button", {type: "button", class: "ghost small-btn", title: "Xoá khỏi lịch sử (video và file vẫn giữ)",
      onclick: (e) => taskAction(e, async () => {
        if (!confirm("Xoá task " + task.id + " khỏi lịch sử?\nVideo trong thư viện và file trên ổ đĩa vẫn được giữ.")) throw new Error("Đã huỷ");
        await api("/api/tasks/" + id, {method: "DELETE"});
        delete taskOpen[task.id];
      })}, "🗑") : null);
  return h("div", {class: "task-head", role: "button", tabindex: "0", "aria-expanded": String(open)},
    h("span", {class: "caret"}, open ? "▾" : "▸"),
    h("div", {class: "task-main"},
      h("div", {class: "task-title"},
        h("b", {}, "Task " + task.id), " ", taskStatusTag(task),
        h("span", {class: "muted small"}, " 👤 " + (task.created_by || "—") + " · " + fmtTime(task.created_at) +
          (task.finished_at && !task.running ? " → " + fmtTime(task.finished_at) : ""))),
      h("div", {class: "task-meta small muted"},
        (s.products || 0) + " sản phẩm: " + names.slice(0, 4).join(", ") + (names.length > 4 ? " …" : "") +
        " · " + (s.done || 0) + "/" + (s.variants || 0) + " video" +
        (s.running ? " · " + s.running + " đang chạy" : "") + (s.queued ? " · " + s.queued + " chờ" : "") +
        (s.scripting ? " · " + s.scripting + " đang viết kịch bản" : "") + (s.failed ? " · " + s.failed + " lỗi/dừng" : "")),
      h("div", {class: "bar thin"}, h("i", {style: "width:" + pct + "%"}))),
    actions);
}

function workerRow(workers) {
  if (!workers || !workers.length) return null;
  const label = {busy: "Đang chạy", idle: "Rảnh", waiting: "Chờ tài khoản", stopped: "Đã dừng"};
  return h("div", {class: "workers"}, workers.map((worker) => h("div", {class: "worker"},
    h("div", {class: "row-between"}, h("strong", {}, "Luồng " + worker.id),
      h("span", {class: "tag " + (worker.status === "busy" ? "run" : worker.status === "waiting" ? "warn" : "idle")},
        label[worker.status] || worker.status)),
    h("div", {class: "muted"}, worker.account_label || "—"),
    h("div", {}, worker.current || "—"),
    h("div", {class: "muted"}, "Xong " + worker.done + " · Lỗi " + worker.failed))));
}

function taskBody(entry, detail) {
  const run = detail.run;
  const variants = run.products.flatMap(p => p.variants);
  const count = (fn) => variants.filter(fn).length;
  const stats = h("div", {class: "summary"},
    h("div", {class: "stat"}, h("b", {}, run.products.length), "Sản phẩm"),
    h("div", {class: "stat"}, h("b", {}, variants.length), "Kịch bản / video"),
    h("div", {class: "stat"}, h("b", {}, count(v => ["images", "video"].includes(v.stage))), "Đang chạy"),
    h("div", {class: "stat"}, h("b", {}, count(v => v.stage === "done")), "Video xong"),
    h("div", {class: "stat"}, h("b", {}, count(v => ["failed", "stopped"].includes(v.stage)) +
      run.products.filter(p => p.stage === "failed" && !p.variants.length).length), "Lỗi / dừng"));
  const workers = workerRow(detail.workers);
  entry.top.replaceChildren(...[workers, stats].filter(Boolean));
  syncChildren(entry.products, run.products.map((product) => productNode(run, product)));
}

function taskNode(task, index) {
  let entry = taskCache.get(task.id);
  if (!entry) {
    entry = {top: h("div", {class: "task-top"}), products: h("div", {class: "products"}), headBox: h("div")};
    entry.body = h("div", {class: "task-body"}, entry.top, entry.products);
    entry.node = h("section", {class: "task"}, entry.headBox, entry.body);
    entry.headBox.addEventListener("click", (event) => {
      if (event.target.closest(".task-actions")) return;
      setOpen(entry.task.id, !isOpen(entry.task, entry.index));
      renderTasks(taskState);
      if (isOpen(entry.task, entry.index)) refreshTasks().catch((error) => toast(error.message));
    });
    entry.headBox.addEventListener("keydown", (event) => {
      if ((event.key === "Enter" || event.key === " ") && !event.target.closest(".task-actions")) {
        event.preventDefault();
        entry.headBox.click();
      }
    });
    taskCache.set(task.id, entry);
  }
  entry.task = task;
  entry.index = index;
  const open = isOpen(task, index);
  const headSig = JSON.stringify([task, open]);
  if (entry.headSig !== headSig) {
    entry.headBox.replaceChildren(taskHead(task, open));
    entry.headSig = headSig;
  }
  entry.node.className = "task" + (open ? " open" : "") + (task.running ? " running" : "");
  entry.body.classList.toggle("hidden", !open);
  const detail = detailCache.get(task.id);
  if (open && detail) taskBody(entry, detail);
  else if (open && !entry.products.children.length) entry.top.replaceChildren(h("p", {class: "small muted"}, "Đang tải…"));
  return entry.node;
}

function renderTasks(state) {
  taskState = state;
  const pill = $("runPill");
  pill.textContent = state.running ? state.running + " task đang chạy" : "Không có task đang chạy";
  pill.className = "pill" + (state.running ? " running" : "");
  $("emptyBoard").classList.toggle("hidden", state.tasks.length > 0);
  $("taskMore").classList.toggle("hidden", state.tasks.length >= state.total);
  $("taskCount").textContent = state.total ? "Lịch sử: " + state.total + " task" : "";
  syncChildren($("taskList"), state.tasks.map((task, index) => taskNode(task, index)));
  renderAccountUsage(state.account_usage || {});
}

$("taskMore").addEventListener("click", () => { taskLimit += 20; refreshTasks(); });
$("taskCollapseAll").addEventListener("click", () => {
  (taskState ? taskState.tasks : []).forEach(t => setOpen(t.id, false));
  if (taskState) renderTasks(taskState);
});

// Only move/insert nodes that changed so playing <video> elements are not detached.
function syncChildren(parent, nodes) {
  nodes.forEach((node, i) => {
    if (parent.children[i] !== node) parent.insertBefore(node, parent.children[i] || null);
  });
  while (parent.children.length > nodes.length) parent.lastElementChild.remove();
}

// Task details shown in the dashboard. A finished task does not change, so its detail is
// fetched once and reused until its summary changes (e.g. after "Chạy lại mục lỗi").
const detailCache = new Map();
const detailSig = (task) => JSON.stringify([task.status, task.running, task.finished_at, task.summary]);

function detailsNeeded(tasks) {
  return tasks.filter((t, i) => isOpen(t, i))
    .filter((t) => t.running || !detailCache.has(t.id) || detailCache.get(t.id).sig !== detailSig(t))
    .map((t) => t.id);
}

function storeDetails(state) {
  for (const task of state.tasks) {
    const detail = state.details[task.id];
    if (detail) { detail.sig = detailSig(task); detailCache.set(task.id, detail); }
  }
}

async function refreshTasks() {
  const want = taskState ? detailsNeeded(taskState.tasks) : [];
  const state = await api("/api/tasks?limit=" + taskLimit + "&detail=" + encodeURIComponent(want.join(",")));
  storeDetails(state);
  // Tasks that just became open / changed since: fetch their details as well.
  const missing = detailsNeeded(state.tasks).filter((id) => !state.details[id]);
  if (missing.length) {
    const extra = await api("/api/tasks?limit=" + taskLimit + "&detail=" + encodeURIComponent(missing.join(",")));
    storeDetails(extra);
    renderTasks(extra);
  } else renderTasks(state);
}

// Refresh only while the production view is on screen: in the library or a background
// tab it would just eat bandwidth (and slow other requests through the tunnel).
const productionVisible = () => !document.hidden && (typeof libView === "undefined" || libView === "production");
let pollTimer = null;
let pollGen = 0;
async function poll() {
  const gen = ++pollGen; // a newer poll() call takes over: only one refresh loop
  clearTimeout(pollTimer);
  if (productionVisible()) {
    try { await refreshTasks(); } catch { /* server restarting */ }
  }
  if (gen !== pollGen) return;
  pollTimer = setTimeout(poll, taskState && taskState.running ? 3000 : 8000);
}
document.addEventListener("visibilitychange", () => { if (productionVisible()) poll(); });

(async function init() {
  settings = await api("/api/settings");
  fillSettings();
  await Promise.all([loadProducts(), loadAccounts(), loadVsOptions()]);
  poll();
})();
