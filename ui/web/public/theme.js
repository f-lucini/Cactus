// Apply the theme before React mounts so the first paint is right. A file, not
// an inline script: the page's Content-Security-Policy allows scripts from the
// server only (api/main.py).
(function () {
  var mode;
  try { mode = localStorage.getItem('cactus.theme'); } catch (e) {}
  var hint = new URLSearchParams(location.search).get('theme');
  // Dark by default; a saved choice or the VS Code extension's hint wins.
  var t = mode === 'light' || mode === 'dark' ? mode : hint === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = t;
})();
