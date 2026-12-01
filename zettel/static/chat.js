// Copy the raw Markdown of a chat answer. The button is the only script on the page.
(function () {
  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      const text = button.getAttribute("data-copy") || "";
      const done = function () {
        button.textContent = "Copiado";
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done);
        return;
      }
      done();
    });
  });
})();
