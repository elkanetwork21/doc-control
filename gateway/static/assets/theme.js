/* Tema terang/gelap: dipasang di <head> agar tidak berkedip saat halaman dimuat.
   Pilihan disimpan di localStorage; bila belum pernah memilih, ikuti sistem. */
(function () {
  "use strict";

  var KEY = "editgw.theme";
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  var meta = document.querySelector('meta[name="theme-color"]');
  var lightColor = meta ? (meta.getAttribute("content") || "#2563eb") : "#2563eb";

  function stored() {
    try {
      var value = localStorage.getItem(KEY);
      return value === "dark" || value === "light" ? value : null;
    } catch (err) {
      return null;
    }
  }

  function preferred() {
    return stored() || (media && media.matches ? "dark" : "light");
  }

  function refresh(button) {
    if (!button) return;
    var dark = root.getAttribute("data-theme") === "dark";
    var label = button.querySelector(".theme-label");
    if (label) label.textContent = dark ? "Terang" : "Gelap";
    var text = dark ? "Aktifkan tema terang" : "Aktifkan tema gelap";
    button.setAttribute("aria-label", text);
    button.setAttribute("title", text);
  }

  function apply(theme, persist) {
    root.setAttribute("data-theme", theme);
    root.style.colorScheme = theme;
    if (meta) meta.setAttribute("content", theme === "dark" ? "#0b1220" : lightColor);
    if (persist) {
      try { localStorage.setItem(KEY, theme); } catch (err) { /* mode privat */ }
    }
    document.querySelectorAll("[data-theme-toggle]").forEach(refresh);
  }

  function makeButton() {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn ghost sm theme-toggle";
    button.setAttribute("data-theme-toggle", "");
    button.innerHTML =
      '<svg class="theme-icon theme-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z"></path></svg>' +
      '<svg class="theme-icon theme-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<circle cx="12" cy="12" r="4"></circle>' +
      '<path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"></path></svg>' +
      '<span class="theme-label"></span>';
    button.addEventListener("click", function () {
      apply(root.getAttribute("data-theme") === "dark" ? "light" : "dark", true);
    });
    refresh(button);
    return button;
  }

  function mount() {
    if (document.querySelector("[data-theme-toggle]")) return;
    var button = makeButton();
    var slot = document.querySelector(".topbar .flex.items-center");
    if (slot) {
      slot.insertBefore(button, slot.firstChild);
      return;
    }
    var setupTop = document.querySelector(".setup-top-inner");
    if (setupTop) {
      setupTop.insertBefore(button, setupTop.querySelector(".setup-secure"));
      return;
    }
    button.classList.add("theme-toggle-floating");
    document.body.appendChild(button);
  }

  apply(preferred(), false);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }

  if (media) {
    var onChange = function () {
      if (!stored()) apply(media.matches ? "dark" : "light", false);
    };
    if (media.addEventListener) media.addEventListener("change", onChange);
    else if (media.addListener) media.addListener(onChange);
  }
})();
