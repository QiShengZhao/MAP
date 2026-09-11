import type { EvalRun } from "@thor/shared";
import { formatRate } from "./evalFormat";

/** 近 N 次 run 的 pass_rate 简单条形趋势图——仓库既有 UI 套件（ui.tsx）
 * 没有图表组件，禁止新增依赖，手绘 SVG（见 3B0-4 任务交付物 #4）。
 *
 * pass_rate 为 null（样本不足）的 run 不画柱子，只标 "N/A"——画一根 0
 * 高度的柱子会被误读成「pass_rate = 0」，这正是任务红线里点名禁止的
 * null→0 兜底，图表跟数值展示必须同一套语义。
 */

const BAR_W = 22;
const GAP = 10;
const CHART_H = 96;
const TOP_PAD = 10;
const BOTTOM_PAD = 20;

const COLOR_OK = "#34c759";
const COLOR_ERR = "#ff3b30";
const COLOR_NEUTRAL = "#6e6e73";
const COLOR_NA = "#c7c7cc";
const COLOR_GRID = "#e5e5ea";

export function EvalScoreTrendChart({ runs }: { runs: EvalRun[] }) {
  // runs 必须按时间正序（旧 → 新）传入，最新一次在最右边。
  if (runs.length === 0) {
    return <p className="text-xs text-dim">暂无运行记录，无法绘制趋势。</p>;
  }

  const w = runs.length * (BAR_W + GAP) + GAP;
  const h = TOP_PAD + CHART_H + BOTTOM_PAD;

  return (
    <div className="overflow-x-auto">
      <svg width={w} height={h} role="img" aria-label="近期 pass_rate 趋势图">
        {[0, 0.5, 1].map((f) => {
          const y = TOP_PAD + CHART_H * (1 - f);
          return (
            <g key={f}>
              <line x1={0} x2={w} y1={y} y2={y} stroke={COLOR_GRID} strokeDasharray="2,3" />
              <text x={2} y={y - 2} fontSize="9" fill={COLOR_NEUTRAL}>
                {Math.round(f * 100)}%
              </text>
            </g>
          );
        })}
        {runs.map((r, i) => {
          const x = GAP + i * (BAR_W + GAP);
          const insufficient = r.pass_rate === null;
          const color = insufficient
            ? COLOR_NA
            : r.gate_passed === false
              ? COLOR_ERR
              : r.gate_passed === true
                ? COLOR_OK
                : COLOR_NEUTRAL;
          const barH = insufficient ? 0 : Math.max(2, r.pass_rate! * CHART_H);
          const y = TOP_PAD + CHART_H - barH;
          const label = r.started_at ? new Date(r.started_at).toLocaleString() : r.run_key;
          return (
            <g key={r.id}>
              <title>
                {label} · {formatRate(r.pass_rate)}
              </title>
              {insufficient ? (
                <text
                  x={x + BAR_W / 2}
                  y={TOP_PAD + CHART_H - 4}
                  textAnchor="middle"
                  fontSize="9"
                  fill={COLOR_NA}
                >
                  N/A
                </text>
              ) : (
                <rect x={x} y={y} width={BAR_W} height={barH} rx={2} fill={color} />
              )}
              <text
                x={x + BAR_W / 2}
                y={h - 6}
                textAnchor="middle"
                fontSize="9"
                fill={COLOR_NEUTRAL}
              >
                {i + 1}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
