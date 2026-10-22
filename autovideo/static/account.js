"use strict";
// Signed-in user, logout and password change. Uses $, api, toast from app.js.

// Sticky elements below the top bar follow its real height (it wraps on narrow screens).
const topbar = document.querySelector(".topbar");
const syncTopbarHeight = () => document.documentElement.style.setProperty("--topbar-h", topbar.offsetHeight + "px");
new ResizeObserver(syncTopbarHeight).observe(topbar);
syncTopbarHeight();

// On phones the user menu collapses into the 👤 button (see style.css); tap to open it.
const userMenu = $("userMenu");
function setUserMenu(open) {
  userMenu.classList.toggle("open", open);
  $("userToggle").setAttribute("aria-expanded", String(open));
}
$("userToggle").addEventListener("click", (event) => {
  event.stopPropagation();
  setUserMenu(!userMenu.classList.contains("open"));
});
document.addEventListener("click", (event) => {
  if (!userMenu.contains(event.target) || event.target.closest(".user-links button")) setUserMenu(false);
});

(async function loadUser() {
  try {
    const me = await api("/api/auth/me");
    $("userName").textContent = me.username;
  } catch { /* api() already redirects to /login on 401 */ }
})();

$("btnLogout").addEventListener("click", async () => {
  try { await fetch("/api/auth/logout", {method: "POST"}); } finally { window.location.replace("/login"); }
});

const pwdDialog = $("pwdDialog");
$("btnChangePwd").addEventListener("click", () => {
  $("pwdForm").reset();
  $("pwdError").textContent = "";
  pwdDialog.showModal();
});
$("pwdCancel").addEventListener("click", () => pwdDialog.close());
$("pwdForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const current = $("pwdCurrent").value;
  const next = $("pwdNew").value;
  if (next !== $("pwdNew2").value) {
    $("pwdError").textContent = "Hai lần nhập mật khẩu mới không khớp";
    return;
  }
  $("pwdSave").disabled = true;
  try {
    await api("/api/auth/password", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({current_password: current, new_password: next}),
    });
    pwdDialog.close();
    toast("Đã đổi mật khẩu. Các phiên đăng nhập khác đã bị đăng xuất.");
  } catch (error) {
    $("pwdError").textContent = error.message;
  } finally {
    $("pwdSave").disabled = false;
  }
});
