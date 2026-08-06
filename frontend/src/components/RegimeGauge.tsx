export function RegimeGauge({ score, label }: { score: number; label: string }) {
  const safe = Math.max(0, Math.min(100, score));
  const dash = 251.2;
  const copy = label === "risk_on" ? "风险偏好" : label === "risk_off" ? "风险规避" : "中性环境";
  return (
    <div className="regime-gauge" aria-label={`市场环境 ${copy} ${Math.round(safe)} 分`}>
      <svg viewBox="0 0 100 100" aria-hidden="true">
        <circle className="gauge-track" cx="50" cy="50" r="40" />
        <circle className="gauge-value" cx="50" cy="50" r="40" strokeDasharray={dash} strokeDashoffset={dash * (1 - safe / 100)} />
      </svg>
      <div><strong>{Math.round(safe)}</strong><span>{copy}</span></div>
    </div>
  );
}

