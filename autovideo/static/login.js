"use strict";
document.getElementById("loginForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = document.getElementById("loginBtn");
  const error = document.getElementById("loginError");
  error.textContent = "";
  button.disabled = true;
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        username: document.getElementById("username").value,
        password: document.getElementById("password").value,
      }),
    });
    if (response.ok) {
      window.location.replace("/");
      return;
    }
    const data = await response.json().catch(() => ({}));
    error.textContent = data.detail || "Đăng nhập thất bại";
    document.getElementById("password").value = "";
    document.getElementById("password").focus();
  } catch {
    error.textContent = "Không kết nối được máy chủ";
  } finally {
    button.disabled = false;
  }
});
