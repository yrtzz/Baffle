"use strict";

// All display artwork is drawn locally. The demo uses no media requests or audio.
function createBaffleScreen(canvas) {
  const ctx = canvas.getContext("2d");
  const size = canvas.width;
  const half = size / 2;
  const scenes = [
    { name: "Винил", draw: vinyl },
    { name: "Ночной пиксельный пейзаж", draw: pixelNight },
    { name: "Световые волны", draw: waves }
  ];
  const stars = Array.from({ length: 36 }, (_, i) => ({
    x: (i * 137.507) % 348 + 6,
    y: (i * i * 17.47 + i * 8.9) % 210 + 8,
    size: i % 7 === 0 ? 5 : 3
  }));
  let selected = 0;
  let playing = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  let elapsed = 0;
  let previous = null;
  let requested = 0;
  let visible = true;

  function disk(radius, fill) {
    ctx.beginPath();
    ctx.arc(0, 0, radius, 0, Math.PI * 2);
    ctx.fillStyle = fill;
    ctx.fill();
  }

  function vinyl(t) {
    const backdrop = ctx.createLinearGradient(0, 0, size, size);
    backdrop.addColorStop(0, "#132725");
    backdrop.addColorStop(1, "#091318");
    ctx.fillStyle = backdrop;
    ctx.fillRect(0, 0, size, size);
    ctx.save();
    ctx.translate(half, half);
    ctx.rotate(t * .66);
    disk(166, "#111a1d");
    for (let r = 59; r < 166; r += 4.3) {
      ctx.strokeStyle = r % 3 < 1 ? "#536765" : "#303d3f";
      ctx.lineWidth = .9;
      ctx.beginPath();
      ctx.arc(0, 0, r, 0, Math.PI * 2);
      ctx.stroke();
    }
    for (const [r, a, b, color] of [
      [152, -2.52, -.65, "#e1ab55"],
      [135, -.4, 1.37, "#83c5a7"],
      [118, 1.67, 3.72, "#347e83"]
    ]) {
      ctx.beginPath();
      ctx.arc(0, 0, r, a, b);
      ctx.strokeStyle = color;
      ctx.lineWidth = 11;
      ctx.stroke();
    }
    disk(57, "#edac59");
    ctx.fillStyle = "#172726";
    ctx.font = "700 16px system-ui";
    ctx.textAlign = "center";
    ctx.fillText("BAFFLE", 0, -14);
    ctx.font = "8px system-ui";
    ctx.fillText("SIDE A", 0, 22);
    disk(5.6, "#142023");
    ctx.restore();
  }

  function pixelNight(t) {
    ctx.fillStyle = "#171833";
    ctx.fillRect(0, 0, size, size);
    ctx.fillStyle = "#241e42";
    ctx.fillRect(0, 137, size, 97);
    for (const [i, star] of stars.entries()) {
      const sparkle = Math.sin(t * 2 + i * 3.4);
      ctx.globalAlpha = .38 + (sparkle + 1) * .28;
      ctx.fillStyle = i % 4 === 0 ? "#e9a383" : "#d9e6dd";
      ctx.fillRect(Math.floor(star.x / 3) * 3, star.y, star.size, star.size);
    }
    ctx.globalAlpha = 1;
    const moonY = 111 + Math.round(Math.sin(t * .45) * 5);
    const glow = ctx.createRadialGradient(180, moonY, 22, 180, moonY, 74);
    glow.addColorStop(0, "#e7a27455");
    glow.addColorStop(1, "#e7a27400");
    ctx.fillStyle = glow;
    ctx.fillRect(106, moonY - 74, 148, 148);
    ctx.fillStyle = "#ffd089";
    for (let y = -34; y <= 34; y += 5) {
      const r = Math.sqrt(36 ** 2 - y ** 2);
      ctx.fillRect(180 - Math.round(r / 5) * 5, moonY + y, Math.round(r / 5) * 10, 5);
    }
    for (const [offset, y, speed] of [[170, 97, 23], [58, 119, 35], [350, 59, 16]]) {
      const x = Math.floor(((offset + t * speed) % 470 - 98) / 3) * 3;
      ctx.fillStyle = "#635881";
      ctx.fillRect(x + 18, y, 51, 6);
      ctx.fillRect(x, y + 6, 90, 6);
      ctx.fillStyle = "#817093";
      ctx.fillRect(x + 30, y, 27, 3);
      ctx.fillRect(x + 9, y + 6, 18, 3);
    }
    const comet = (t + .2) % 5.1;
    if (comet < 1.25) {
      const x = 74 + comet * 102;
      const y = 27 + comet * 31;
      ctx.globalAlpha = Math.min(1, (1.25 - comet) * 3);
      for (let i = 0; i < 8; i++) {
        ctx.fillStyle = i > 2 ? "#ab8296" : "#ffe0a8";
        ctx.fillRect(Math.round(x - i * 4), Math.round(y - i * 1.25), 5 - Math.floor(i / 3), 3);
      }
      ctx.globalAlpha = 1;
    }
    const peaks = [[14, 237], [85, 144], [122, 205], [172, 164], [217, 241], [266, 155], [345, 231]];
    function ridge(color, shift) {
      ctx.fillStyle = color;
      for (let x = 0; x < size; x += 6) {
        let y = 300;
        for (let i = 0; i < peaks.length - 1; i++) {
          const [x1, y1] = peaks[i];
          const [x2, y2] = peaks[i + 1];
          if (x >= x1 && x <= x2) y = y1 + (y2 - y1) * (x - x1) / (x2 - x1);
        }
        const top = Math.floor((y + shift + Math.sin(x * .026) * shift * .35) / 6) * 6;
        ctx.fillRect(x, top, 6, size - top);
      }
    }
    ridge("#515276", 0);
    ridge("#314c68", 39);
    ridge("#184c55", 75);
    ctx.fillStyle = "#205b62";
    ctx.fillRect(0, 287, size, 73);
    for (let i = 0; i < 12; i++) {
      const x = 178 + Math.sin(t * 2.2 + i * .71) * (7 + i * 2);
      const w = 11 + i * 4 + (Math.sin(t * 3 - i) + 1) * 7;
      ctx.fillStyle = i % 3 === 0 ? "#e0ac83" : "#62a794";
      ctx.fillRect(Math.floor(x - w / 2), 291 + i * 5, Math.floor(w), 3);
    }
    ctx.fillStyle = "#152d3c";
    for (const [x, foot, h] of [[44, 311, 46], [76, 305, 34], [289, 318, 47], [325, 305, 62]]) {
      ctx.fillRect(x - 2, foot - h, 4, h);
      for (let y = 6; y < h - 6; y += 6) {
        const spread = Math.floor(y * .38);
        ctx.fillRect(x - spread, foot - h + y, spread * 2 + 1, 7);
      }
    }
  }

  function waves(t) {
    const backdrop = ctx.createLinearGradient(0, 0, size, size);
    backdrop.addColorStop(0, "#0e1f33");
    backdrop.addColorStop(1, "#10352e");
    ctx.fillStyle = backdrop;
    ctx.fillRect(0, 0, size, size);
    for (let i = 0; i < 26; i++) {
      const grad = ctx.createLinearGradient(0, 0, size, size);
      grad.addColorStop(0, "#3c6294");
      grad.addColorStop(.47, i < 12 ? "#77d3a0" : "#b5dc95");
      grad.addColorStop(1, "#eab175");
      ctx.strokeStyle = grad;
      ctx.globalAlpha = .28 + i * .023;
      ctx.lineWidth = 1.1 + i * .041;
      ctx.beginPath();
      for (let x = -6; x <= size + 6; x += 4) {
        const y = 78 + i * 8.2
          + Math.sin(x * .016 + i * .21 + t * 1.15) * (28 + i * .43)
          + Math.sin(x * .031 - i * .14 - t * .72) * 12;
        if (x === -6) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }

  function draw() {
    scenes[selected].draw(elapsed);
  }

  function tick(now) {
    if (previous !== null) elapsed += Math.min((now - previous) / 1000, .05);
    previous = now;
    draw();
    requested = playing ? requestAnimationFrame(tick) : 0;
  }

  function start() {
    if (playing && visible && !requested && !document.hidden) requested = requestAnimationFrame(tick);
  }

  function stop() {
    cancelAnimationFrame(requested);
    requested = 0;
    previous = null;
  }

  document.addEventListener("visibilitychange", () => document.hidden ? stop() : start());
  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      if (visible) start();
      else stop();
    });
    observer.observe(canvas);
  }
  draw();
  start();
  return {
    get name() { return scenes[selected].name; },
    get playing() { return playing; },
    step(direction) {
      selected = (selected + direction + scenes.length) % scenes.length;
      elapsed = 0;
      draw();
    },
    toggle() {
      playing = !playing;
      if (playing) start();
      else stop();
    }
  };
}
