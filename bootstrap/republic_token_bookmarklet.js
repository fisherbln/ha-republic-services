// Republic Services → Home Assistant: one-time refresh-token grabber
// --------------------------------------------------------------------------
// HOW TO USE
// 1. Sign in to https://www.republicservices.com in a normal browser.
// 2. While on that site, run this script (as a bookmarklet, or paste the
//    minified one-liner into the DevTools console on the republicservices.com
//    tab).
// 3. A box pops up with a refresh token. Copy it, and paste it into the
//    Home Assistant "Republic Services" integration setup.
//
// It does NOT use the token after minting it, so the token stays valid for
// Home Assistant. The token is shown only to you, in your own browser.
// It needs an active republicservices.com login (the captcha is handled by
// your normal sign-in; this reuses that session silently).

(async () => {
  const CLIENT_ID = "bkJ9bYB0BG0y5gCSST5WZ62O9ZSqSAbM";
  const REDIRECT = "https://www.republicservices.com/auth";
  const AUTH = "https://my.republicservices.com";

  const b64u = (buf) =>
    btoa(String.fromCharCode(...new Uint8Array(buf)))
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");

  const verifier = b64u(crypto.getRandomValues(new Uint8Array(32)));
  const challenge = b64u(
    await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier))
  );

  const q = new URLSearchParams({
    client_id: CLIENT_ID,
    response_type: "code",
    redirect_uri: REDIRECT,
    audience: "https://rscom-rsa",
    scope: "openid profile email offline_access",
    code_challenge: challenge,
    code_challenge_method: "S256",
    prompt: "none",
    response_mode: "web_message",
    state: "ha",
    nonce: "ha",
  });

  const resp = await new Promise((resolve) => {
    let done = false;
    function onMsg(e) {
      if (e.origin !== AUTH) return;
      const d = e.data && e.data.response;
      if (d && (d.code || d.error)) {
        done = true;
        window.removeEventListener("message", onMsg);
        resolve(d);
      }
    }
    window.addEventListener("message", onMsg);
    const f = document.createElement("iframe");
    f.style.display = "none";
    f.src = AUTH + "/authorize?" + q.toString();
    document.body.appendChild(f);
    setTimeout(() => {
      if (!done) {
        window.removeEventListener("message", onMsg);
        resolve({ error: "timeout — are you signed in to republicservices.com?" });
      }
    }, 10000);
  });

  if (!resp.code) {
    alert(
      "Republic token error: " +
        (resp.error || "unknown") +
        "\n\nMake sure you are signed in to republicservices.com first, then run this again."
    );
    return;
  }

  const r = await fetch(AUTH + "/oauth/token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      grant_type: "authorization_code",
      client_id: CLIENT_ID,
      code: resp.code,
      code_verifier: verifier,
      redirect_uri: REDIRECT,
    }),
  });
  const j = await r.json();
  if (!j.refresh_token) {
    alert(
      "No refresh token returned (HTTP " +
        r.status +
        "). " +
        (j.error_description || j.error || "")
    );
    return;
  }

  // Show it for copying. We deliberately do NOT exercise it here, so it is
  // still fresh when Home Assistant uses it for the first time.
  window.prompt(
    "Copy this Republic Services refresh token into Home Assistant " +
      "(Settings → Devices & Services → Add Integration → Republic Services). " +
      "Treat it like a password.",
    j.refresh_token
  );
})();
