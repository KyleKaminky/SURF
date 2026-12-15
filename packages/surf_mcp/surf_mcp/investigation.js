// Fragment links still open the evidence when scripts are disabled.
(() => {
  const ranks = [...document.querySelectorAll(".rank")];
  const links = document.querySelectorAll(".rank, .peak");
  const panels = document.querySelectorAll("article");
  const first = ranks[document.querySelector(".ranks").dataset.first] || ranks[0];

  function select(hash) {
    for (const link of links) {
      link.setAttribute("aria-current", String(link.hash === hash));
    }
    for (const panel of panels) panel.hidden = "#" + panel.id !== hash;
    const selected = document.getElementById("selected");
    if (selected) selected.textContent = document.querySelector('.peak[aria-current="true"]').title;
    const current = ranks.find(link => link.hash === hash);
    const list = current.parentElement;
    const top = current.offsetTop;
    if (top < list.scrollTop || top + current.offsetHeight > list.scrollTop + list.clientHeight) {
      list.scrollTop = top - (list.clientHeight - current.offsetHeight) / 2;
    }
  }

  for (const link of links) {
    link.addEventListener("click", event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      select(link.hash);
    });
  }
  ranks.forEach((link, index) => {
    link.addEventListener("keydown", event => {
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
      event.preventDefault();
      const next = ranks[index + (event.key === "ArrowUp" ? -1 : 1)];
      if (next) {
        select(next.hash);
        next.focus();
      }
    });
  });
  const openFragment = () => select((ranks.find(a => a.hash === location.hash) || first).hash);
  openFragment();
  window.addEventListener("hashchange", openFragment);
})();
