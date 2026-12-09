"use client";

import { useRef, useState } from "react";

import { VIZ, ChartTooltip, TooltipLine, TooltipValue, niceScale, pointerInSvg } from "@/app/chartKit";

// One small chart for the Trends page. kind: "bars" (categorical, e.g. weeks), "dots" (dated points, optional line), "line" (dated, with an optional band, baseline and smoothed overlay).
// Every drawn mark is a recorded value; bands and baselines are drawn lighter and named in the legend so they cannot be mistaken for measurements.
const W = 720;
const H = 230;
const PAD = { left: 50, right: 14, top: 14, bottom: 30 };

const FORMAT = {
  mi: (v) => `${v.toFixed(1)} mi`,
  bpm: (v) => `${Math.round(v)} bpm`,
  ms: (v) => `${Math.round(v)} ms`,
  h: (v) => `${v.toFixed(1)} h`,
  pace: (v) => `${Math.floor(Math.round(v) / 60)}:${String(Math.round(v) % 60).padStart(2, "0")} /mi`,
  days: (v) => `${Math.round(v)} d`
};
const AXIS = { ...FORMAT, mi: (v) => `${v}`, bpm: (v) => `${Math.round(v)}`, ms: (v) => `${Math.round(v)}`, h: (v) => `${v}`, pace: (v) => FORMAT.pace(v).replace(" /mi", ""), days: (v) => `${v}` };

const dayMs = (iso) => Date.parse(`${iso}T00:00:00Z`);
const short = (iso) => new Date(dayMs(iso)).toLocaleString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

export default function TrendChart({ kind, points, unit, ariaLabel, baselineLabel, bandLabel, overlayLabel, markerLabel, invert = false, zeroBased = false, valueLabel = "Value" }) {
  const ref = useRef(null);
  const [hover, setHover] = useState(null);
  const fmt = FORMAT[unit] || FORMAT.mi;
  const ax = AXIS[unit] || AXIS.mi;
  const valued = points.filter((p) => typeof p.y === "number");
  if (!valued.length) return <p className="cc-empty">Nothing recorded in this window yet.</p>;

  const all = [...valued.map((p) => p.y), ...points.map((p) => p.lo).filter((v) => typeof v === "number"), ...points.map((p) => p.hi).filter((v) => typeof v === "number"), ...points.map((p) => p.marker).filter((v) => typeof v === "number"), ...points.map((p) => p.base).filter((v) => typeof v === "number")];
  let lo = zeroBased ? 0 : Math.min(...all);
  let hi = Math.max(...all);
  if (!zeroBased) { const span = Math.max(hi - lo, 1); lo -= span * 0.08; hi += span * 0.08; }
  let yMax; let ticks;
  if (unit === "pace") {
    // Whole-minute ticks read better than "nice" second values.
    lo = Math.floor(lo / 60) * 60; yMax = Math.ceil(hi / 60) * 60;
    ticks = []; const step = (yMax - lo) > 360 ? 120 : 60;
    for (let t = lo; t <= yMax; t += step) ticks.push(t);
  } else {
    const scale = niceScale(hi - lo, 4);
    yMax = lo + scale.max;
    ticks = scale.ticks.map((t) => lo + t);
  }
  const inner = { w: W - PAD.left - PAD.right, h: H - PAD.top - PAD.bottom };
  const yRaw = (v) => (v - lo) / (yMax - lo);
  const y = (v) => PAD.top + (invert ? yRaw(v) : 1 - yRaw(v)) * inner.h;

  const t0 = kind === "bars" ? 0 : dayMs(points[0].date);
  const t1 = kind === "bars" ? points.length - 1 : dayMs(points.at(-1).date);
  const x = (p, i) => {
    if (kind === "bars") return PAD.left + ((i + 0.5) / points.length) * inner.w;
    return PAD.left + ((dayMs(p.date) - t0) / Math.max(t1 - t0, 1)) * inner.w;
  };
  const barW = Math.min(36, (inner.w / points.length) * 0.62);

  const line = (key) => {
    let d = ""; let pen = false;
    points.forEach((p, i) => {
      if (typeof p[key] !== "number") { pen = false; return; }
      d += `${pen ? "L" : "M"}${x(p, i).toFixed(1)} ${y(p[key]).toFixed(1)}`; pen = true;
    });
    return d;
  };
  const bandPath = (() => {
    const b = points.map((p, i) => ({ p, i })).filter(({ p }) => typeof p.lo === "number" && typeof p.hi === "number");
    if (b.length < 2) return "";
    return `M${b.map(({ p, i }) => `${x(p, i).toFixed(1)} ${y(p.hi).toFixed(1)}`).join("L")}L${[...b].reverse().map(({ p, i }) => `${x(p, i).toFixed(1)} ${y(p.lo).toFixed(1)}`).join("L")}Z`;
  })();

  const labelEvery = kind === "bars" ? Math.ceil(points.length / 7) : 0;
  const xLabels = kind === "bars"
    ? points.map((p, i) => ({ i, text: short(p.date) })).filter((l) => l.i % labelEvery === (points.length - 1) % labelEvery)
    : [0, 1, 2, 3].map((k) => { const iso = new Date(t0 + ((t1 - t0) * k) / 3).toISOString().slice(0, 10); return { at: PAD.left + (k / 3) * inner.w, text: short(iso) }; });

  function move(event) {
    const pt = pointerInSvg(event, ref.current, W, H);
    let best = null; let bestD = Infinity;
    points.forEach((p, i) => { if (typeof p.y !== "number") return; const d = Math.abs(x(p, i) - pt.x); if (d < bestD) { bestD = d; best = { p, i }; } });
    setHover(best ? { ...best, px: pt.px, py: pt.py, wrapperWidth: pt.wrapperWidth } : null);
  }

  return (
    <div className="tr-chart">
      <div className="chart-wrap" onMouseLeave={() => setHover(null)}>
        <svg ref={ref} className="viz-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={ariaLabel} onMouseMove={move}>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} stroke={VIZ.grid} />
              <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill={VIZ.muted}>{ax(Number(t.toFixed(2)))}</text>
            </g>
          ))}
          {bandPath ? <path d={bandPath} fill={VIZ.recoveryWash} /> : null}
          {kind === "bars" ? points.map((p, i) => typeof p.y === "number" ? (
            <rect key={p.date} x={x(p, i) - barW / 2} y={y(p.y)} width={barW} height={Math.max(PAD.top + inner.h - y(p.y), 0)} rx="3"
              fill={p.partial ? "none" : VIZ.accent} stroke={VIZ.accent} strokeWidth={p.partial ? 1.5 : 0} strokeDasharray={p.partial ? "4 3" : undefined} opacity={hover && hover.i !== i ? 0.6 : 1} />
          ) : null) : null}
          {kind === "bars" ? points.map((p, i) => typeof p.marker === "number" ? (
            <line key={`m${p.date}`} x1={x(p, i) - barW / 2 - 4} x2={x(p, i) + barW / 2 + 4} y1={y(p.marker)} y2={y(p.marker)} stroke={VIZ.ink} strokeWidth="2" />
          ) : null) : null}
          {points.some((p) => typeof p.base === "number") ? <path d={line("base")} fill="none" stroke={VIZ.muted} strokeWidth="1.5" strokeDasharray="5 4" /> : null}
          {points.some((p) => typeof p.m === "number") ? <path d={line("m")} fill="none" stroke={VIZ.recovery} strokeWidth="2.2" strokeLinejoin="round" /> : null}
          {kind === "line" ? <path d={line("y")} fill="none" stroke={VIZ.recovery} strokeOpacity="0.55" strokeWidth="1" /> : null}
          {kind !== "bars" ? points.map((p, i) => typeof p.y === "number" ? (
            <circle key={`${p.date}${i}`} cx={x(p, i)} cy={y(p.y)} r={kind === "dots" ? 3.5 : 2.4} fill={kind === "dots" ? VIZ.accent : VIZ.recovery} opacity={kind === "dots" ? 0.8 : 1} />
          ) : null) : null}
          {hover ? <circle cx={x(hover.p, hover.i)} cy={y(hover.p.y)} r="6" fill="none" stroke={VIZ.ink} strokeWidth="2" /> : null}
          {kind === "bars"
            ? xLabels.map((l) => <text key={l.i} x={PAD.left + ((l.i + 0.5) / points.length) * inner.w} y={H - 8} textAnchor="middle" fontSize="11" fill={VIZ.muted}>{l.text}</text>)
            : xLabels.map((l, k) => <text key={k} x={l.at} y={H - 8} textAnchor={k === 0 ? "start" : k === 3 ? "end" : "middle"} fontSize="11" fill={VIZ.muted}>{l.text}</text>)}
        </svg>
        {hover ? (
          <ChartTooltip px={hover.px} py={hover.py} wrapperWidth={hover.wrapperWidth}>
            <TooltipValue>{fmt(hover.p.y)}</TooltipValue>
            <TooltipLine>{kind === "bars" ? `Week of ${short(hover.p.date)}${hover.p.partial ? " (in progress)" : ""}` : short(hover.p.date)}</TooltipLine>
            {typeof hover.p.marker === "number" ? <TooltipLine>Planned {fmt(hover.p.marker)}</TooltipLine> : null}
            {typeof hover.p.m === "number" ? <TooltipLine>7-day average {fmt(hover.p.m)}</TooltipLine> : null}
            {typeof hover.p.base === "number" ? <TooltipLine>Your 28-day median {fmt(hover.p.base)}</TooltipLine> : null}
            {typeof hover.p.lo === "number" ? <TooltipLine>Garmin balanced range {Math.round(hover.p.lo)}–{Math.round(hover.p.hi)}</TooltipLine> : null}
            {hover.p.note ? <TooltipLine>{hover.p.note}</TooltipLine> : null}
          </ChartTooltip>
        ) : null}
      </div>
      <div className="tr-legend">
        <span><i className="tr-key" style={{ background: kind === "bars" || kind === "dots" ? VIZ.accent : VIZ.recovery }} /> {valueLabel}</span>
        {overlayLabel ? <span><i className="tr-key tr-key-line" style={{ background: VIZ.recovery }} /> {overlayLabel}</span> : null}
        {baselineLabel ? <span><i className="tr-key tr-key-dash" /> {baselineLabel}</span> : null}
        {bandLabel ? <span><i className="tr-key tr-key-band" /> {bandLabel}</span> : null}
        {markerLabel ? <span><i className="tr-key tr-key-marker" /> {markerLabel}</span> : null}
        {kind === "bars" && points.some((p) => p.partial) ? <span><i className="tr-key tr-key-open" /> Week in progress</span> : null}
      </div>
    </div>
  );
}
