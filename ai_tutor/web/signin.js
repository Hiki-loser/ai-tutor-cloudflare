(() => {
  "use strict";
  const form = document.querySelector("#authForm");
  const email = document.querySelector("#loginEmail");
  const code = document.querySelector("#loginCode");
  const panel = document.querySelector("#authCodePanel");
  const submit = document.querySelector("#authSubmit");
  const useCode = document.querySelector("#useExistingCode");
  const resend = document.querySelector("#resendCode");
  const change = document.querySelector("#changeEmail");
  const error = document.querySelector("#authError");
  const status = document.querySelector("#authStatus");
  let cooldownUntil = 0;
  let timer;
  let busy = false;

  function controls() {
    const seconds = Math.max(0, Math.ceil((cooldownUntil - Date.now()) / 1000));
    submit.disabled = useCode.disabled = change.disabled = busy;
    resend.disabled = busy || seconds > 0;
    resend.textContent = seconds ? `${seconds} 秒后可重发` : "重发验证码";
    if (!seconds) clearInterval(timer);
  }

  function showCode() {
    email.readOnly = true;
    panel.hidden = false;
    code.disabled = false;
    submit.textContent = "验证并登录";
    useCode.hidden = true;
    resend.hidden = change.hidden = false;
    code.focus();
  }

  async function post(path, payload) {
    const res = await fetch(path, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "登录服务暂时不可用");
    return data;
  }

  async function perform(action) {
    if (busy) return;
    busy = true;
    controls();
    error.textContent = "";
    status.textContent = "";
    try {
      await action();
    } catch (err) {
      error.textContent = err.message;
    } finally {
      busy = false;
      controls();
    }
  }

  function sendCode() {
    return perform(async () => {
      const data = await post("/api/auth/request-code", {email: email.value});
      showCode();
      code.value = "";
      status.textContent = "验证码已发送，10 分钟内有效。";
      cooldownUntil = Date.now() + data.cooldownSeconds * 1000;
      clearInterval(timer);
      timer = setInterval(controls, 1000);
    });
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    if (panel.hidden) {
      sendCode();
      return;
    }
    perform(async () => {
      await post("/api/auth/verify-code", {email: email.value, code: code.value});
      location.reload();
    });
  });
  useCode.addEventListener("click", () => {
    if (email.reportValidity()) showCode();
  });
  resend.addEventListener("click", sendCode);
  change.addEventListener("click", () => {
    clearInterval(timer);
    cooldownUntil = 0;
    form.reset();
    email.readOnly = false;
    panel.hidden = code.disabled = true;
    submit.textContent = "发送验证码";
    useCode.hidden = false;
    resend.hidden = change.hidden = true;
    error.textContent = status.textContent = "";
    email.focus();
    controls();
  });
  controls();
})();
