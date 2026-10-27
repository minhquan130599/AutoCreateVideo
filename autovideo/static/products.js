"use strict";
// Product folders: create a product and upload / promote / delete its photos.
// Uses $, h, api, toast and loadProducts from app.js.

const productDialog = $("productDialog");
let productMode = "create";   // "create" | "manage"
let productCurrent = null;    // product (folder) name in manage mode
let pendingFiles = [];        // files picked before the product exists (create mode)
let productSaved = {display_name: "", notes: ""}; // to save the fields only when changed

function openProductDialog(name) {
  productMode = name ? "manage" : "create";
  productCurrent = name || null;
  pendingFiles = [];
  $("productError").textContent = "";
  $("productName").value = "";
  $("productDisplay").value = "";
  $("productNotes").value = "";
  productSaved = {display_name: "", notes: ""};
  $("refSheetBox").classList.toggle("hidden", !name);
  $("refPrompt").classList.add("hidden");
  $("refStatus").textContent = "";
  $("productNameRow").classList.toggle("hidden", Boolean(name));
  $("productDialogTitle").textContent = name ? "Ảnh sản phẩm: " + name : "Sản phẩm mới";
  $("productSave").textContent = name ? "Lưu & đóng" : "Tạo sản phẩm";
  $("productHint").textContent = name
    ? "★ = ảnh bao bì chuẩn (chụp rõ mặt trước bao bì, đủ sáng): luôn gửi đầu tiên và là mẫu bao bì duy nhất trong video."
    : "Có thể thêm ảnh ngay hoặc sau khi tạo. Nhớ có 1 ảnh chụp rõ mặt trước bao bì để đặt ★.";
  $("productPending").replaceChildren();
  $("productImages").replaceChildren();
  productDialog.showModal();
  if (name) { loadProductImages(); pollReferenceJob(true); }
  else $("productName").focus();
}
window.openProductDialog = openProductDialog;

async function loadProductImages() {
  try {
    const data = await api("/api/products/" + encodeURIComponent(productCurrent) + "/images");
    productSaved = {display_name: data.display_name || "", notes: data.notes || ""};
    $("productDisplay").value = productSaved.display_name;
    $("productNotes").value = productSaved.notes;
    renderProductImages(data.images);
  } catch (error) {
    $("productError").textContent = error.message;
  }
}

function photoTile(src, label, {main = false, pending = false, actions = []} = {}) {
  return h("div", {class: "photo" + (main ? " main" : "") + (pending ? " pending" : "")},
    h("img", {src, alt: label, loading: "lazy"}),
    main ? h("span", {class: "photo-tag"}, "★ Ảnh chính") : null,
    actions.length ? h("div", {class: "photo-actions"}, actions) : null,
    h("div", {class: "photo-name", title: label}, label));
}

function renderProductImages(images) {
  const base = "/api/products/" + encodeURIComponent(productCurrent) + "/images/";
  $("productImages").replaceChildren(...images.map((img) => photoTile(base + encodeURIComponent(img.file) + "?v=" + img.size, img.file, {
    main: img.main,
    actions: [
      img.main ? null : h("button", {type: "button", title: "Đặt làm ảnh chính", onclick: () => setMainImage(img.file)}, "★"),
      h("button", {type: "button", title: "Xoá ảnh", onclick: () => deleteImage(img.file)}, "🗑"),
    ].filter(Boolean),
  })));
  if (!images.length) $("productImages").append(h("p", {class: "small muted"}, "Chưa có ảnh nào."));
}

function renderPending() {
  $("productPending").replaceChildren(...pendingFiles.map((file, index) => photoTile(file.preview, file.name, {
    pending: true,
    actions: [h("button", {type: "button", title: "Bỏ ảnh này", onclick: () => {
      URL.revokeObjectURL(file.preview);
      pendingFiles.splice(index, 1);
      renderPending();
    }}, "✕")],
  })));
}

async function uploadFiles(name, files) {
  const form = new FormData();
  files.forEach((file) => form.append("files", file, file.name));
  const result = await api("/api/products/" + encodeURIComponent(name) + "/images", {method: "POST", body: form});
  if (result.rejected.length) toast("Bỏ qua: " + result.rejected.join("; "));
  return result;
}

async function addFiles(fileList) {
  const files = [...fileList].filter((f) => /^image\/(jpeg|png|webp)$/.test(f.type) || /\.(jpe?g|png|webp)$/i.test(f.name));
  if (!files.length) return toast("Chỉ nhận ảnh JPG, PNG, WEBP.");
  if (productMode === "create") {
    files.forEach((file) => { file.preview = URL.createObjectURL(file); pendingFiles.push(file); });
    renderPending();
    return;
  }
  try {
    $("productError").textContent = "Đang tải ảnh lên…";
    await uploadFiles(productCurrent, files);
    $("productError").textContent = "";
    await loadProductImages();
    loadProducts();
  } catch (error) {
    $("productError").textContent = error.message;
  }
}

async function setMainImage(file) {
  try {
    const data = await api("/api/products/" + encodeURIComponent(productCurrent) + "/images/" + encodeURIComponent(file) + "/main", {method: "POST"});
    renderProductImages(data.images);
    loadProducts();
  } catch (error) { $("productError").textContent = error.message; }
}

async function deleteImage(file) {
  if (!confirm("Xoá ảnh \"" + file + "\" khỏi sản phẩm?")) return;
  try {
    const data = await api("/api/products/" + encodeURIComponent(productCurrent) + "/images/" + encodeURIComponent(file), {method: "DELETE"});
    renderProductImages(data.images);
    loadProducts();
  } catch (error) { $("productError").textContent = error.message; }
}

// ---- dropzone
const drop = $("productDrop");
drop.addEventListener("click", () => $("productFiles").click());
drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("productFiles").click(); } });
$("productFiles").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
["dragenter", "dragover"].forEach((type) => drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((type) => drop.addEventListener(type, () => drop.classList.remove("over")));
drop.addEventListener("drop", (e) => { e.preventDefault(); addFiles(e.dataTransfer.files); });

// ---- save / close
$("productForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fields = {display_name: $("productDisplay").value.trim(), notes: $("productNotes").value.trim()};
  if (productMode === "manage") {
    if (fields.display_name === productSaved.display_name && fields.notes === productSaved.notes) {
      productDialog.close();
      return;
    }
    $("productSave").disabled = true;
    try {
      await api("/api/products/" + encodeURIComponent(productCurrent), {
        method: "PATCH", headers: {"Content-Type": "application/json"}, body: JSON.stringify(fields),
      });
      await loadProducts();
      productDialog.close();
    } catch (error) {
      $("productError").textContent = error.message;
    } finally {
      $("productSave").disabled = false;
    }
    return;
  }
  const name = $("productName").value.trim();
  if (!name) { $("productError").textContent = "Nhập mã sản phẩm."; return; }
  $("productSave").disabled = true;
  try {
    const created = await api("/api/products", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name, display_name: fields.display_name, notes: fields.notes}),
    });
    if (pendingFiles.length) await uploadFiles(created.name, pendingFiles);
    pendingFiles.forEach((f) => URL.revokeObjectURL(f.preview));
    await loadProducts();
    toast("Đã tạo sản phẩm \"" + created.name + "\".");
    openProductDialog(created.name); // continue in manage mode (set main photo, add more)
  } catch (error) {
    $("productError").textContent = error.message;
  } finally {
    $("productSave").disabled = false;
  }
});
$("productClose").addEventListener("click", () => productDialog.close());
$("btnNewProduct").addEventListener("click", () => openProductDialog(null));


// ---- product reference sheet (ChatGPT prompt or made by Muse)
async function saveFieldsFirst() {
  // The prompt uses the saved product name: save edits before building it.
  const fields = {display_name: $("productDisplay").value.trim(), notes: $("productNotes").value.trim()};
  if (fields.display_name !== productSaved.display_name || fields.notes !== productSaved.notes) {
    await api("/api/products/" + encodeURIComponent(productCurrent), {
      method: "PATCH", headers: {"Content-Type": "application/json"}, body: JSON.stringify(fields),
    });
    productSaved = fields;
  }
}

$("refCopy").addEventListener("click", async () => {
  try {
    await saveFieldsFirst();
    const data = await api("/api/products/" + encodeURIComponent(productCurrent) + "/reference-prompt?contents=" + $("refContents").value);
    $("refPrompt").value = data.prompt;
    try { await navigator.clipboard.writeText(data.prompt); toast("Đã copy prompt — dán vào ChatGPT kèm ảnh sản phẩm thật."); }
    catch { $("refPrompt").classList.remove("hidden"); $("refPrompt").select(); toast("Hãy copy prompt trong ô bên dưới."); }
  } catch (error) { $("refStatus").textContent = error.message; }
});

let refTimer = null;
async function pollReferenceJob(quiet = false) {
  clearTimeout(refTimer);
  if (!productCurrent || !productDialog.open) return;
  const slug = productCurrent;
  try {
    const job = await api("/api/products/" + encodeURIComponent(slug) + "/reference-sheet");
    if (slug !== productCurrent) return;
    $("refMuse").disabled = job.status === "running";
    $("refStatus").textContent = job.status === "idle" ? "" : (job.message || job.status);
    if (job.status === "running") refTimer = setTimeout(pollReferenceJob, 3000);
    else if (job.status === "done" && !quiet) { await loadProductImages(); loadProducts(); }
  } catch (error) { if (!quiet) $("refStatus").textContent = error.message; }
}

$("refMuse").addEventListener("click", async () => {
  try {
    await saveFieldsFirst();
    await api("/api/products/" + encodeURIComponent(productCurrent) + "/reference-sheet?contents=" + $("refContents").value, {method: "POST"});
    $("refStatus").textContent = "Đã gửi cho Muse…";
    refTimer = setTimeout(pollReferenceJob, 3000);
    $("refMuse").disabled = true;
  } catch (error) { $("refStatus").textContent = error.message; }
});
