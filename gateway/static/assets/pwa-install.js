(function () {
  'use strict';

  // Tombol "Pasang app" selalu tampil (kecuali sudah berjalan sebagai app).
  // Kalau browser memberi prompt install resmi, pakai itu; kalau tidak, tampilkan
  // petunjuk manual sesuai platform + status HTTPS.
  let deferred = null;
  let refreshing = false;

  function isStandalone() {
    return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
      window.navigator.standalone === true;
  }

  function setButtonsHidden(hidden) {
    document.querySelectorAll('[data-pwa-install]').forEach(function (button) {
      button.classList.toggle('hide', hidden);
    });
  }

  function platformSteps() {
    const ua = navigator.userAgent || '';
    const isIOS = /iPad|iPhone|iPod/.test(ua) ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    const isAndroid = /Android/i.test(ua);
    if (isIOS) {
      return '<li>Buka halaman ini dengan <b>Safari</b>.</li>' +
        '<li>Ketuk tombol <b>Bagikan</b> (kotak dengan panah ke atas).</li>' +
        '<li>Pilih <b>Add to Home Screen</b> / <b>Tambahkan ke Layar Utama</b>, lalu <b>Add</b>.</li>';
    }
    if (isAndroid) {
      return '<li>Buka menu <b>&#8942;</b> di Chrome.</li>' +
        '<li>Pilih <b>Install app</b> atau <b>Add to Home screen</b>.</li>' +
        '<li>Konfirmasi <b>Install</b>; ikon EditGW muncul di layar utama.</li>';
    }
    if (/Firefox/i.test(ua)) {
      return '<li>Firefox desktop belum mendukung pemasangan PWA.</li>' +
        '<li>Buka gateway ini dengan <b>Chrome</b> atau <b>Edge</b>, lalu klik ikon install di address bar.</li>';
    }
    return '<li>Klik menu <b>&#8942;</b> di Chrome (atau <b>&#8230;</b> di Edge).</li>' +
      '<li>Pilih <b>Install app</b>, atau <b>Apps &rarr; Install this site as an app</b>.</li>' +
      '<li>Atau klik ikon <b>install</b> di kanan address bar, lalu <b>Install</b>.</li>';
  }

  function installBodyHtml() {
    if (!window.isSecureContext) {
      return '<div class="callout warn"><b>Pemasangan app butuh HTTPS.</b><br>' +
        'Browser hanya mengizinkan install lewat <b>HTTPS</b> (atau localhost). ' +
        'Alamat ini masih <code>' + esc(location.protocol + '//' + location.host) + '</code>, ' +
        'jadi tombol install otomatis belum muncul.</div>' +
        '<p class="small muted">Minta IT mengaktifkan HTTPS/reverse proxy ' +
        '(panduan <code>docs/INSTALL-NAS.md</code>), lalu buka gateway lewat ' +
        '<code>https://...</code>. Setelah itu tombol ini langsung membuka installer app.</p>' +
        '<p class="small muted">Sementara ini, gunakan <b>Salin alamat</b> lalu simpan sebagai ' +
        'bookmark/favorit. Di Android, menu Chrome &rarr; <b>Add to Home screen</b> tetap bisa ' +
        'membuat shortcut (membuka di browser, bukan app penuh).</p>';
    }
    return '<p class="small muted">Install lewat browser supaya gateway bisa dibuka dari ikon ' +
      'tanpa mengetik alamat IP lagi. Sesi login tetap tersimpan.</p>' +
      '<ol class="small grid list-decimal gap-1.5 pl-5">' + platformSteps() + '</ol>';
  }

  function installDialog() {
    let dlg = document.getElementById('installDlg');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = 'installDlg';
    dlg.innerHTML = '<form method="dialog" class="dialog-form">' +
      '<div class="dialog-head"><h3>Pasang EditGateway sebagai app</h3>' +
      '<p class="muted">Buka dari ikon desktop/layar utama, tanpa mengetik alamat IP.</p></div>' +
      '<div id="installDlgBody"></div>' +
      '<div class="dialog-actions">' +
      '<button class="btn" type="button" data-copy="' + esc(location.href) + '">Salin alamat</button>' +
      '<button class="btn primary" value="close">Tutup</button>' +
      '</div></form>';
    dlg.addEventListener('click', function (event) {
      if (event.target === dlg) dlg.close();
    });
    document.body.appendChild(dlg);
    return dlg;
  }

  function showInstallHelp() {
    const dlg = installDialog();
    document.getElementById('installDlgBody').innerHTML = installBodyHtml();
    if (!dlg.open) dlg.showModal();
  }

  function refreshButtons() {
    setButtonsHidden(isStandalone());
  }

  refreshButtons();
  document.addEventListener('DOMContentLoaded', refreshButtons);

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('./sw.js').catch(function () {});
    });

    // Saat service worker versi baru mengambil alih, muat ulang sekali supaya
    // tab yang sudah terbuka tidak terus memakai aset lama. Tidak berlaku pada
    // kunjungan pertama (belum ada controller).
    const hadController = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.addEventListener('controllerchange', function () {
      if (!hadController || refreshing) return;
      refreshing = true;
      window.location.reload();
    });
  }

  window.addEventListener('beforeinstallprompt', function (event) {
    // Simpan prompt resmi; tombol tetap tampil walau event ini tidak muncul.
    event.preventDefault();
    deferred = event;
    setButtonsHidden(false);
  });

  window.addEventListener('appinstalled', function () {
    deferred = null;
    setButtonsHidden(true);
  });

  document.addEventListener('click', function (event) {
    const button = event.target.closest('[data-pwa-install]');
    if (!button) return;
    if (deferred) {
      const prompt = deferred;
      deferred = null;
      prompt.prompt();
      prompt.userChoice.finally(function () { deferred = null; });
      return;
    }
    showInstallHelp();
  });
})();
