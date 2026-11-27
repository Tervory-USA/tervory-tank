(async function () {
  "use strict";
  const embed = document.currentScript;
  const root = new URL("./", embed.src);
  const api = new URL("../" + encodeURIComponent(embed.dataset.widgetKey) + "/", root);
  const host = document.createElement("span");
  if (document.body.contains(embed)) embed.after(host);
  else document.body.append(host);

  async function request(operation, user, payload) {
    const options = user ? {
      method: "POST",
      headers: {Authorization: "Bearer " + user.id_token, "Content-Type": "application/json"},
      body: JSON.stringify(payload),
    } : {};
    const response = await fetch(new URL(operation, api), {...options, credentials: "omit", cache: "no-store"});
    if (!response.ok) throw new Error();
    return response.json();
  }

  const config = await request("config");
  const words = config.wording;
  const library = document.createElement("script");
  library.src = new URL("oidc-client-ts.min.js", root).href;
  const loaded = new Promise((resolve, reject) => {
    library.onload = resolve;
    library.onerror = reject;
  });
  document.head.append(library);
  await loaded;

  const landing = location.origin + "/";
  const manager = new window.oidc.UserManager({
    authority: config.issuer, client_id: config.client_id, redirect_uri: landing,
    popup_redirect_uri: landing, post_logout_redirect_uri: landing, response_type: "code",
    scope: "openid profile email urn:zitadel:iam:user:resourceowner urn:zitadel:iam:org:id:" + config.organization,
    automaticSilentRenew: false, monitorSession: false, loadUserInfo: false,
  });
  const params = new URLSearchParams(location.search);
  if (params.has("state") && (params.has("code") || params.has("error"))) {
    const signedIn = await manager.signinCallback(location.href);
    if (!signedIn) return;
    history.replaceState(history.state, "", location.pathname + location.hash);
  }
  let user = await manager.getUser();
  if (user?.expired) {
    await manager.removeUser();
    user = null;
  }

  function button(label, action) {
    const control = document.createElement("button");
    control.type = "button";
    control.textContent = words[label];
    control.addEventListener("click", async () => {
      control.disabled = true;
      try { await action(); } catch { /* The host supplies approved failure wording when available. */ }
      finally { control.disabled = false; }
    });
    host.append(control);
  }

  async function render() {
    host.replaceChildren();
    const session = user ? await request("session", user, {}) : {};
    if (!words.consent_version) return;
    if (!user) {
      button("sign_in", async () => {
        try {
          user = await manager.signinPopup();
        } catch (err) {
          if (!["Popup blocked by user", "Attempted to navigate on a disposed window"].includes(err.message)) return;
          await manager.signinRedirect();
          return;
        }
        await render();
      });
      return;
    }
    host.append(document.createTextNode(user.profile.name || ""));
    button("sign_out", async () => manager.signoutRedirect());
    if (session.choice === "yes") {
      button("withdraw_consent", async () => {
        await request("withdraw", user, {});
        await render();
      });
    }
    if (session.choice !== null) return;
    const heading = document.createElement("strong");
    heading.textContent = words.consent_heading;
    const body = document.createElement("p");
    body.textContent = words.consent_body;
    const label = document.createElement("label");
    const marketing = document.createElement("input");
    marketing.type = "checkbox";
    label.append(marketing, document.createTextNode(words.marketing_opt_in));
    host.append(heading, body, label);
    async function choose(consent) {
      await request("consent", user, {consent, consent_version: words.consent_version,
                                      marketing: consent && marketing.checked});
      await render();
    }
    button("consent_yes", () => choose(true));
    button("consent_no", () => choose(false));
  }
  await render();
})().catch(() => {});
