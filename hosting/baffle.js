"use strict";

const finishes = {
  forest: { name: "Тёмно-зелёный", alt: "Тёмно-зелёный Baffle с белыми ручками" },
  graphite: { name: "Графит", alt: "Графитовый Baffle с тёмными ручками" },
  white: { name: "Тёплый белый", alt: "Тёплый белый Baffle с тёмными ручками" }
};

const productImage = document.querySelector(".device-images");
const product = document.querySelector("#product");
const colorName = document.querySelector("#color-name");
const swatches = document.querySelectorAll(".swatch");
const dialLayer = document.querySelector(".device-dials");
const touchRanges = document.querySelectorAll(".touch-levels input");
const { boxes, frames, size: [width, height], axes, screen, keys } = baffleGeometry;

for (const button of swatches) {
  button.addEventListener("click", () => {
    const color = button.dataset.color;
    const finish = finishes[color];
    productImage.setAttribute("aria-label", finish.alt);
    colorName.textContent = finish.name;
    product.dataset.color = color;
    for (const swatch of swatches) {
      swatch.setAttribute("aria-pressed", String(swatch === button));
    }
  });
}

const names = ["Игра", "Discord", "Музыка"];
boxes.forEach(([left, top, right, bottom], index) => {
  const range = touchRanges[index];
  const readout = range.parentElement.querySelector("output");
  const dial = document.createElement("div");
  dial.className = "device-dial";
  dial.tabIndex = 0;
  dial.setAttribute("role", "slider");
  dial.setAttribute("aria-label", names[index]);
  dial.setAttribute("aria-valuemin", "0");
  dial.setAttribute("aria-valuemax", "100");
  dial.style.left = `${left * 100 / width}%`;
  dial.style.top = `${top * 100 / height}%`;
  dial.style.width = `${(right - left) * 100 / width}%`;
  dial.style.height = `${(bottom - top) * 100 / height}%`;
  dial.style.setProperty("--frames", frames);
  for (const finish of ["forest", "graphite"]) {
    const surface = document.createElement("span");
    surface.className = `dial-surface ${finish}`;
    surface.setAttribute("aria-hidden", "true");
    surface.style.backgroundImage = `url("assets/baffle-dial-${finish}-${index}.webp")`;
    dial.append(surface);
  }
  const popup = document.createElement("span");
  popup.className = "dial-pop";
  popup.setAttribute("aria-hidden", "true");
  popup.append(names[index]);
  const valueText = document.createElement("strong");
  popup.append(valueText);
  dial.append(popup);
  dialLayer.append(dial);
  let value = [62, 44, 78][index];
  const update = next => {
    value = Math.max(0, Math.min(100, next));
    const pose = Math.round(value * (frames - 1) / 100);
    dial.style.setProperty("--frame", `${pose * 100 / (frames - 1)}%`);
    const rounded = Math.round(value);
    valueText.textContent = `${rounded}%`;
    range.value = rounded;
    range.setAttribute("aria-valuetext", `${rounded}%`);
    readout.value = `${rounded}%`;
    dial.setAttribute("aria-valuenow", String(rounded));
    dial.setAttribute("aria-valuetext", `${rounded}%`);
  };
  const [[cx, cy], [px, py], [qx, qy]] = axes[index];
  const ux = px - cx, uy = py - cy, vx = qx - cx, vy = qy - cy;
  const det = ux * vy - uy * vx;
  function pointerAngle(event) {
    const stage = dialLayer.getBoundingClientRect();
    const x = (event.clientX - stage.left) * width / stage.width - cx;
    const y = (event.clientY - stage.top) * height / stage.height - cy;
    const localX = (x * vy - y * vx) / det;
    const localY = (y * ux - x * uy) / det;
    if (Math.hypot(localX, localY) < .20) return null;
    return Math.atan2(localY, localX);
  }
  let drag;
  dial.addEventListener("pointerdown", event => {
    if (event.button !== 0 || drag) return;
    event.preventDefault();
    dial.focus({ preventScroll: true });
    drag = { id: event.pointerId, angle: pointerAngle(event) };
    dial.classList.add("active");
    dial.setPointerCapture(event.pointerId);
  });
  dial.addEventListener("pointermove", event => {
    if (drag?.id !== event.pointerId) return;
    const angle = pointerAngle(event);
    if (angle !== null && drag.angle !== null) {
      const delta = angle - drag.angle;
      const sweep = Math.atan2(Math.sin(delta), Math.cos(delta));
      update(value + sweep * 100 / (1.5 * Math.PI));
    }
    drag.angle = angle;
  });
  dial.addEventListener("lostpointercapture", () => {
    drag = undefined;
    dial.classList.remove("active");
  });
  dial.addEventListener("keydown", event => {
    const rounded = Math.round(value);
    const values = {
      ArrowUp: rounded + 5, ArrowRight: rounded + 5,
      ArrowDown: rounded - 5, ArrowLeft: rounded - 5, Home: 0, End: 100
    };
    if (!Object.hasOwn(values, event.key)) return;
    event.preventDefault();
    update(values[event.key]);
  });
  range.addEventListener("input", () => update(Number(range.value)));
  update(value);
});
const toggle = document.querySelector("#screen-toggle");
const display = createBaffleScreen(toggle.querySelector("canvas"));
const status = document.querySelector("#display-status");
const [[cx, cy], [ux, uy], [vx, vy]] = screen;
const radius = Math.max(Math.hypot(ux - cx, uy - cy), Math.hypot(vx - cx, vy - cy));
toggle.style.left = `${cx * 100 / width}%`;
toggle.style.top = `${cy * 100 / height}%`;
toggle.style.width = `${2 * radius * 100 / width}%`;
const transform = [(ux - cx) / radius, (uy - cy) / radius, (cx - vx) / radius, (cy - vy) / radius];
toggle.style.transform = `translate(-50%, -50%) matrix(${transform.join(",")},0,0)`;
toggle.classList.add("ready");
function changeScreen(direction) {
  display.step(direction);
  toggle.setAttribute("aria-label", `${display.name}. Сменить заставку дисплея`);
  status.value = display.name;
}
toggle.addEventListener("click", () => changeScreen(1));

const keyLayer = document.querySelector(".device-keys");
const actions = ["Предыдущая заставка", "Пауза", "Следующая заставка"];
keys.boxes.forEach(([left, top, right, bottom], index) => {
  const touchKey = document.querySelector(`[data-device-key="${index}"]`);
  const touchIcon = touchKey.querySelector(".key-glyph");
  const key = document.createElement("button");
  key.type = "button";
  key.className = "device-key";
  key.style.left = `${left * 100 / width}%`;
  key.style.top = `${top * 100 / height}%`;
  key.style.width = `${(right - left) * 100 / width}%`;
  key.style.height = `${(bottom - top) * 100 / height}%`;
  key.style.backgroundImage = `url("assets/baffle-key-${index}.webp")`;
  key.setAttribute("aria-label", actions[index]);
  key.title = actions[index];
  const icon = document.createElement("span");
  icon.setAttribute("aria-hidden", "true");
  icon.className = `key-glyph ${["previous", "pause", "next"][index]}`;
  const [[x, y], [xx, xy], [yx, yy], [dx, dy]] = keys.signs[index];
  const unit = Math.max(Math.hypot(xx - x, xy - y), Math.hypot(yx - x, yy - y));
  const projection = [(xx - x) / unit, (xy - y) / unit, (x - yx) / unit, (y - yy) / unit];
  icon.style.left = `${(x - left) * 100 / (right - left)}%`;
  icon.style.top = `${(y - top) * 100 / (bottom - top)}%`;
  icon.style.setProperty("--pressed-x", `${(dx - left) * 100 / (right - left)}%`);
  icon.style.setProperty("--pressed-y", `${(dy - top) * 100 / (bottom - top)}%`);
  icon.style.width = `${2 * unit * 100 / (right - left)}%`;
  icon.style.transform = `translate(-50%, -50%) matrix(${projection.join(",")},0,0)`;
  key.append(icon);
  keyLayer.append(key);

  function syncPlayButton() {
    const label = display.playing ? "Пауза" : "Воспроизвести";
    for (const glyph of [icon, touchIcon]) {
      glyph.classList.toggle("pause", display.playing);
      glyph.classList.toggle("play", !display.playing);
    }
    for (const control of [key, touchKey]) control.setAttribute("aria-label", label);
    key.title = label;
  }

  function setPressed(pressed) {
    key.classList.toggle("pressed", pressed);
  }
  key.addEventListener("keydown", event => {
    if (event.key === " " || event.key === "Enter") setPressed(true);
  });
  key.addEventListener("keyup", () => setPressed(false));
  key.addEventListener("blur", () => setPressed(false));
  if (index === 1) syncPlayButton();
  function activate() {
    if (index === 1) {
      display.toggle();
      syncPlayButton();
      status.value = display.playing ? "Воспроизведение" : "Пауза";
    } else {
      changeScreen(index === 0 ? -1 : 1);
    }
  }
  key.addEventListener("click", activate);
  touchKey.addEventListener("click", activate);
});
