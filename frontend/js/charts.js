// Hand-drawn inline SVG sparkline with zero external dependencies.
export function renderSparkline(container, points, width = 220, height = 44) {
  container.textContent = "";
  if (!points || points.length < 2) {
    const span = document.createElement("span");
    span.className = "muted";
    span.textContent = "No price history yet";
    container.appendChild(span);
    return;
  }

  const values = points.map((p) => Number(p.price_cents ?? p.multiplier ?? 0));
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;

  const coords = values
    .map((v, idx) => {
      const x = (idx / (values.length - 1)) * (width - 8) + 4;
      const y = height - 4 - ((v - min) / span) * (height - 8);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");

  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));

  const polyline = document.createElementNS(svgNS, "polyline");
  polyline.setAttribute("fill", "none");
  polyline.setAttribute("stroke", "#4f8cff");
  polyline.setAttribute("stroke-width", "2");
  polyline.setAttribute("points", coords);

  svg.appendChild(polyline);
  container.appendChild(svg);
}
