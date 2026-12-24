// A picture of a sheet to read from: it zooms and moves like a map.
//
//   import { sheetView } from "../sheetview.js";
//   const view = sheetView(document.getElementById("w-picture"));   // an element holding one <img>
//
// The wheel zooms at the pointer, dragging moves it, a double click zooms in and back out, and two fingers pinch on a
// touch screen. With the picture focused: + and - zoom, the arrow keys move, 0 shows the whole sheet, W fits its width,
// R turns it. The picture is never dragged out of the page as an image: dragging it only moves it.
//
// view.zoomBy(factor), view.whole(), view.width(), view.turn(), view.turns(), view.place() -> {x, y, zoom},
// view.go(place), view.onchange = fn(view, own). A place is where the middle of the frame is on the sheet (0 to 1
// across and down) and how far in it is zoomed, counted from "fits the width" = 1, so it means the same on a sheet of
// another size. `own` is true when the move was made by hand, false when it was view.go()'s or the window's.

const MAX_ZOOM = 8;          // times the picture's own pixels
const STEP = 1.35;           // one press of + or -
const KEY_MOVE = 80;         // pixels an arrow key moves it

export function sheetView(frame, { turned = 0 } = {}) {
  const img = frame.querySelector("img");
  const view = { onchange: null };
  let scale = 1, tx = 0, ty = 0, turns = ((turned % 4) + 4) % 4, ready = false, fitted = "width";

  const size = () => {                         // the sheet's width and height as it is turned
    const w = img.naturalWidth || 1, h = img.naturalHeight || 1;
    return turns % 2 ? [h, w] : [w, h];
  };
  const box = () => [frame.clientWidth || 1, frame.clientHeight || 1];
  const widthScale = () => box()[0] / size()[0];
  const wholeScale = () => Math.min(box()[0] / size()[0], box()[1] / size()[1]);
  const limits = () => [Math.min(wholeScale(), widthScale()) * 0.6, Math.max(MAX_ZOOM, widthScale() * 2)];

  function draw(smooth, own = true) {
    const [w, h] = size(), [bw, bh] = box();
    // A sheet smaller than the frame sits in its middle; a larger one cannot be pushed out of sight
    tx = w * scale <= bw ? (bw - w * scale) / 2 : Math.min(0, Math.max(bw - w * scale, tx));
    ty = h * scale <= bh ? Math.max(0, Math.min((bh - h * scale) / 2, 24)) : Math.min(0, Math.max(bh - h * scale, ty));
    frame.classList.toggle("is-moving", Boolean(smooth));
    img.style.transform = `translate(${tx}px, ${ty}px) scale(${scale}) translate(${w / 2}px, ${h / 2}px) rotate(${turns * 90}deg) `
      + `translate(${-(img.naturalWidth || 1) / 2}px, ${-(img.naturalHeight || 1) / 2}px)`;
    frame.dataset.zoom = String(Math.round((scale / widthScale()) * 100));
    if (view.onchange) view.onchange(view, own);
  }

  function zoomAt(factor, px, py, smooth) {
    const [low, high] = limits();
    const next = Math.min(high, Math.max(low, scale * factor));
    const [bw, bh] = box();
    const x = px === undefined ? bw / 2 : px, y = py === undefined ? bh / 2 : py;
    tx = x - ((x - tx) / scale) * next;
    ty = y - ((y - ty) / scale) * next;
    scale = next;
    fitted = "";
    draw(smooth);
  }

  view.zoomBy = (factor) => zoomAt(factor, undefined, undefined, true);
  view.whole = () => { scale = wholeScale(); tx = 0; ty = 0; fitted = "whole"; draw(true); };
  view.width = () => { scale = widthScale(); tx = 0; ty = 0; fitted = "width"; draw(true); };
  view.turn = () => { turns = (turns + 1) % 4; if (fitted === "whole") view.whole(); else view.width(); };
  view.turns = () => turns;
  view.place = () => {
    const [w, h] = size(), [bw, bh] = box();
    return { x: (bw / 2 - tx) / scale / w, y: (bh / 2 - ty) / scale / h, zoom: scale / widthScale() };
  };
  view.go = (place) => {
    if (!place || !ready) return;
    const [w, h] = size(), [bw, bh] = box(), [low, high] = limits();
    scale = Math.min(high, Math.max(low, (Number(place.zoom) || 1) * widthScale()));
    tx = bw / 2 - Number(place.x) * w * scale;
    ty = bh / 2 - Number(place.y) * h * scale;
    fitted = "";
    draw(true, false);
  };

  // The wheel zooms where the pointer is. A pinch on a trackpad arrives as a wheel with Ctrl held, in finer steps.
  frame.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = frame.getBoundingClientRect();
    const unit = e.deltaMode === 1 ? 33 : 1;       // a wheel that counts in lines, not pixels
    zoomAt(Math.exp(-e.deltaY * unit * (e.ctrlKey ? 0.01 : 0.0018)), e.clientX - r.left, e.clientY - r.top, false);
  }, { passive: false });

  // Dragging moves it; two fingers pinch
  const fingers = new Map();
  let pinch = 0;
  frame.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    frame.setPointerCapture(e.pointerId);
    fingers.set(e.pointerId, [e.clientX, e.clientY]);
    pinch = 0;
    frame.classList.add("is-dragging");
  });
  frame.addEventListener("pointermove", (e) => {
    const was = fingers.get(e.pointerId);
    if (!was) return;
    fingers.set(e.pointerId, [e.clientX, e.clientY]);
    if (fingers.size === 1) {
      tx += e.clientX - was[0];
      ty += e.clientY - was[1];
      fitted = "";
      draw(false);
    } else if (fingers.size === 2) {
      const [a, b] = [...fingers.values()];
      const apart = Math.hypot(a[0] - b[0], a[1] - b[1]), r = frame.getBoundingClientRect();
      if (pinch) zoomAt(apart / pinch, (a[0] + b[0]) / 2 - r.left, (a[1] + b[1]) / 2 - r.top, false);
      pinch = apart;
    }
  });
  const letGo = (e) => {
    fingers.delete(e.pointerId);
    pinch = 0;
    if (!fingers.size) frame.classList.remove("is-dragging");
  };
  frame.addEventListener("pointerup", letGo);
  frame.addEventListener("pointercancel", letGo);
  frame.addEventListener("dragstart", (e) => e.preventDefault());      // the picture is moved, never dragged away as an image
  frame.addEventListener("mousedown", (e) => {                         // and moving it leaves the cursor in the box being typed in
    const at = document.activeElement;
    if (at && at !== frame && at.matches("input, textarea, select")) e.preventDefault();
  });

  frame.addEventListener("dblclick", (e) => {
    const r = frame.getBoundingClientRect();
    if (scale < widthScale() * 1.6) zoomAt((widthScale() * 2.5) / scale, e.clientX - r.left, e.clientY - r.top, true);
    else view.width();
  });

  frame.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.altKey || e.metaKey) return;
    const moves = { ArrowLeft: [KEY_MOVE, 0], ArrowRight: [-KEY_MOVE, 0], ArrowUp: [0, KEY_MOVE], ArrowDown: [0, -KEY_MOVE] };
    if (moves[e.key]) { tx += moves[e.key][0]; ty += moves[e.key][1]; fitted = ""; draw(true); }
    else if (e.key === "+" || e.key === "=") view.zoomBy(STEP);
    else if (e.key === "-" || e.key === "_") view.zoomBy(1 / STEP);
    else if (e.key === "0") view.whole();
    else if (e.key === "w" || e.key === "W") view.width();
    else if (e.key === "r" || e.key === "R") view.turn();
    else return;
    e.preventDefault();
  });

  // The frame changes size with the window: a sheet that was fitted stays fitted, another keeps its middle where it was
  let lastBox = box();
  new ResizeObserver(() => {
    if (!ready) return;
    const [bw, bh] = box();
    if (bw === lastBox[0] && bh === lastBox[1]) return;
    if (fitted === "whole") { scale = wholeScale(); tx = 0; ty = 0; }
    else if (fitted === "width") { scale = widthScale(); tx = 0; ty = 0; }
    else { tx += (bw - lastBox[0]) / 2; ty += (bh - lastBox[1]) / 2; }
    lastBox = [bw, bh];
    draw(false, false);
  }).observe(frame);

  const start = () => { ready = true; lastBox = box(); scale = widthScale(); tx = 0; ty = 0; fitted = "width"; draw(false, false); frame.classList.add("is-ready"); };
  if (img.complete && img.naturalWidth) start();
  else img.addEventListener("load", start, { once: true });
  return view;
}
