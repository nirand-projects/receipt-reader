// Review form. Saving is done by htmx on every change; this file only handles what the browser must do at once.
const form = document.getElementById("review");
const field = (name) => form.elements[name];
const number = (el) => { const v = parseFloat((el?.value || "").replace(/[,\s]/g, "")); return Number.isFinite(v) ? v : null; };

// which choices and tick boxes are visible (see "review form" in ui.css)
function show() {
  form.dataset.discount = number(field("discount")) ? field("discount_mode").value || "ask" : "no";
  form.dataset.vat = number(field("vat")) && field("vat_mode").value === "added" ? field("vat_apply").value : "no";
}

// quantity, price or discount of an item changed: work out its amount. Before htmx sends the form, hence `capture`.
form.addEventListener("change", (e) => {
  const m = /^(l-.+-)(qty|unit_price|discount)$/.exec(e.target.name || "");
  if (m) {
    const [q, p, d] = ["qty", "unit_price", "discount"].map((n) => number(field(m[1] + n)));
    if (q !== null && p !== null) field(m[1] + "net").value = (Math.round(q * p * 100) / 100 - Math.abs(d || 0)).toFixed(2);
  }
  show();
}, { capture: true });
form.addEventListener("input", show);
show();

// a failed save must not go unnoticed
for (const name of ["htmx:sendError", "htmx:responseError"]) {
  document.body.addEventListener(name, () => {
    let p = document.getElementById("save-error");
    if (!p) {
      p = Object.assign(document.createElement("p"), { id: "save-error", className: "flash error" });
      document.getElementById("summary").prepend(p);
    }
    p.textContent = "The last change was not saved. Check the connection and change it again.";
    p.scrollIntoView({ block: "center" });
  });
}

// item names wrap instead of being cut off
const grow = (t) => { t.style.height = "auto"; t.style.height = `${t.scrollHeight + 2}px`; };
for (const t of form.querySelectorAll(".line textarea")) {
  grow(t);
  t.addEventListener("input", () => grow(t));
  t.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); t.blur(); } });
}
document.fonts?.ready.then(() => form.querySelectorAll(".line textarea").forEach(grow));

// photo: tap to zoom in at that place, tap again to zoom out
const scroll = document.querySelector(".viewer .scroll");
scroll?.addEventListener("click", (e) => {
  if (e.target.tagName !== "IMG") return;
  const r = e.target.getBoundingClientRect();
  const [x, y] = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
  const zoomed = scroll.classList.toggle("zoom");
  const b = scroll.getBoundingClientRect(), n = e.target;
  scroll.scrollLeft = zoomed ? n.offsetLeft + x * n.offsetWidth - b.width / 2 : 0;
  scroll.scrollTop = n.offsetTop + y * n.offsetHeight - b.height / 2;
});
