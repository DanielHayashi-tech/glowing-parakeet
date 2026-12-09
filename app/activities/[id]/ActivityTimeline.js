"use client";

import { useRef, useState } from "react";

import { VIZ, ChartTooltip, TooltipLine, TooltipValue, niceScale, pointerInSvg } from "@/app/chartKit";

// Heart rate and pace across the recorded samples, with lap boundaries. Every plotted point is a recorded sample; nothing is smoothed, filled or invented.
// Gaps (no HR, or standing still) are left as gaps.
const W = 760;
const PAD = { left: 48, right: 14, top: 10, bottom: 26 };
const PANEL = 120;
const GAP = 22;

function clock(seconds) {
  const t = Math.round(seconds);
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}
const paceText = (mps) => { const t = Math.round(1609.344 / mps); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`; };

export default function ActivityTimeline({ points, laps, showPace = true }) {
  const svgRef = useRef(null);
  const [hover, setHover] = useState(null);
  const usable = points.filter((p) => typeof p.t === "number");
  if (usable.length < 5) return null;
  const maxT = usable[usable.length - 1].t || 1;
  const hrs = usable.filter((p) => p.hr > 30).map((p) => p.hr);
  const speeds = usable.filter((p) => p.v > 0.8).map((p) => p.v);
  const hasHr = hrs.length > 5;
  const hasPace = showPace && speeds.length > 5;
  if (!hasHr && !hasPace) return null;

  const panels = [];
  if (hasHr) panels.push("hr");
  if (hasPace) panels.push("pace");
  const height = PAD.top + panels.length * PANEL + (panels.length - 1) * GAP + PAD.bottom;
  const x = (t) => PAD.left + (t / maxT) * (W - PAD.left - PAD.right);

  const hrMin = hasHr ? Math.floor(Math.min(...hrs) / 10) * 10 : 0;
  const hrMax = hasHr ? Math.ceil(Math.max(...hrs) / 10) * 10 : 1;
  // Pace axis: clip to the 2nd-98th percentile of recorded speeds so one spike cannot flatten the chart; clipped points are drawn at the edge.
  const sorted = [...speeds].sort((a, b) => a - b);
  const vLo = hasPace ? sorted[Math.floor(sorted.length * 0.02)] : 1;
  const vHi = hasPace ? sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.98))] : 2;
  const top = (i) => PAD.top + i * (PANEL + GAP);

  const yHr = (v) => top(0) + PANEL - ((v - hrMin) / Math.max(hrMax - hrMin, 1)) * PANEL;
  const paceIndex = hasHr ? 1 : 0;
  const yPace = (v) => top(paceIndex) + PANEL - ((Math.min(Math.max(v, vLo), vHi) - vLo) / Math.max(vHi - vLo, 0.01)) * PANEL;

  function path(valid, fx, fy) {
    let d = "";
    let pen = false;
    for (const p of usable) {
      if (!valid(p)) { pen = false; continue; }
      d += `${pen ? "L" : "M"}${fx(p.t).toFixed(1)} ${fy(p).toFixed(1)}`;
      pen = true;
    }
    return d;
  }
  const hrPath = hasHr ? path((p) => p.hr > 30, (t) => x(t), (p) => yHr(p.hr)) : "";
  const pacePath = hasPace ? path((p) => p.v > 0.8, (t) => x(t), (p) => yPace(p.v)) : "";

  const minutesTicks = niceScale(maxT / 60, 5).ticks.filter((m) => m * 60 <= maxT);
  const paceTicks = hasPace ? [vLo, (vLo + vHi) / 2, vHi] : [];
  const hrTicks = hasHr ? [hrMin, Math.round((hrMin + hrMax) / 2), hrMax] : [];

  function onMove(event) {
    const pt = pointerInSvg(event, svgRef.current, W, height);
    const t = ((pt.x - PAD.left) / (W - PAD.left - PAD.right)) * maxT;
    if (t < 0 || t > maxT) return setHover(null);
    let best = usable[0];
    for (const p of usable) if (Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
    setHover({ p: best, px: pt.px, py: pt.py, wrapperWidth: pt.wrapperWidth });
  }

  return (
    <div className="chart-wrap" onMouseLeave={() => setHover(null)}>
      <svg ref={svgRef} className="viz-svg" viewBox={`0 0 ${W} ${height}`} role="img"
        aria-label="Heart rate and pace across the activity, with lap boundaries" onMouseMove={onMove}>
        {panels.map((name, i) => (
          <g key={name}>
            <rect x={PAD.left} y={top(i)} width={W - PAD.left - PAD.right} height={PANEL} fill="none" stroke={VIZ.grid} />
            {(name === "hr" ? hrTicks : paceTicks).map((tick) => {
              const y = name === "hr" ? yHr(tick) : yPace(tick);
              return (
                <g key={tick}>
                  <line x1={PAD.left} x2={W - PAD.right} y1={y} y2={y} stroke={VIZ.grid} />
                  <text x={PAD.left - 6} y={y + 4} textAnchor="end" fontSize="11" fill={VIZ.muted}>{name === "hr" ? tick : paceText(tick)}</text>
                </g>
              );
            })}
            <text x={PAD.left + 6} y={top(i) + 14} fontSize="11" fontWeight="600" fill={name === "hr" ? VIZ.heartRate : VIZ.accent}>{name === "hr" ? "Heart rate (bpm)" : "Pace (min/mi, faster is higher)"}</text>
          </g>
        ))}
        {laps.map((lap) => (
          <line key={lap.index} x1={x(lap.offset)} x2={x(lap.offset)} y1={PAD.top} y2={height - PAD.bottom} stroke={VIZ.baseline} strokeDasharray="3 4" />
        ))}
        {hasHr ? <path d={hrPath} fill="none" stroke={VIZ.heartRate} strokeWidth="1.6" strokeLinejoin="round" /> : null}
        {hasPace ? <path d={pacePath} fill="none" stroke={VIZ.accent} strokeWidth="1.6" strokeLinejoin="round" /> : null}
        {minutesTicks.map((m) => (
          <text key={m} x={x(m * 60)} y={height - 8} textAnchor="middle" fontSize="11" fill={VIZ.muted}>{m}m</text>
        ))}
        {hover ? <line x1={x(hover.p.t)} x2={x(hover.p.t)} y1={PAD.top} y2={height - PAD.bottom} stroke={VIZ.ink} strokeOpacity="0.5" /> : null}
      </svg>
      {hover ? (
        <ChartTooltip px={hover.px} py={hover.py} wrapperWidth={hover.wrapperWidth}>
          <TooltipValue>{clock(hover.p.t)}</TooltipValue>
          {hover.p.hr > 30 ? <TooltipLine>{Math.round(hover.p.hr)} bpm</TooltipLine> : null}
          {hover.p.v > 0.8 ? <TooltipLine>{paceText(hover.p.v)} /mi</TooltipLine> : null}
        </ChartTooltip>
      ) : null}
    </div>
  );
}
