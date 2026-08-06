import type { CSSProperties } from "react";

export function CorrelationMatrix({ matrix }: { matrix: Record<string, Record<string, number>> }) {
  const tickers = Object.keys(matrix).sort();
  if (tickers.length === 0) return <p className="empty-copy">暂无足够历史计算相关性。</p>;

  return (
    <div className="matrix-scroll" role="region" aria-label="持仓相关性矩阵" tabIndex={0}>
      <table className="correlation-matrix">
        <thead><tr><th scope="col">代码</th>{tickers.map((ticker) => <th scope="col" key={ticker}>{ticker}</th>)}</tr></thead>
        <tbody>
          {tickers.map((row) => (
            <tr key={row}>
              <th scope="row">{row}</th>
              {tickers.map((column) => {
                const value = matrix[row]?.[column] ?? 0;
                return <td key={column} style={{ "--correlation": Math.abs(value) } as CSSProperties}>{value.toFixed(2)}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
