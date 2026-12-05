(() => {
  const form = document.getElementById('shelf-sort');
  const select = form && form.querySelector('select[name="sort"]');
  if (select) select.addEventListener('change', () => form.requestSubmit());

  const section = document.getElementById('resultados');
  if (location.hash === '#resultados' && section && document.activeElement === document.body) {
    section.scrollIntoView();
    section.focus();
  }
})();
