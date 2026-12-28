// Gofile's own page asks Gofile for the list of files. This reads the same answer that the page gets. It asks for nothing itself.
(() => {
  const ours = u => /^https:\/\/api\.gofile\.io\/contents\/[\w-]+(\?|$)/.test(String(u));
  const pass = data => { try { window.postMessage({ simonPi: "gofile", data }, location.origin); } catch (e) {} };
  const real = window.fetch;
  window.fetch = async function (...a) {
    const r = await real.apply(this, a);
    try { if (ours(a[0] && a[0].url || a[0])) r.clone().json().then(pass, () => {}); } catch (e) {}
    return r;
  };
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) {
    if (ours(url)) this.addEventListener("load", () => { try { pass(typeof this.response === "string" ? JSON.parse(this.response) : this.response); } catch (e) {} });
    return open.call(this, method, url, ...rest);
  };
})();
