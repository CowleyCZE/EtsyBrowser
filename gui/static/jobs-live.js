/* V-1: globalni poller uloh - toast pri dokonceni na libovolne strance GUI. */
(function () {
  var known = null;
  var toastBox = null;

  function box() {
    if (!toastBox) {
      toastBox = document.createElement("div");
      toastBox.className = "toast-box";
      document.body.appendChild(toastBox);
    }
    return toastBox;
  }

  function toast(message, kind) {
    var el = document.createElement("a");
    el.className = "toast " + (kind === "failed" || kind === "cancelled" ? "bad" : kind === "done" ? "ok" : "warn");
    el.href = "/jobs";
    el.textContent = message;
    el.title = "Otevřít Úlohy";
    box().appendChild(el);
    setTimeout(function () { el.remove(); }, 10000);
  }

  function label(status) {
    if (status === "done") return "dokončena";
    if (status === "failed") return "selhala";
    if (status === "cancelled") return "zrušena";
    return null;
  }

  function poll() {
    fetch("/jobs/api").then(function (r) { return r.json(); }).then(function (data) {
      var current = {};
      (data.items || []).forEach(function (j) { current[j.id] = j.status; });
      if (known) {
        (data.items || []).forEach(function (j) {
          var was = known[j.id];
          var text = label(j.status);
          if (was && was !== j.status && text) {
            toast("Úloha „" + j.name + "“ " + text + (j.error ? ": " + j.error : ""), j.status);
            if (window.Notification && Notification.permission === "granted") {
              try { new Notification("EtsyBrowser", { body: "Úloha „" + j.name + "“ " + text }); } catch (e) { /* ignorovat */ }
            }
          }
        });
      }
      known = current;
    }).catch(function () { /* GUI nedostupné - zkusit znovu */ });
  }

  setInterval(poll, 3000);
  poll();
})();
