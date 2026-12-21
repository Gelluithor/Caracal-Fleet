'use strict';
/* Signing in: passkeys (JSON of the server <-> the WebAuthn API) and the field for a six-digit code. The same file is in
   CARACAL and in CARACAL Fleet. */
window.Passkey = (() => {
  const dec = s => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const enc = b => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  const ids = list => (list || []).map(x => ({ ...x, id: dec(x.id) }));
  const isIp = /^(\d{1,3}\.){3}\d{1,3}$|^\[/.test(location.hostname);
  return {
    // '' = can be used here; otherwise why not: 'https' (not a secure page), 'ip' (opened by an IP address), 'browser'
    problem: () => (!window.isSecureContext ? 'https' : isIp ? 'ip' : !window.PublicKeyCredential ? 'browser' : ''),
    async create(o) {
      const c = await navigator.credentials.create({ publicKey: { ...o, challenge: dec(o.challenge), user: { ...o.user, id: dec(o.user.id) }, excludeCredentials: ids(o.excludeCredentials) } });
      return { id: c.id, rawId: enc(c.rawId), type: c.type, clientExtensionResults: {}, response: { clientDataJSON: enc(c.response.clientDataJSON), attestationObject: enc(c.response.attestationObject) } };
    },
    async get(o) {
      const c = await navigator.credentials.get({ publicKey: { ...o, challenge: dec(o.challenge), allowCredentials: ids(o.allowCredentials) } });
      const r = c.response;
      return { id: c.id, rawId: enc(c.rawId), type: c.type, clientExtensionResults: {}, response: { clientDataJSON: enc(r.clientDataJSON), authenticatorData: enc(r.authenticatorData), signature: enc(r.signature), userHandle: r.userHandle ? enc(r.userHandle) : null } };
    },
  };
})();

/* Six boxes over one real input: password managers and phones fill it in, a paste works and a screen reader reads one
   field. full(code) runs once when the sixth digit is there. */
window.OtpField = (box, full) => {
  const input = box.querySelector('input'), cells = [...box.querySelectorAll('i')];
  let sent = '';
  const draw = () => {
    input.value = input.value.replace(/\D/g, '').slice(0, 6);
    const at = document.activeElement === input ? Math.min(input.value.length, 5) : -1;
    cells.forEach((c, i) => { c.textContent = input.value[i] || ''; c.className = `${input.value[i] ? 'on' : ''} ${i === at ? 'at' : ''}`; });
    if (input.value.length === 6 && input.value !== sent) { sent = input.value; full && full(sent); }
    if (input.value.length < 6) sent = '';
  };
  ['input', 'focus', 'blur'].forEach(e => input.addEventListener(e, draw));
  draw();
  return { value: () => input.value, focus: () => input.focus(), clear() { input.value = ''; sent = ''; draw(); }, bad() { box.classList.remove('shake'); void box.offsetWidth; box.classList.add('shake'); } };
};
