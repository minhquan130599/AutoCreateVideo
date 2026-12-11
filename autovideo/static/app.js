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
    // Light 480p copy for watching (the original 720p file is only for downloading).
    const light = /^\/files\/.+\.mp4$/i.test(url) ? "/api/preview?file=" + encodeURIComponent(url) : url;
    const video = h("video", {src: light, controls: true, autoplay: true, playsinline: true, preload: "auto"});
    if (light !== url) video.addEventListener("error", () => { video.src = url; }, {once: true});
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
  updateVoiceBox();
  renderAssign();
}

// ------------------------------------------------------------ voice-over (TTS)
let voicesLoaded = false;
function keepOption(select, value, label) {
  // A saved value stays selectable even before (or without) the server's list.
  if (value && ![...select.options].some((o) => o.value === value)) select.append(h("option", {value}, label || value));
  select.value = value || "";
}

function updateVoiceBox() {
  if (!voicesLoaded) {
    // Until the server's list arrives, the saved choices must stay selected (or a save would clear them).
    keepOption($("voiceStyle"), $("voiceStyle").value || settings.voice_style || "review");
    keepOption($("voiceId"), $("voiceId").value || settings.voice_id);
  }
  const on = Boolean(fieldValue("voice_enabled"));
  $("voiceFields").classList.toggle("hidden", !on);
  $("voiceCustomRow").classList.toggle("hidden", fieldValue("voice_style") !== "custom");
  if (on && !voicesLoaded) loadVoices();
}

async function loadVoices(force = false) {
  if (voicesLoaded && !force) return;
  voicesLoaded = true;
  $("voiceStatus").replaceChildren(h("span", {class: "tag idle"}, "Đang kết nối…"));
  try {
    const data = await api("/api/voice/voices");
    const styleSel = $("voiceStyle");
    styleSel.replaceChildren(...data.styles.map((s) => h("option", {value: s.id}, s.label)),
      h("option", {value: "custom"}, "Tự mô tả…"));
    keepOption(styleSel, settings.voice_style || "review");
    const voiceSel = $("voiceId");
    voiceSel.replaceChildren(h("option", {value: ""}, "Giọng mặc định của server"),
      ...data.voices.map((v) => h("option", {value: v.id}, v.label || v.id)));
    keepOption(voiceSel, settings.voice_id, settings.voice_id + " (không thấy trên server)");
    $("voiceCustomRow").classList.toggle("hidden", styleSel.value !== "custom");
    $("voiceStatus").replaceChildren(data.online
      ? h("span", {class: "tag ok"}, data.voices.length + " giọng")
      : h("span", {class: "tag bad", title: data.error || ""}, "Không kết nối được server TTS"));
    if (!data.online) voicesLoaded = false;
  } catch (error) {
    voicesLoaded = false;
    $("voiceStatus").textContent = error.message;
  }
}

$("voicePlay").addEventListener("click", async () => {
  const button = $("voicePlay");
  const text = $("voiceSample").value.trim();
  if (!text) return toast("Nhập câu nghe thử.");
  button.disabled = true;
  button.textContent = "Đang tạo giọng…";
  try {
    const response = await fetch("/api/voice/preview", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, voice: fieldValue("voice_id"), temperature: Number(fieldValue("voice_temperature")),
                            speed: Number(fieldValue("voice_speed"))}),
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || "HTTP " + response.status);
    const audio = $("voiceAudio");
    if (audio.src) URL.revokeObjectURL(audio.src);
    audio.src = URL.createObjectURL(await response.blob());
    audio.volume = Math.min(1, (Number(fieldValue("voice_volume")) || 100) / 100);
    audio.classList.remove("hidden");
    audio.play().catch(() => {});
  } catch (error) {
    toast("Không nghe thử được: " + error.message);
  } finally {
    button.disabled = false;
    button.textContent = "▶ Nghe thử";
  }
});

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
    ({product: "không tạo ảnh", scenes: "ảnh từng cảnh (Muse)", storyboard: "storyboard (Muse)",
      storyboard_manual: "storyboard tự làm (ChatGPT)"})[fieldValue("image_mode")] || "",
    (fieldValue("threads") || "?") + " video song song",
    fieldValue("voice_enabled") ? "lồng tiếng " + (fieldValue("voice_id") || "giọng mặc định") : "",
  ].filter(Boolean);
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
    const previousDirs = [settings.products_dir, settings.muse_accounts_dir, settings.videoscript_url, settings.dola_url,
                          settings.voice_url];
    settings = await api("/api/settings", {
      method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    $("saveState").textContent = "Đã lưu cấu hình";
    if (body.vs_api_key || body.dola_api_key) fillSettings();
    if (previousDirs[0] !== settings.products_dir) loadProducts();
    if (previousDirs[1] !== settings.muse_accounts_dir) loadAccounts();
    if (previousDirs[2] !== settings.videoscript_url) loadVsOptions();
    if (previousDirs[3] !== settings.dola_url || body.dola_api_key) loadDolaStatus(true);
    if (previousDirs[4] !== settings.voice_url) { voicesLoaded = false; updateVoiceBox(); }
    renderAssign();
  } catch (error) {
    $("saveState").textContent = "Lỗi lưu: " + error.message;
  }
}

function updateImageHint() {
  const scenes = Number(document.querySelector('[data-key="vs_num_scenes"]').value) || 5;
  const imageMode = document.querySelector('[data-key="image_mode"]').value;
  $("imageHint").textContent = {
    product: "→ Không tạo ảnh: video dựng thẳng từ ảnh sản phẩm gốc (nhanh nhưng bao bì dễ bị vẽ lại).",
    scenes: "→ Muse vẽ " + (scenes + 1) + " ảnh cảnh (" + scenes + " cảnh + ảnh mở thùng 1B), tối đa 4 ảnh/lượt.",
    storyboard: "→ Muse vẽ 1 ảnh storyboard gồm " + (scenes + 1) + " ô (mọi cảnh trong cùng 1 ảnh → bao bì giống nhau), tool tự cắt từng ô; chế độ theo khối gửi cả storyboard cho Muse.",
    storyboard_manual: "→ Sau khi có kịch bản, mỗi video hiện nút Copy prompt storyboard: dán vào ChatGPT kèm ảnh sản phẩm (ảnh ★ đầu tiên), tải ảnh storyboard về rồi bấm Tải storyboard lên — tool làm tiếp video.",
  }[imageMode] || "";
  const duration = Number(document.querySelector('[data-key="vs_video_duration"]').value) || 15;
  const clipSec = Number(document.querySelector('[data-key="vs_muse_clip_seconds"]').value) || 10;
  // Mirrors VideoScript: the video is cut into blocks of this length, each block is one
  // 10s Muse generation (used in full), the last shorter block keeps only its first seconds.
  const mode = document.querySelector('[data-key="vs_muse_mode"]').value;
  if (mode === "shot") {
    // Mirrors VideoScript: scenes shorter than 5s are joined to their neighbour (a 2-3s
    // generation only showed the start of its action and the next one repeated it).
    const n = Math.max(1, Math.min(scenes, Math.round(duration / 7)));
    $("clipHint").textContent = "→ khoảng " + n + " lượt tạo video/kịch bản, mỗi lượt 5–10s bắt đầu từ đúng ảnh cảnh của nó " +
      "(cảnh ngắn hơn 5s được gộp với cảnh kế bên). Lượt sau không lặp lại hành động của lượt trước.";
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
    if (["vs_num_scenes", "vs_video_duration", "vs_muse_clip_seconds", "vs_muse_mode", "image_mode"].includes(el.dataset.key)) updateImageHint();
    if (["threads", "account_max_chats"].includes(el.dataset.key)) renderAssign();
    if (["voice_enabled", "voice_style"].includes(el.dataset.key)) updateVoiceBox();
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
      product.image_count && !product.has_main
        ? h("span", {class: "pwarn", title: "Chưa chọn ảnh bao bì ★: Muse sẽ tự vẽ bao bì, dễ sai mẫu mã và bị TikTok báo sản phẩm không đồng nhất. Bấm ✎ để chọn ảnh mặt trước bao bì làm ảnh chính."}, "⚠ thiếu ★ bao bì")
        : null,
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
/** MuseAI-API account statuses that keep an account out of the pool. */
const ACCOUNT_STATUS = {
  needs_login: "Cần đăng nhập lại",
  pending_otp: "Đang chờ OTP",
  logging_in: "Đang đăng nhập",
  stored: "Chưa xác minh",
};

async function loadAccounts() {
  const data = await api("/api/accounts");
  accounts = data.accounts;
  const list = $("accountList");
  list.replaceChildren();
  if (!accounts.length) {
    list.append(h("p", {class: "small muted"}, "Chưa có tài khoản. Đăng nhập Muse trong MuseAI-API trước."));
  }
  for (const account of accounts) {
    // Why an account gets no tasks, in MuseAI-API's own terms (its status), with its last error on hover.
    const tag = account.usable ? h("span", {class: "tag ok"}, "Dùng được")
      : !account.enabled ? h("span", {class: "tag idle"}, "Đang tắt")
      : !account.has_session ? h("span", {class: "tag bad"}, "Chưa đăng nhập")
      : h("span", {class: "tag bad", title: account.last_error || ""},
        ACCOUNT_STATUS[account.status] || ("Chưa sẵn sàng (" + account.status + ")"));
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
  const noPack = (mode === "manual" ? body.products : [])
    .map(name => products.find(p => p.name === name)).filter(p => p && p.image_count && !p.has_main);
  if (noPack.length && !confirm("Các sản phẩm sau chưa có ảnh bao bì ★ (ảnh mặt trước bao bì rõ nét):\n• " +
      noPack.map(p => p.display_name || p.name).join("\n• ") +
      "\n\nThiếu ảnh này, Muse/Dola sẽ tự vẽ bao bì → dễ sai mẫu mã, TikTok báo \"sản phẩm không đồng nhất\".\nVẫn tạo task?")) return;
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
  queued: ["Chờ luồng", "idle"], images: ["Đang tạo ảnh", "run"], video: ["Đang tạo video", "run"], voice: ["Đang lồng tiếng", "run"],
  stopped: ["Đã dừng", "warn"],
  need_storyboard: ["Chờ storyboard", "warn"], waiting: ["Chờ storyboard", "warn"],
};
const tag = (stage) => {
  const [label, cls] = STAGE_TAG[stage] || [stage, "idle"];
  return h("span", {class: "tag " + cls}, label);
};

function variantSteps(variant, product) {
  const source = (product && product.image_source) || (variant.skip_images ? "product" : "scenes");
  const noImages = source === "product";
  const board = source === "storyboard" || source === "storyboard_manual";
  const order = noImages ? ["script", "video", "done"] : board ? ["script", "images1", "video", "done"]
    : ["script", "images1", "images2", "video", "done"];
  let current;
  if (variant.stage === "need_storyboard") current = "images1";
  else if (variant.stage === "queued") current = noImages || (board && variant.images.length) ? "video" : "images1";
  else if (variant.stage === "images") current = variant.image_rounds > 1 ? "images2" : "images1";
  else if (variant.stage === "video") current = "video";
  else if (variant.stage === "done") current = "end";
  else current = noImages || variant.video ? "video" : variant.images.length >= variant.image_target ? "video"
    : board ? "images1" : variant.image_rounds > 1 ? "images2" : "images1";
  const failed = ["failed", "stopped"].includes(variant.stage);
  const idx = current === "end" ? order.length : order.indexOf(current);
  const labels = {
    script: "Kịch bản", images1: board ? "Storyboard" : "Ảnh lượt 1",
    images2: "Ảnh lượt tiếp" + (variant.image_rounds > 1 ? " (" + (variant.image_rounds - 1) + ")" : ""),
    video: "Video", done: "Xong",
  };
  return h("div", {class: "steps"}, order.map((step, i) => {
    let cls = "stp";
    if (i < idx) cls += " done";
    else if (i === idx) cls += failed ? " fail" : variant.stage === "need_storyboard" ? " wait"
      : (variant.stage === "queued" ? "" : " active");
    return h("span", {class: cls}, labels[step]);
  }));
}

const variantCache = new Map();
function variantNode(run, product, variant) {
  const sig = JSON.stringify([variant.stage, variant.message, variant.images.length, variant.video,
    variant.error, variant.logs_count, variant.worker, variant.account_label, variant.engine,
    (variant.clips || []).length, Boolean(variant.skip_images), variant.storyboard, product.image_source]);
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
  const node = h("div", {class: "variant" + (isFail(variant) ? " fail" : "")},
    h("div", {class: "vhead"},
      h("span", {class: "vtitle"}, variant.title),
      h("span", {},
        variant.engine ? h("span", {class: "tag engine-" + variant.engine}, variant.engine === "dola" ? "Dola" : "Muse") : null, " ",
        variant.worker ? h("span", {class: "tag idle"}, "Luồng " + variant.worker + (variant.account_label ? " · " + variant.account_label : "")) : null,
        " ", tag(variant.stage))),
    variant.concept ? h("div", {class: "small muted"}, variant.concept) : null,
    variantSteps(variant, product),
    h("div", {class: "vmsg"}, variant.message || ""),
    variant.skip_images ? h("div", {class: "small muted"}, "Không tạo ảnh — video tạo thẳng từ ảnh sản phẩm gốc") : null,
    variant.skip_images ? null : h("div", {class: "bar"}, h("i", {style: "width:" + Math.round(100 * Math.min(count, variant.image_target) / variant.image_target) + "%"})),
    variant.skip_images ? null : h("div", {class: "small muted"}, "Ảnh: " + count + "/" + variant.image_target),
    variant.skip_images ? null : thumbs,
    variant.storyboard ? h("div", {class: "small muted"}, "Storyboard: ",
      h("a", {href: variant.storyboard, target: "_blank"}, "xem ảnh gốc")) : null,
    product.image_source === "storyboard_manual" && ["need_storyboard", "failed", "stopped", "done"].includes(variant.stage)
      ? storyboardBox(run, product, variant) : null,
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

// Manual storyboard (e.g. ChatGPT): copy the prompt, attach the product photos, upload the result.
function storyboardBox(run, product, variant) {
  const status = h("span", {class: "small muted"});
  const promptBox = h("textarea", {class: "sb-prompt hidden", rows: 6, readonly: true});
  const input = h("input", {type: "file", accept: "image/jpeg,image/png,image/webp", hidden: true});
  const photos = h("div", {class: "sb-photos"});
  const done = variant.stage === "done";
  const copy = h("button", {type: "button", class: "ghost small-btn", onclick: async () => {
    try {
      const data = await api("/api/tasks/" + encodeURIComponent(run.id) + "/variants/" + encodeURIComponent(variant.id));
      if (!data.storyboard_prompt) throw new Error("Kịch bản này chưa có prompt storyboard (tạo lại kịch bản với VideoScript mới)");
      promptBox.value = data.storyboard_prompt;
      try { await navigator.clipboard.writeText(data.storyboard_prompt); toast("Đã copy prompt storyboard — dán vào ChatGPT kèm ảnh sản phẩm."); }
      catch { promptBox.classList.remove("hidden"); promptBox.select(); toast("Không copy tự động được: hãy copy trong ô bên dưới."); }
    } catch (error) { toast(error.message); }
  }}, "📋 Copy prompt storyboard");
  const upload = h("button", {type: "button", class: done ? "ghost small-btn" : "primary small-btn", onclick: () => input.click()},
    done ? "⬆ Tải storyboard khác & làm lại video" : "⬆ Tải ảnh storyboard lên");
  input.addEventListener("change", async () => {
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    const form = new FormData();
    form.append("file", file, file.name);
    upload.disabled = true;
    status.textContent = "Đang tải lên và cắt storyboard…";
    try {
      await api("/api/tasks/" + encodeURIComponent(run.id) + "/variants/" + encodeURIComponent(variant.id) + "/storyboard",
        {method: "POST", body: form});
      toast("Đã nhận storyboard — đang tạo video.");
      refreshTasks();
    } catch (error) { status.textContent = error.message; upload.disabled = false; }
  });
  api("/api/products/" + encodeURIComponent(product.name) + "/images").then((data) => {
    photos.replaceChildren(...data.images.slice(0, 6).map((img) => h("a", {href: img.url, download: img.file, title: (img.main ? "★ " : "") + img.file},
      h("img", {src: img.url, loading: "lazy", alt: img.file}), img.main ? h("span", {}, "★") : null)));
  }).catch(() => {});
  return h("div", {class: "sb-box"},
    h("b", {}, done ? "Storyboard tự làm" : "Cần storyboard cho video này"),
    h("ol", {class: "small"},
      h("li", {}, "Bấm Copy prompt storyboard, dán vào ChatGPT."),
      h("li", {}, "Đính kèm ảnh sản phẩm (ảnh ★ bao bì đầu tiên) — bấm ảnh dưới đây để tải về:"),
      h("li", {}, "Tải ảnh storyboard ChatGPT trả về, rồi bấm Tải ảnh storyboard lên.")),
    photos,
    h("div", {class: "row-btns"}, copy, upload, status),
    promptBox, input);
}

// Variant groups used by the task filter and the product summaries.
const isFail = (v) => v.stage === "failed" || v.stage === "stopped";
const isActive = (v) => !["done", "failed", "stopped"].includes(v.stage);
const isBusy = (v) => ["images", "video", "voice"].includes(v.stage);
const isDone = (v) => v.stage === "done";
const productFailed = (p) => p.stage === "failed" || p.variants.some(isFail);
const TASK_FILTERS = {all: ["Tất cả", () => true], fail: ["Lỗi", isFail], active: ["Đang chạy", isActive], done: ["Xong", isDone]};
const taskFilter = new Map(); // task id -> key of TASK_FILTERS

// Products can be folded one by one; the choice is remembered in this browser.
const productOpen = JSON.parse(localStorageGet("acv-product-open") || "{}");
function setProductOpen(key, open) {
  productOpen[key] = open;
  const keys = Object.keys(productOpen);
  if (keys.length > 400) keys.slice(0, keys.length - 400).forEach(k => delete productOpen[k]);
  localStorageSet("acv-product-open", JSON.stringify(productOpen));
}
// Default: a small task shows everything; a big one only what needs a look (errors, work in progress).
const productDefaultOpen = (product, many) => !many || productFailed(product) || product.variants.some(isBusy);
const productIsOpen = (run, product, many) => {
  const key = run.id + "/" + product.id;
  return key in productOpen ? productOpen[key] : productDefaultOpen(product, many);
};

const productCache = new Map();
function productNode(run, product, filter, many) {
  let entry = productCache.get(product.id);
  if (!entry) {
    entry = {head: h("div"), list: h("div")};
    entry.node = h("article", {class: "pcard"}, entry.head, entry.list);
    productCache.set(product.id, entry);
  }
  const key = run.id + "/" + product.id;
  // A filter shows its matches unfolded: that is what the user asked to see.
  const open = filter !== "all" || productIsOpen(run, product, many);
  const toggle = (event) => {
    if (event.target.closest("a, button")) return;
    if (event.type === "keydown") {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
    }
    if (filter !== "all") return;
    setProductOpen(key, !open);
    renderTasks(taskState);
  };
  const v = product.variants;
  const failed = v.filter(isFail).length;
  const busy = v.filter(isActive).length;
  const display = productLabel(product.name, product.product_name);
  // replaceChildren() would render null as the text "null", so build via h().
  entry.head.replaceChildren(...h("div", {},
    h("div", {class: "phead", role: "button", tabindex: "0", "aria-expanded": String(open), onclick: toggle, onkeydown: toggle},
      h("span", {class: "caret"}, open ? "▾" : "▸"),
      h("h3", {title: display}, display),
      h("span", {class: "pchips"},
        v.length ? h("span", {class: "chip" + (v.every(isDone) ? " ok" : ""), title: "Video xong / tổng"}, "✓ " + v.filter(isDone).length + "/" + v.length) : null,
        busy ? h("span", {class: "chip run", title: "Đang chạy / chờ"}, "● " + busy) : null,
        failed ? h("span", {class: "chip bad", title: "Lỗi / dừng"}, "✗ " + failed) : null,
        product.scripts_url ? h("a", {href: product.scripts_url, target: "_blank", class: "small"}, "scripts.json") : null,
        v.some(x => x.video) ? h("a", {href: "/api/tasks/" + encodeURIComponent(run.id) + "/download?product=" + encodeURIComponent(product.name),
          class: "small", title: "Tải video của sản phẩm này"}, "⬇") : null,
        tag(product.stage))),
    open && product.message ? h("div", {class: "pmsg"}, product.message) : null,
    product.error ? h("div", {class: "verror perr"}, product.error) : null).childNodes);
  entry.node.className = "pcard" + (open ? "" : " folded") + (productFailed(product) ? " has-fail" : "");
  entry.list.classList.toggle("hidden", !open);
  const shown = filter === "all" ? v : v.filter(TASK_FILTERS[filter][1]);
  syncChildren(entry.list, open ? shown.map((variant) => variantNode(run, product, variant)) : []);
  return entry.node;
}

// Scroll to the next error of a task (cycling), with a short highlight.
function nextError(entry) {
  const targets = [...entry.products.querySelectorAll(".variant.fail, .perr")];
  if (!targets.length) return toast("Không còn mục lỗi nào");
  entry.errIdx = ((entry.errIdx ?? -1) + 1) % targets.length;
  const el = targets[entry.errIdx];
  el.scrollIntoView({behavior: "smooth", block: "center"});
  el.classList.remove("flash");
  void el.offsetWidth; // restart the animation
  el.classList.add("flash");
}

// From the task header: open the task with only its errors listed, then go to the first one.
async function jumpToError(taskId) {
  taskFilter.set(taskId, "fail");
  setOpen(taskId, true);
  const entry = taskCache.get(taskId);
  if (entry) entry.errIdx = -1;
  renderTasks(taskState);
  try { await refreshTasks(); } catch (error) { toast(error.message); }
  const fresh = taskCache.get(taskId);
  if (fresh) requestAnimationFrame(() => nextError(fresh));
}

function foldProducts(run, open) {
  taskFilter.set(run.id, "all");
  run.products.forEach(p => setProductOpen(run.id + "/" + p.id, open));
  renderTasks(taskState);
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
  if (!task.running && s.waiting) [label, cls] = ["Chờ storyboard", "warn"];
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
      h("div", {class: "task-meta"},
        h("span", {class: "chip" + (s.variants && s.done === s.variants ? " ok" : "")}, "✓ " + (s.done || 0) + "/" + (s.variants || 0) + " video"),
        s.running ? h("span", {class: "chip run"}, "● " + s.running + " đang chạy") : null,
        s.scripting ? h("span", {class: "chip run"}, "✎ " + s.scripting + " viết kịch bản") : null,
        s.queued ? h("span", {class: "chip"}, s.queued + " chờ") : null,
        s.waiting ? h("span", {class: "chip warn"}, s.waiting + " chờ storyboard") : null,
        s.failed ? h("button", {type: "button", class: "chip bad chip-btn", title: "Mở task và cuộn tới mục lỗi",
          onclick: (e) => { e.stopPropagation(); jumpToError(task.id); }}, "⚠ " + s.failed + " lỗi/dừng — xem ›") : null),
      h("div", {class: "task-names small muted", title: names.join(", ")},
        (s.products || 0) + " sản phẩm: " + names.slice(0, 4).join(", ") + (names.length > 4 ? " +" + (names.length - 4) : "")),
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
  const counts = Object.fromEntries(Object.entries(TASK_FILTERS).map(([key, [, fn]]) => [key, variants.filter(fn).length]));
  counts.fail += run.products.filter(p => p.stage === "failed" && !p.variants.some(isFail)).length;
  let filter = taskFilter.get(run.id) || "all";
  if (filter !== "all" && !counts[filter]) { filter = "all"; taskFilter.delete(run.id); } // e.g. errors re-run
  const setFilter = (key) => { taskFilter.set(run.id, key); entry.errIdx = -1; renderTasks(taskState); };
  // Filter (with counts) + quick actions: replaces the big stat boxes, one compact row.
  const bar = h("div", {class: "tbar"},
    h("span", {class: "small muted"}, run.products.length + " sản phẩm"),
    h("div", {class: "seg", role: "tablist"}, Object.entries(TASK_FILTERS)
      .filter(([key]) => key === "all" || counts[key])
      .map(([key, [label]]) => h("button", {type: "button", role: "tab", "aria-selected": String(filter === key),
        class: "seg-btn " + key + (filter === key ? " on" : ""), onclick: () => setFilter(key)}, label + " " + counts[key]))),
    counts.fail ? h("button", {type: "button", class: "danger small-btn", title: "Cuộn tới mục lỗi tiếp theo",
      onclick: () => { if (filter === "all") setFilter("fail"); requestAnimationFrame(() => nextError(entry)); }}, "↓ Tới lỗi tiếp") : null,
    h("span", {class: "spacer"}),
    run.products.length > 1 ? h("button", {type: "button", class: "link", onclick: () => foldProducts(run, true)}, "Mở tất cả") : null,
    run.products.length > 1 ? h("button", {type: "button", class: "link", onclick: () => foldProducts(run, false)}, "Thu gọn tất cả") : null);
  const workers = workerRow(detail.workers);
  entry.top.replaceChildren(...[workers, bar].filter(Boolean));
  const many = run.products.length > 3;
  const shown = filter === "all" ? run.products : run.products.filter(p =>
    p.variants.some(TASK_FILTERS[filter][1]) || (filter === "fail" && p.stage === "failed"));
  syncChildren(entry.products, shown.map((product) => productNode(run, product, filter, many)));
}

function taskNode(task, index) {
  let entry = taskCache.get(task.id);
  if (!entry) {
    entry = {top: h("div", {class: "task-top"}), products: h("div", {class: "products"}), headBox: h("div")};
    entry.body = h("div", {class: "task-body"}, entry.top, entry.products);
    entry.node = h("section", {class: "task"}, entry.headBox, entry.body);
    entry.headBox.addEventListener("click", (event) => {
      if (event.target.closest(".task-actions, .chip-btn")) return;
      setOpen(entry.task.id, !isOpen(entry.task, entry.index));
      renderTasks(taskState);
      if (isOpen(entry.task, entry.index)) refreshTasks().catch((error) => toast(error.message));
    });
    entry.headBox.addEventListener("keydown", (event) => {
      if ((event.key === "Enter" || event.key === " ") && !event.target.closest(".task-actions, .chip-btn")) {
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
