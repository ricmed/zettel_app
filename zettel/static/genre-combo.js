(() => {
  const fold = (value) =>
    value.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

  document.querySelectorAll(".genre-combo").forEach((root) => {
    const query = root.querySelector(".genre-combo-query");
    const options = [...root.querySelectorAll(".genre-option")];
    if (!query) return;
    query.addEventListener("input", () => {
      const needle = fold(query.value.trim());
      options.forEach((option) => {
        const text = fold(option.textContent || "");
        option.hidden = needle !== "" && !text.includes(needle);
      });
    });
  });
})();
