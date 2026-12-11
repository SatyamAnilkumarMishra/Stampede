import { apiFetch } from "../api.js";
import { setAuth } from "../auth.js";
import { renderNav, showToast } from "../ui.js";

renderNav("login.html");

const tabLogin = document.getElementById("tabLogin");
const tabRegister = document.getElementById("tabRegister");
const loginForm = document.getElementById("loginForm");
const registerForm = document.getElementById("registerForm");

tabLogin.addEventListener("click", () => {
  loginForm.classList.remove("hidden");
  registerForm.classList.add("hidden");
  tabLogin.classList.remove("btn-secondary");
  tabRegister.classList.add("btn-secondary");
});

tabRegister.addEventListener("click", () => {
  registerForm.classList.remove("hidden");
  loginForm.classList.add("hidden");
  tabRegister.classList.remove("btn-secondary");
  tabLogin.classList.add("btn-secondary");
});

loginForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("loginBtn");
  btn.disabled = true;
  try {
    const data = await apiFetch("/auth/login", {
      method: "POST",
      body: JSON.stringify({
        email: document.getElementById("loginEmail").value.trim(),
        password: document.getElementById("loginPassword").value,
      }),
    });
    setAuth(data.access_token, data.user);
    showToast("Signed in!");
    window.location.href = "/index.html";
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
});

registerForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("regBtn");
  btn.disabled = true;
  try {
    await apiFetch("/auth/register", {
      method: "POST",
      body: JSON.stringify({
        email: document.getElementById("regEmail").value.trim(),
        password: document.getElementById("regPassword").value,
        role: document.getElementById("regRole").value,
      }),
    });
    showToast("Account created! Please sign in.");
    tabLogin.click();
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
});
