/* /help — copy an API example snippet to the clipboard.
 *
 * Falls back to selecting the code text when the Clipboard API is unavailable
 * (e.g. a non-secure http:// origin other than localhost), so the user can
 * still copy with Ctrl/Cmd+C. The snippet text includes its `#` comments —
 * copying yields a self-documenting note, not just the bare command.
 */
(function () {
  function selectContents(el) {
    try {
      var range = document.createRange();
      range.selectNodeContents(el);
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
    } catch (e) {
      /* very old browsers — the pre is also user-select:all as a fallback */
    }
  }

  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    var original = btn.textContent;

    function flash(label) {
      btn.textContent = label;
      btn.classList.add("is-copied");
      window.setTimeout(function () {
        btn.textContent = original;
        btn.classList.remove("is-copied");
      }, 1600);
    }

    btn.addEventListener("click", function () {
      var target = document.querySelector(btn.getAttribute("data-copy"));
      if (!target) return;
      var text = target.textContent;

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(
          function () {
            flash("Copied");
          },
          function () {
            selectContents(target);
            flash("Press Ctrl/Cmd+C");
          }
        );
      } else {
        selectContents(target);
        flash("Press Ctrl/Cmd+C");
      }
    });
  });
})();