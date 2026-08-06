export function ScoreBar({ label, value, weight }: { label: string; value: number; weight?: string }) {
  const safe = Math.max(0, Math.min(100, value));
  return (
    <div className="score-bar">
      <div><span>{label}</span>{weight && <small>{weight}</small>}<strong>{Math.round(safe)}</strong></div>
      <span className="score-track" aria-hidden="true"><i style={{ width: `${safe}%` }} /></span>
    </div>
  );
}

