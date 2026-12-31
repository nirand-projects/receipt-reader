// Corner editor: 4 handles over the photo, and a magnifier because the finger covers the corner.
// Corners are fractions of the photo: top-left, top-right, bottom-right, bottom-left of the page.
const box = document.getElementById("editor");
const img = box.querySelector("img");
const [shade, outline] = [box.querySelector("path"), box.querySelector("polygon")];
const handles = [...box.querySelectorAll(".handle")];
const loupe = box.querySelector(".loupe");
const input = document.querySelector("input[name=corners]");
const save = document.querySelector(".save .primary");
const error = document.getElementById("corner-error");
const out = +box.dataset.outside;
const ZOOM = 3; // times the size on screen

let pts = JSON.parse(box.dataset.corners);
const clamp = (v) => Math.min(1 + out, Math.max(-out, v));

function valid() { // clockwise and convex
  return pts.every((p, i) => {
    const q = pts[(i + 1) % 4], r = pts[(i + 2) % 4];
    return (q[0] - p[0]) * (r[1] - q[1]) - (q[1] - p[1]) * (r[0] - q[0]) > 1e-5;
  });
}

function draw() {
  handles.forEach((h, i) => { h.style.left = `${pts[i][0] * 100}%`; h.style.top = `${pts[i][1] * 100}%`; });
  const list = pts.map((p) => p.join(","));
  outline.setAttribute("points", list.join(" "));
  shade.setAttribute("d", `M-1,-1H2V2H-1Z M${list.join("L")}Z`);
  const ok = valid();
  box.classList.toggle("bad", !ok);
  save.disabled = !ok;
  error.hidden = ok;
  input.value = JSON.stringify(pts.map((p) => p.map((v) => +v.toFixed(5))));
}

function magnify(i) {
  const { width: w, height: h } = img.getBoundingClientRect();
  loupe.hidden = false;
  loupe.classList.toggle("right", pts[i][0] < 0.5); // on the other side than the finger
  const size = loupe.clientWidth;
  loupe.style.backgroundImage = `url("${img.src}")`;
  loupe.style.backgroundSize = `${w * ZOOM}px ${h * ZOOM}px`;
  loupe.style.backgroundPosition = `${size / 2 - pts[i][0] * w * ZOOM}px ${size / 2 - pts[i][1] * h * ZOOM}px`;
}

handles.forEach((h, i) => {
  let from = null; // the corner moves by as much as the finger does; it does not jump under it
  h.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    h.focus({ preventScroll: true });
    h.setPointerCapture(e.pointerId);
    from = { x: e.clientX, y: e.clientY, p: [...pts[i]] };
    magnify(i);
  });
  h.addEventListener("pointermove", (e) => {
    if (!from) return;
    const r = img.getBoundingClientRect();
    pts[i] = [clamp(from.p[0] + (e.clientX - from.x) / r.width), clamp(from.p[1] + (e.clientY - from.y) / r.height)];
    draw();
    magnify(i);
  });
  for (const end of ["pointerup", "pointercancel"]) h.addEventListener(end, () => { from = null; loupe.hidden = true; });
  h.addEventListener("keydown", (e) => {
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!d) return;
    e.preventDefault();
    const s = e.shiftKey ? 0.02 : 0.002;
    pts[i] = [clamp(pts[i][0] + d[0] * s), clamp(pts[i][1] + d[1] * s)];
    draw();
    magnify(i);
  });
  h.addEventListener("blur", () => { loupe.hidden = true; });
});

for (const b of document.querySelectorAll("[data-set]")) {
  b.addEventListener("click", () => { pts = JSON.parse(box.dataset[b.dataset.set]); draw(); });
}
draw();
