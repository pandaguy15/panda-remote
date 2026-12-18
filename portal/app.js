// Panda Remote portal: OS detection + checksum table from /downloads/manifest.json.
// First-party, no tracking, no cookies, no third-party requests. The page works
// without JavaScript (the big button defaults to Windows).
(function () {
  "use strict";

  var LABELS = {
    windows: { title: "Download Panda Remote for Windows", sub: "Windows 10 and 11 · no install needed" },
    mac:     { title: "Download Panda Remote for Mac",     sub: "macOS 11 or newer" },
    linux:   { title: "Download Panda Remote for Linux",   sub: "64-bit · tar.gz" }
  };

  function detectOS() {
    var p = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
    var ua = navigator.userAgent || "";
    var s = (p + " " + ua).toLowerCase();
    if (/iphone|ipad|android/.test(s)) return "mobile";
    if (/mac/.test(s)) return "mac";
    if (/linux|x11|cros/.test(s)) return "linux";
    return "windows";
  }

  function hrefFor(os) {
    var a = document.querySelector('#other-links a[data-os="' + os + '"]');
    return a ? a.getAttribute("href") : null;
  }

  function highlight(os) {
    var btn = document.getElementById("primary-dl");
    if (os === "mobile") {
      document.getElementById("primary-sub").textContent =
        "Panda Remote runs on a computer — open this page on the PC you need help with.";
      return;
    }
    var href = hrefFor(os);
    if (!href || !LABELS[os]) return;
    btn.setAttribute("href", href);
    btn.setAttribute("data-os", os);
    document.getElementById("primary-label").textContent = LABELS[os].title;
    document.getElementById("primary-sub").textContent = LABELS[os].sub;
    var links = document.querySelectorAll("#other-links a");
    for (var i = 0; i < links.length; i++) {
      links[i].classList.toggle("current", links[i].getAttribute("data-os") === os);
    }
  }

  function fmtSize(n) {
    if (!n) return "";
    return n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.round(n / 1024) + " KB";
  }

  function loadManifest() {
    if (!window.fetch) return;
    fetch("/downloads/manifest.json", { cache: "no-cache" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (m) {
        if (!m || !m.files) return;
        var tbody = document.querySelector("#sum-table tbody");
        m.files.forEach(function (f) {
          var tr = document.createElement("tr");
          var td1 = document.createElement("td");
          var a = document.createElement("a");
          a.href = "/downloads/" + encodeURIComponent(f.name);
          a.textContent = f.name;
          td1.appendChild(a);
          var td2 = document.createElement("td");
          td2.textContent = fmtSize(f.size);
          var td3 = document.createElement("td");
          td3.className = "hash";
          td3.textContent = f.sha256;
          tr.appendChild(td1); tr.appendChild(td2); tr.appendChild(td3);
          tbody.appendChild(tr);
        });
        document.getElementById("sum-table").hidden = false;
        if (m.version) {
          var v = document.getElementById("version-line");
          v.textContent = "Version " + m.version + (m.published ? " · " + m.published.slice(0, 10) : "");
          v.hidden = false;
        }
        // Hide platform links that have not been published yet.
        var names = m.files.map(function (f) { return f.name; });
        var links = document.querySelectorAll("#other-links a");
        for (var i = 0; i < links.length; i++) {
          var file = decodeURIComponent(links[i].getAttribute("href").split("/").pop());
          if (names.indexOf(file) === -1) links[i].title = "Coming soon";
        }
      })
      .catch(function () { /* page still works without the manifest */ });
  }

  highlight(detectOS());
  loadManifest();
})();
