window.CloudAccount = (() => {
  "use strict";
  const $ = (selector) => document.querySelector(selector);
  let account;
  let providers = [];

  function expired() {
    location.reload();
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers);
    if (account) headers.set("X-AI-Tutor-Account", account.id);
    const res = await fetch(path, {...options, headers});
    if (res.status === 401 || res.headers.get("X-AI-Tutor-Reload") === "1") expired();
    return res;
  }

  async function api(path, payload) {
    const res = await request(path, payload === undefined ? {} : {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    const result = await res.json();
    if (!res.ok) throw new Error(result.error || "服务暂时不可用");
    return result;
  }

  function showFeedback(message, ok = false) {
    const feedback = $("#cloudModelFeedback");
    feedback.textContent = message;
    feedback.toggleAttribute("data-ok", ok);
  }

  function syncSelected() {
    const provider = providers.find(item => item.id === $("#cloudProvider").value);
    if (!provider) return;
    $("#cloudModel").value = provider.model;
    $("#cloudKey").value = "";
    $("#cloudRemove").disabled = !provider.configured;
    $("#cloudKeyStatus").textContent = provider.configured
      ? "已保存密钥。如需替换或改用其他模型，请重新输入密钥。"
      : "尚未保存该提供方的密钥。";
  }

  function renderProviders(selected) {
    $("#cloudProvider").replaceChildren(...providers.map(provider =>
      new Option(provider.name + (provider.configured ? "（已配置）" : ""), provider.id)
    ));
    if (selected) $("#cloudProvider").value = selected;
    syncSelected();
  }

  async function openModels() {
    const dialog = $("#cloudModelDialog");
    $("#cloudOpenModels").disabled = true;
    try {
      const result = await api("/api/account/models");
      providers = result.providers;
      renderProviders();
      showFeedback("");
      dialog.showModal();
    } catch (err) {
      $("#cloudAccountStatus").textContent = err.message;
    } finally {
      $("#cloudOpenModels").disabled = false;
    }
  }

  async function updateModel(remove) {
    const form = $("#cloudModelForm");
    const provider = $("#cloudProvider").value;
    const key = $("#cloudKey");
    const payload = remove
      ? {provider, remove: true}
      : {provider, model: $("#cloudModel").value.trim(), api_key: key.value.trim()};

    showFeedback("");
    $("#cloudModelFields").disabled = true;
    try {
      const result = await api("/api/account/models", payload);
      providers = result.providers;
      renderProviders(provider);
      showFeedback(remove ? "已删除密钥" : "已保存密钥", true);
      window.dispatchEvent(new Event("modelsettingschange"));
    } catch (err) {
      showFeedback(err.message);
    } finally {
      key.value = "";
      form.querySelector("fieldset").disabled = false;
    }
  }

  async function init() {
    account = await api("/api/account");
    $("#cloudFooter").textContent = "Cloudflare 云端工作区";
    const status = $("#status");
    status.insertAdjacentHTML("beforebegin", '<div class="cloud-controls" id="cloudControls"></div>');
    $("#cloudControls").append(status);
    $("#cloudControls").insertAdjacentHTML("beforeend",
      '<button type="button" id="cloudOpenModels">模型设置</button>' +
      '<button type="button" id="cloudLogout">退出</button>' +
      '<span id="cloudAccountStatus" class="hint" role="status"></span>');
    $("#cloudAccountStatus").textContent = account.username;

    document.body.insertAdjacentHTML("beforeend", `
      <dialog id="cloudModelDialog" aria-labelledby="cloudModelTitle">
        <form id="cloudModelForm">
          <div class="panel-head">
            <h2 id="cloudModelTitle">模型设置</h2>
            <button type="button" id="cloudCloseModels" aria-label="关闭">×</button>
          </div>
          <p class="hintline">密钥加密保存在你的账号下。答疑时，问题和图片会发送给所选模型提供方。</p>
          <fieldset id="cloudModelFields" class="cloud-model-fields">
            <label for="cloudProvider">模型提供方</label>
            <select id="cloudProvider"></select>
            <label for="cloudModel">模型名称</label>
            <input type="text" id="cloudModel" maxlength="120" spellcheck="false" required>
            <label for="cloudKey">API Key</label>
            <input type="password" id="cloudKey" autocomplete="off" spellcheck="false" maxlength="512" required>
            <p class="hintline" id="cloudKeyStatus"></p>
            <div class="actions">
              <button type="submit" class="primary">保存密钥</button>
              <button type="button" id="cloudRemove">删除密钥</button>
            </div>
          </fieldset>
          <p class="cloud-feedback" id="cloudModelFeedback" role="status"></p>
        </form>
      </dialog>`);
    const dialog = $("#cloudModelDialog");
    dialog.addEventListener("close", () => { $("#cloudKey").value = ""; });
    $("#cloudOpenModels").addEventListener("click", openModels);
    $("#cloudCloseModels").addEventListener("click", () => dialog.close());
    $("#cloudProvider").addEventListener("change", () => { showFeedback(""); syncSelected(); });
    $("#cloudModelForm").addEventListener("submit", event => { event.preventDefault(); updateModel(false); });
    $("#cloudRemove").addEventListener("click", () => updateModel(true));
    $("#cloudLogout").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await api("/api/auth/logout", {});
        location.replace("/");
      } catch (err) {
        $("#cloudAccountStatus").textContent = err.message;
        button.disabled = false;
      }
    });

    window.addEventListener("pageshow", event => { if (event.persisted) expired(); });
  }

  return {init, openModels, expired, request, storagePrefix: () => account ? account.id + ":" : "pending:"};
})();
