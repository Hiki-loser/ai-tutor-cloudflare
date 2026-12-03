(() => {
  "use strict";
  const form = document.querySelector("#authForm");
  const submit = document.querySelector("#authSubmit");
  const toggle = document.querySelector("#authSwitch");
  const title = document.querySelector("#authTitle");
  const hint = document.querySelector("#registerHint");
  const error = document.querySelector("#authError");
  const password = document.querySelector("#password");
  let registering = false;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = toggle.disabled = true;
    error.textContent = "";
    const credentials = Object.fromEntries(new FormData(form));
    try {
      const res = await fetch(registering ? "/api/auth/register" : "/api/auth/login", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(credentials),
      });
      const result = await res.json();
      if (!res.ok) throw new Error(result.error || "登录服务暂时不可用");
      form.reset();
      location.reload();
    } catch (err) {
      error.textContent = err.message;
    } finally {
      submit.disabled = toggle.disabled = false;
    }
  });

  toggle.addEventListener("click", () => {
    registering = !registering;
    title.textContent = registering ? "创建学习账号" : "登录学习工作区";
    submit.textContent = registering ? "注册并登录" : "登录";
    toggle.textContent = registering ? "返回登录" : "创建账号";
    hint.hidden = !registering;
    password.autocomplete = registering ? "new-password" : "current-password";
    password.value = "";
    error.textContent = "";
  });
  submit.disabled = toggle.disabled = false;
})();
