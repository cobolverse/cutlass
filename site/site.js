// cutlass site: tabs, the "only what cutlass added" switch, copy buttons. Works without it, too.
document.querySelectorAll(".tabs").forEach((tabs) => {
  const fig = tabs.closest("figure");
  tabs.querySelectorAll("button").forEach((b) => {
    b.addEventListener("click", () => {
      tabs.querySelectorAll("button").forEach((x) => x.setAttribute("aria-selected", x === b));
      fig.querySelectorAll(".tabpanel").forEach((p) => { p.hidden = p.dataset.panel !== b.dataset.tab; });
    });
  });
});

const only = document.getElementById("only-gen");
if (only) only.addEventListener("change", () => only.closest(".merged").classList.toggle("only-gen", only.checked));

document.querySelectorAll(".copy").forEach((b) => {
  b.addEventListener("click", async () => {
    const text = b.parentElement.querySelector("code").textContent;
    try {
      await navigator.clipboard.writeText(text);
      b.textContent = "copied";
    } catch {
      b.textContent = "select it";
    }
    setTimeout(() => { b.textContent = "copy"; }, 1500);
  });
});
