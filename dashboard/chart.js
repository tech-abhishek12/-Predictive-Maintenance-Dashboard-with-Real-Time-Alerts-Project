// A small SVG time-series line chart with crosshair, tooltip and keyboard support.

const SVG_NS = "http://www.w3.org/2000/svg";
const MARGIN = { top: 10, right: 14, bottom: 20, left: 42 };

export function element(tag, className = "", text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function svgElement(tag, attributes = {}, text = "") {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.textContent = text;
  return node;
}

function niceTicks(min, max, count) {
  const rawStep = (max - min) / count;
  const magnitude = 10 ** Math.floor(Math.log10(rawStep));
  const step = [1, 2, 5, 10].map((factor) => factor * magnitude).find((size) => size >= rawStep * 0.7);
  const ticks = [];
  for (let i = Math.ceil(min / step); i * step <= max + step * 1e-9; i += 1) ticks.push(i * step);
  return ticks;
}

export class LineChart {
  /**
   * @param {HTMLElement} container
   * @param {{title: string, height: number, format: (value: number) => string,
   *   formatTick?: (value: number) => string, formatTime: (time: number) => string,
   *   domain?: [number, number], threshold?: {value: number, label: string}}} options
   */
  constructor(container, options) {
    this.options = options;
    this.points = [];
    this.hoverIndex = null;

    const head = element("div", "chart-head");
    this.output = element("output");
    head.append(element("h3", "", options.title), this.output);
    this.plot = element("div", "chart");
    this.svg = svgElement("svg", { height: options.height, tabindex: 0, role: "img" });
    this.tooltip = element("div", "tooltip");
    this.tooltip.hidden = true;
    this.plot.append(this.svg, this.tooltip);
    container.append(head, this.plot);

    this.svg.addEventListener("pointermove", (event) => this.hoverAt(event.offsetX));
    this.svg.addEventListener("pointerleave", () => this.setHover(null));
    this.svg.addEventListener("blur", () => this.setHover(null));
    this.svg.addEventListener("keydown", (event) => this.onKey(event));
    new ResizeObserver(() => this.render()).observe(this.plot);
  }

  /** @param {{time: number, value: number | null, run: number}[]} points oldest first */
  update(points) {
    const hoveredTime = this.points[this.hoverIndex]?.time;
    this.points = points;
    const index = points.findIndex((point) => point.time === hoveredTime);
    this.hoverIndex = index < 0 ? null : index;
    this.render();
  }

  setHover(index) {
    this.hoverIndex = index;
    this.render();
  }

  hoverAt(x) {
    if (!this.points.length) return;
    const time = this.start + ((x - MARGIN.left) / this.innerWidth) * (this.end - this.start);
    const distance = (index) => Math.abs(this.points[index].time - time);
    let nearest = 0;
    for (let i = 1; i < this.points.length; i += 1) if (distance(i) < distance(nearest)) nearest = i;
    this.setHover(nearest);
  }

  onKey(event) {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step || !this.points.length) return;
    event.preventDefault();
    const last = this.points.length - 1;
    this.setHover(Math.min(last, Math.max(0, (this.hoverIndex ?? last) + step)));
  }

  render() {
    const { height, title, format, formatTime, threshold } = this.options;
    const width = this.plot.clientWidth;
    const known = this.points.filter((point) => point.value !== null);
    this.svg.replaceChildren();
    this.output.textContent = known.length ? format(known.at(-1).value) : "–";
    this.svg.setAttribute("aria-label", `${title}, latest ${this.output.textContent}`);
    this.tooltip.hidden = this.hoverIndex === null;
    if (!width || known.length < 2) return;

    this.start = this.points[0].time;
    this.end = this.points.at(-1).time;
    this.innerWidth = width - MARGIN.left - MARGIN.right;
    const innerHeight = height - MARGIN.top - MARGIN.bottom;
    const [min, max] = this.options.domain ?? paddedExtent(known);
    const x = (time) => MARGIN.left + ((time - this.start) / (this.end - this.start)) * this.innerWidth;
    const y = (value) => MARGIN.top + (1 - (value - min) / (max - min)) * innerHeight;

    this.drawAxes(x, y, niceTicks(min, max, Math.max(2, Math.round(innerHeight / 32))), width, height);
    if (threshold) {
      const level = y(threshold.value);
      this.svg.append(
        svgElement("line", { class: "threshold", x1: MARGIN.left, x2: width - MARGIN.right, y1: level, y2: level }),
        svgElement("text", { x: MARGIN.left + 4, y: level - 5 }, threshold.label),
      );
    }
    this.svg.append(svgElement("path", { class: "line", d: linePath(this.points, x, y) }));
    if (this.hoverIndex === null) {
      this.drawDot(known.at(-1), x, y);
      return;
    }

    const point = this.points[this.hoverIndex];
    const left = x(point.time);
    this.svg.append(svgElement("line", {
      class: "crosshair", x1: left, x2: left, y1: MARGIN.top, y2: height - MARGIN.bottom,
    }));
    if (point.value !== null) this.drawDot(point, x, y);
    this.tooltip.replaceChildren(
      element("strong", "", point.value === null ? "No data" : format(point.value)),
      element("span", "", formatTime(point.time)),
      ...(threshold ? [element("span", "", threshold.label)] : []),
    );
    const onRight = left < width / 2;
    this.tooltip.style.left = onRight ? `${left + 10}px` : "auto";
    this.tooltip.style.right = onRight ? "auto" : `${width - left + 10}px`;
  }

  drawDot(point, x, y) {
    this.svg.append(svgElement("circle", { class: "dot", r: 5, cx: x(point.time), cy: y(point.value) }));
  }

  drawAxes(x, y, ticks, width, height) {
    const formatTick = this.options.formatTick ?? ((value) => value.toLocaleString("en", { maximumFractionDigits: 2 }));
    for (const tick of ticks) {
      this.svg.append(
        svgElement("line", { class: "grid", x1: MARGIN.left, x2: width - MARGIN.right, y1: y(tick), y2: y(tick) }),
        svgElement("text", { x: MARGIN.left - 6, y: y(tick) + 4, "text-anchor": "end" }, formatTick(tick)),
      );
    }
    const bottom = height - MARGIN.bottom;
    this.svg.append(svgElement("line", { class: "axis", x1: MARGIN.left, x2: width - MARGIN.right, y1: bottom, y2: bottom }));
    const MIN_WIDTH_FOR_BOTH_LABELS = 180;
    const labels = [[this.end, "end"]];
    if (this.innerWidth >= MIN_WIDTH_FOR_BOTH_LABELS) labels.push([this.start, "start"]);
    for (const [time, anchor] of labels) {
      this.svg.append(svgElement("text", { x: x(time), y: height - 5, "text-anchor": anchor }, this.options.formatTime(time)));
    }
  }
}

function paddedExtent(points) {
  const values = points.map((point) => point.value);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const padding = (max - min) * 0.1 || 1;
  return [min - padding, max + padding];
}

// Single missing readings are bridged; longer gaps and repairs break the line.
function linePath(points, x, y) {
  const MAX_BRIDGED_GAP_MS = 20 * 60 * 1000;
  let path = "";
  let previous = null;
  for (const point of points) {
    if (point.value === null) continue;
    const connected = previous && previous.run === point.run && point.time - previous.time <= MAX_BRIDGED_GAP_MS;
    path += `${connected ? "L" : "M"}${x(point.time).toFixed(1)},${y(point.value).toFixed(1)}`;
    previous = point;
  }
  return path;
}
