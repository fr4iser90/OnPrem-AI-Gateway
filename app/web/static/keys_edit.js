/** Keys table: Edit / Access expand under the row (one at a time), like Users grants. */
(function () {
  var table = document.querySelector(".keys-table");
  if (!table) return;

  var openKey = null;
  var openMode = null;
  var loading = false;

  function collapse() {
    var row = table.querySelector(".key-expand-row");
    if (row) row.remove();
    table
      .querySelectorAll("[data-key-edit].is-active, [data-key-access].is-active")
      .forEach(function (btn) {
        btn.classList.remove("is-active");
      });
    openKey = null;
    openMode = null;
    if (history.replaceState) history.replaceState(null, "", "/keys");
  }

  function partialUrl(keyId, mode) {
    return "/keys/" + keyId + (mode === "access" ? "/access" : "/partial");
  }

  function expand(keyId, mode) {
    if (!keyId || loading) return;
    mode = mode === "access" ? "access" : "edit";
    if (String(openKey) === String(keyId) && openMode === mode) {
      collapse();
      return;
    }
    var keyRow = document.getElementById("key-row-" + keyId);
    if (!keyRow) return;

    loading = true;
    fetch(partialUrl(keyId, mode), {
      credentials: "same-origin",
      headers: { Accept: "text/html" },
    })
      .then(function (res) {
        if (!res.ok) throw new Error("key partial " + res.status);
        return res.text();
      })
      .then(function (html) {
        var wrap = document.createElement("tbody");
        wrap.innerHTML = String(html).trim();
        var expandRow = wrap.querySelector("tr") || wrap.firstElementChild;
        if (!expandRow) throw new Error("empty key partial");
        var old = table.querySelector(".key-expand-row");
        if (old) old.remove();
        table
          .querySelectorAll("[data-key-edit].is-active, [data-key-access].is-active")
          .forEach(function (btn) {
            btn.classList.remove("is-active");
          });
        keyRow.after(expandRow);
        var btn = keyRow.querySelector(
          mode === "access" ? "[data-key-access]" : "[data-key-edit]"
        );
        if (btn) btn.classList.add("is-active");
        openKey = keyId;
        openMode = mode;
        if (mode === "edit" && window.initModelPickers) {
          window.initModelPickers(expandRow);
        }
        if (expandRow.scrollIntoView) {
          expandRow.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        if (history.replaceState) {
          history.replaceState(null, "", "/keys?" + mode + "=" + keyId);
        }
      })
      .catch(function () {
        collapse();
      })
      .finally(function () {
        loading = false;
      });
  }

  table.addEventListener("click", function (ev) {
    var collapseBtn = ev.target.closest("[data-key-collapse]");
    if (collapseBtn) {
      ev.preventDefault();
      collapse();
      return;
    }
    if (ev.target.closest(".key-expand-row")) return;
    var accessLink = ev.target.closest("[data-key-access]");
    if (accessLink && table.contains(accessLink)) {
      ev.preventDefault();
      expand(accessLink.getAttribute("data-key-access"), "access");
      return;
    }
    var link = ev.target.closest("[data-key-edit]");
    if (!link || !table.contains(link)) return;
    ev.preventDefault();
    expand(link.getAttribute("data-key-edit"), "edit");
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && openKey != null) collapse();
  });

  var params = new URLSearchParams(window.location.search);
  var initialAccess = params.get("access");
  var initialEdit = params.get("edit");
  if (initialAccess) expand(initialAccess, "access");
  else if (initialEdit) expand(initialEdit, "edit");
})();