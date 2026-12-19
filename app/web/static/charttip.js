/* Chart hover tooltips — server-rendered SVG charts carry data-tip attributes
   (bars in bar_chart_svg, hover zones in area_chart_svg). This shows the text
   in a floating box near the cursor. No dependencies, degrades to nothing. */
(function () {
  "use strict";
  var tip = null;

  function ensure() {
    if (tip) return tip;
    tip = document.createElement("div");
    tip.className = "gw-chart-tip";
    tip.setAttribute("role", "tooltip");
    tip.style.display = "none";
    document.body.appendChild(tip);
    return tip;
  }

  function hide() {
    if (tip) tip.style.display = "none";
  }

  document.addEventListener(
    "mousemove",
    function (ev) {
      var target = ev.target;
      var el = target && target.closest ? target.closest("[data-tip]") : null;
      if (!el) {
        hide();
        return;
      }
      var text = el.getAttribute("data-tip");
      if (!text) {
        hide();
        return;
      }
      var node = ensure();
      node.textContent = text;
      node.style.display = "block";
      var pad = 14;
      var rect = node.getBoundingClientRect();
      var x = ev.clientX + pad;
      var y = ev.clientY + pad;
      if (x + rect.width > window.innerWidth - 8) x = ev.clientX - rect.width - pad;
      if (y + rect.height > window.innerHeight - 8) y = ev.clientY - rect.height - pad;
      if (x < 8) x = 8;
      if (y < 8) y = 8;
      node.style.left = x + "px";
      node.style.top = y + "px";
    },
    { passive: true }
  );

  window.addEventListener("scroll", hide, { passive: true });
  window.addEventListener("blur", hide);
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") hide();
  });
})();