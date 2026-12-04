"use strict";

(() => {
  const labels = { histogram: "ヒストグラム", bar: "棒グラフ", line: "折れ線", scatter: "散布図" };
  function drawChart(canvas, col, kind) {
    const ctx = canvas.getContext("2d");
    const w = canvas.width, h = canvas.height;
    const left = 122, top = 90, right = w - 42, bottom = h - 70;
    const width = right - left, height = bottom - top;
    const x = (ratio) => left + width * ratio;
    const y = (ratio) => bottom - height * ratio;
    const chart = col.chart;
    const cut = (value) => {
      const text = String(value ?? "").trim().replace(/\s+/g, " ");
      return text.length > 32 ? text.slice(0, 29) + "…" : text;
    };
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = "#17324b";
    ctx.font = "bold 28px system-ui, sans-serif";
    ctx.textAlign = "left";
    ctx.fillText(cut(col.label) + " · " + labels[kind], 36, 43, w - 72);
    ctx.font = "16px system-ui, sans-serif";
    ctx.fillStyle = "#516679";
    ctx.fillText("数値 " + col.count + " 件" + (kind !== "histogram" && chart.rows > 60 ? "（グラフは最大60点）" : ""), 36, 70);

    const horizontalBounds = kind === "line" ? chart.lineBounds : kind === "scatter" ? chart.scatterBounds :
      kind === "bar" ? [chart.bars[0].label, chart.bars.at(-1).label] : [col.min, col.max];
    const xTitle = kind === "line" ? chart.lineLabel : kind === "scatter" ? chart.scatterLabel :
      kind === "bar" ? "行・カテゴリ" : "値";
    const verticalBounds = kind === "bar" ? chart.barBounds : kind === "histogram" ?
      ["0", String(Math.max(...col.bins, 1))] : [col.min, col.max];
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#d8e3eb";
    for (let i = 0; i <= 4; i++) {
      ctx.beginPath(); ctx.moveTo(left, y(i / 4)); ctx.lineTo(right, y(i / 4)); ctx.stroke();
    }
    ctx.strokeStyle = "#7891a5";
    ctx.beginPath(); ctx.moveTo(left, top); ctx.lineTo(left, bottom); ctx.lineTo(right, bottom); ctx.stroke();
    ctx.textAlign = "right";
    ctx.fillText(cut(verticalBounds[0]), left - 10, bottom + 5, left - 22);
    ctx.fillText(cut(verticalBounds[1]), left - 10, top + 5, left - 22);
    ctx.textAlign = "left";
    ctx.fillText(cut(horizontalBounds[0]), left, bottom + 23, width / 2 - 8);
    ctx.textAlign = "right";
    ctx.fillText(cut(horizontalBounds[1]), right, bottom + 23, width / 2 - 8);
    ctx.textAlign = "center";
    ctx.fillText(cut(xTitle), (left + right) / 2, h - 16, width - 20);
    ctx.fillStyle = "#1375d7";
    ctx.strokeStyle = "#1375d7";

    if (kind === "histogram") {
      const max = Math.max(...col.bins, 1);
      const slot = width / col.bins.length;
      col.bins.forEach((count, i) => {
        const barHeight = height * count / max;
        const dx = left + i * slot + 2;
        ctx.fillRect(dx, bottom - barHeight, Math.max(1, slot - 4), barHeight);
        if (count && col.bins.length <= 12) {
          ctx.fillStyle = barHeight > 26 ? "#fff" : "#17324b";
          ctx.fillText(String(count), dx + (slot - 4) / 2, bottom - barHeight + (barHeight > 26 ? 20 : -5));
          ctx.fillStyle = "#1375d7";
        }
      });
    } else if (kind === "bar") {
      const source = chart.bars;
      const slot = width / source.length, baseline = y(chart.barBaseline);
      ctx.beginPath(); ctx.moveTo(left, baseline); ctx.lineTo(right, baseline); ctx.stroke();
      source.forEach((point, i) => {
        const endpoint = y(point.barY);
        ctx.fillRect(left + (i + 0.12) * slot, Math.min(baseline, endpoint), 0.76 * slot,
          Math.max(1, Math.abs(baseline - endpoint)));
        if (source.length <= 10) {
          ctx.font = "12px system-ui, sans-serif";
          ctx.fillStyle = "#516679";
          if (i > 0 && i < source.length - 1) ctx.fillText(cut(point.label), left + (i + 0.5) * slot, bottom + 42, slot - 4);
          ctx.fillStyle = "#1375d7";
        }
      });
    } else {
      const source = chart[kind];
      if (kind === "line" && source.length > 1) {
        ctx.lineWidth = 3;
        ctx.beginPath();
        source.forEach((point, i) => i ? ctx.lineTo(x(point.x), y(point.y)) : ctx.moveTo(x(point.x), y(point.y)));
        ctx.stroke();
      }
      for (const point of source) {
        ctx.beginPath();
        ctx.arc(x(point.x), y(point.y), kind === "scatter" ? 4.5 : 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    canvas.setAttribute("aria-label", labels[kind] + "：" + col.label + "、最小 " + col.min + "、最大 " + col.max);
  }
  globalThis.clipitStatsChart = { labels, drawChart };
})();
