export function ScoreBar({ label, value, weight }: { label: string; value: number | null; weight?: string }) {
  const safe = value === null ? null : Math.max(0, Math.min(100, value));
  return (
    <div className="score-bar">
      <div><span>{label}</span>{weight && <small>{weight}</small>}<strong>{safe === null ? "—" : Math.round(safe)}</strong></div>
      <span className="score-track" aria-hidden="true"><i style={{ width: `${safe ?? 0}%` }} /></span>
    </div>
  );
}
