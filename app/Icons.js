// Small inline icons so run and strength differ by shape as well as color.
export function KindIcon({ kind, className = "cc-icon" }) {
  const common = { className, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true };
  if (kind === "strength")
    return (
      <svg {...common}>
        <path d="M6 7v10M18 7v10M3 10v4M21 10v4M6 12h12" />
      </svg>
    );
  if (kind === "run")
    return (
      <svg {...common}>
        <path d="M4 19c4 0 3-7 7-7s3 7 9 7" />
        <circle cx="18" cy="6" r="2" />
      </svg>
    );
  if (kind === "bike")
    return (
      <svg {...common}>
        <circle cx="6" cy="16" r="3.5" />
        <circle cx="18" cy="16" r="3.5" />
        <path d="M6 16l4-8h5l3 8M10 8l3 8" />
      </svg>
    );
  if (kind === "swim")
    return (
      <svg {...common}>
        <path d="M3 17c2 0 2-1.5 4.5-1.5S10 17 12 17s2.500-1.500 4.500-1.500S19 17 21 17M3 21c2 0 2-1.500 4.500-1.500S10 21 12 21s2.500-1.500 4.500-1.500S19 21 21 21M14 6l-3 4 4 2" />
        <circle cx="16" cy="5" r="1.500" />
      </svg>
    );
  if (kind === "walk")
    return (
      <svg {...common}>
        <circle cx="12" cy="5" r="1.800" />
        <path d="M12 8l-2 5 2 2v5M12 8l3 3 3 1M10 13l-3 5" />
      </svg>
    );
  if (kind === "rest")
    return (
      <svg {...common}>
        <path d="M20 14a8 8 0 1 1-10-10 6 6 0 0 0 10 10z" />
      </svg>
    );
  return (
    <svg {...common}>
      <circle cx="12" cy="12" r="8" />
    </svg>
  );
}

export function Spark({ values, label }) {
  const points = values.map((v, i) => [i, v]).filter(([, v]) => v !== null && v !== undefined);
  if (points.length < 3) return null;
  const nums = points.map(([, v]) => v);
  const lo = Math.min(...nums);
  const hi = Math.max(...nums);
  const span = hi - lo || 1;
  const w = 100;
  const h = 28;
  const x = (i) => (i / (values.length - 1)) * w;
  const y = (v) => h - 3 - ((v - lo) / span) * (h - 6);
  const d = points.map(([i, v], n) => `${n ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const last = points[points.length - 1];
  return (
    <svg className="td-spark" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img" aria-label={`${label}, last ${points.length} days`}>
      <path d={d} fill="none" stroke="currentColor" strokeWidth="1.8" vectorEffect="non-scaling-stroke" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={x(last[0])} cy={y(last[1])} r="2.4" fill="currentColor" />
    </svg>
  );
}

// Where today sits among the last 30 days: a track from the 30-day low to the 30-day high, a dot for the latest value and a tick for the median.
// If Garmin supplies a balanced range (HRV) it is drawn as a lighter band. Missing days are skipped, never counted as zero.
export function RangeBar({ values, unit, digits = 0, label, band = null }) {
  const v = values.filter((x) => typeof x === "number");
  if (v.length < 5) return null;
  const sorted = [...v].sort((a, b) => a - b);
  const median = sorted[Math.floor(sorted.length / 2)];
  const last = [...values].reverse().find((x) => typeof x === "number");
  const lo = Math.min(sorted[0], band ? band[0] : Infinity);
  const hi = Math.max(sorted.at(-1), band ? band[1] : -Infinity);
  const span = Math.max(hi - lo, 1e-6);
  const at = (x) => `${((x - lo) / span) * 100}%`;
  const f = (x) => x.toFixed(digits);
  return (
    <div className="rb" role="img" aria-label={`${label}: latest ${f(last)}${unit}, ${v.length}-day median ${f(median)}${unit}, range ${f(sorted[0])} to ${f(sorted.at(-1))}`}>
      <div className="rb-track">
        {band ? <i className="rb-band" style={{ left: at(band[0]), width: `${((band[1] - band[0]) / span) * 100}%` }} /> : null}
        <i className="rb-med" style={{ left: at(median) }} />
        <i className="rb-dot" style={{ left: at(last) }} />
      </div>
      <div className="rb-scale"><span>{f(sorted[0])}</span><span>{band ? `Garmin range ${band[0]}–${band[1]}` : `${v.length}-day range`}</span><span>{f(sorted.at(-1))}</span></div>
    </div>
  );
}
