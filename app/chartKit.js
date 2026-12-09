"use client";

// Shared pieces for the dashboard charts. Colors are CSS variables from design.css, so charts follow the active theme.
export const VIZ = {
  accent: "var(--run)",
  accentHover: "color-mix(in srgb, var(--run) 80%, var(--ink))",
  accentWash: "color-mix(in srgb, var(--run) 18%, transparent)",
  heartRate: "var(--hr)",
  // Run is the run color, recovery is a calm cyan-blue, heart rate is rose. All are CSS tokens so every theme (Night first) restyles the charts.
  recovery: "var(--recovery)",
  recoveryHover: "color-mix(in srgb, var(--recovery) 80%, var(--ink))",
  recoveryWash: "color-mix(in srgb, var(--recovery) 16%, transparent)",
  surface: "var(--surface)",
  grid: "var(--grid)",
  baseline: "var(--line-strong)",
  ink: "var(--ink)",
  muted: "var(--ink-3)"
};

// Round a maximum up to a clean axis bound and return the tick values.
export function niceScale(maxValue, targetTicks = 4) {
  const safe = Math.max(maxValue, 1);
  const rough = safe / targetTicks;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const residual = rough / magnitude;
  const factor = residual <= 1 ? 1 : residual <= 2 ? 2 : residual <= 5 ? 5 : 10;
  const step = factor * magnitude;
  const max = Math.ceil(safe / step) * step;
  const ticks = [];
  for (let value = 0; value <= max + 1e-9; value += step) {
    ticks.push(Number(value.toFixed(6)));
  }
  return { max, ticks };
}

// Pointer position in both SVG viewBox units and wrapper pixels. The wrapper
// holds only the svg, so the svg rect is the wrapper rect.
export function pointerInSvg(event, svgElement, width, height) {
  const rect = svgElement.getBoundingClientRect();
  const px = event.clientX - rect.left;
  const py = event.clientY - rect.top;
  return {
    x: (px / rect.width) * width,
    y: (py / rect.height) * height,
    px,
    py,
    wrapperWidth: rect.width
  };
}

export function ChartTooltip({ px, py, wrapperWidth, children }) {
  const half = 96;
  const left = Math.min(Math.max(px, half), Math.max(wrapperWidth - half, half));
  return (
    <div className="chart-tooltip" role="status" style={{ left, top: py }}>
      {children}
    </div>
  );
}

export function TooltipValue({ children }) {
  return <div className="chart-tooltip-value">{children}</div>;
}

export function TooltipLine({ children }) {
  return <div className="chart-tooltip-line">{children}</div>;
}
