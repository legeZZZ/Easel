import { useId, useState } from "react";
import { ChartSpline, Info } from "lucide-react";
import { series, type Topic } from "./data";
import { cn } from "./lib/utils";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "./components/ui/popover";

export const card =
  "rounded-2xl border border-[#e3ebed] bg-white shadow-[0_3px_12px_rgba(32,66,77,0.035)]";
export const heading =
  "flex items-center gap-2.5 text-[18px] font-semibold text-[#1d303a] [&>svg]:size-[21px] [&>svg]:text-primary";
export const kinds = ["历史热点", "相关议题", "长青话题"];
export function Hint({ text }: { text: string }) {
  return (
    <Popover>
      <PopoverTrigger
        aria-label="查看说明"
        className="inline-flex items-center text-[#8b9ba4] hover:text-primary"
      >
        <Info size={14} />
      </PopoverTrigger>
      <PopoverContent className="rounded-xl text-sm leading-6" side="top">
        {text}
      </PopoverContent>
    </Popover>
  );
}
function line(points: number[][]) {
  return points
    .map(([x, y], i) => {
      if (i === 0) return "M" + x + " " + y;
      const [a, b] = points[i - 1],
        d = (x - a) * 0.42;
      return (
        "C" + (a + d) + " " + b + " " + (x - d) + " " + y + " " + x + " " + y
      );
    })
    .join(" ");
}
const shapes = [
  [1, 2, 4, 3, 7, 6, 8, 7, 12, 11, 15, 18],
  [2, 4, 4, 7, 5, 4, 6, 10, 9, 10, 14, 13],
  [4, 3, 5, 7, 6, 9, 14, 11, 10, 12, 10, 14],
  [1, 4, 3, 6, 7, 5, 7, 6, 10, 14, 13, 16],
  [8, 6, 8, 4, 6, 3, 5, 2, 4, 3, 5, 3],
  [2, 5, 3, 6, 4, 7, 8, 6, 9, 14, 11, 13],
  [9, 7, 8, 5, 3, 5, 4, 7, 4, 6, 4, 2],
  [2, 1, 4, 3, 6, 8, 7, 11, 9, 7, 9, 13],
  [2, 4, 7, 9, 8, 7, 5, 7, 6, 4, 5, 3],
  [4, 7, 6, 8, 4, 7, 4, 8, 6, 11, 13, 16],
];
export function Spark({ index, ranks }: { index: number; ranks?: number[] }) {
  const id = useId(),
    data = ranks ? ranks.map((r) => 31 - r) : shapes[index % shapes.length],
    color = data[0] < data[data.length - 1] ? "#09b38d" : "#8599b4";
  if (ranks?.length === 1)
    return (
      <span className="text-sm tabular-nums text-muted-foreground">
        第 {ranks[0]} 名
      </span>
    );
  const max = ranks ? 31 : Math.max(...data);
  const path = line(
    data.map((v, i) => [i * (77 / (data.length - 1)) + 1, 30 - (v / max) * 26]),
  );
  return (
    <svg
      className="w-[76px] max-w-full"
      viewBox="0 0 80 34"
      aria-label={
        ranks
          ? "各时段最佳名次 " + ranks.join("、")
          : data[0] < data[data.length - 1]
            ? "热度上升"
            : "热度下降"
      }
    >
      <defs>
        <linearGradient id={id} x2="0" y2="1">
          <stop stopColor={color} stopOpacity=".22" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path fill={"url(#" + id + ")"} d={path + "V34H1Z"} />
      <path
        d={path}
        stroke={color}
        fill="none"
        strokeWidth="1.9"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function Cycle({ topic }: { topic: Topic }) {
  const [hover, setHover] = useState<number | null>(null),
    id = useId();
  const data = series(topic);
  const points = data.map((v, i) => [10 + i * 10.8, 102 - v * 0.88]);
  const path = line(points);
  const peaks = [0, 12, 24].map(
    (start) =>
      start +
      data
        .slice(start, start + 12)
        .indexOf(Math.max(...data.slice(start, start + 12))),
  );
  const peakMonth = peaks.every((i) => i % 12 === peaks[0]) ? peaks[0] + 1 : 0;
  return (
    <section className={cn(card, "p-5 sm:p-6")}>
      <div className="flex items-center justify-between">
        <h2 className={heading}>
          <ChartSpline />
          报道量趋势
          <Hint text="曲线单独模拟近三年每月相关报道的总篇数，统计范围超过图谱中的 6 篇样例，圆点标出各年峰值。报道量仅用于观察媒体关注度。" />
        </h2>
        <span className="text-[13px] text-muted-foreground">
          36 个月 · 模拟
        </span>
      </div>
      <div className="mt-3.5 flex flex-wrap items-center gap-2 text-[14px]">
        <span className="font-semibold">{topic.name}</span>
        <span className="text-[#ced8da]">|</span>
        {peakMonth ? (
          <span className="text-[#566874]">
            连续 3 年在{" "}
            <strong className="font-semibold text-primary">
              {peakMonth} 月
            </strong>{" "}
            达到报道峰值
          </span>
        ) : (
          <span className="text-[#566874]">报道时间分散，暂无固定高峰</span>
        )}
      </div>
      <svg
        viewBox="0 0 400 133"
        className="mt-3 w-full overflow-visible"
        role="img"
        aria-label={
          "2024至2026年每月" +
          topic.name +
          "报道量，年度峰值分别在" +
          peaks.map((i) => (i % 12) + 1 + "月").join("、")
        }
        onMouseLeave={() => setHover(null)}
      >
        <defs>
          <linearGradient id={id} x2="0" y2="1">
            <stop stopColor="#1fbea1" stopOpacity=".25" />
            <stop offset="1" stopColor="#1fbea1" stopOpacity=".02" />
          </linearGradient>
        </defs>
        {[15, 44, 73, 102].map((y) => (
          <path
            key={y}
            d={`M10 ${y}H388`}
            stroke="#dce7e8"
            strokeDasharray={y === 102 ? "" : "4 4"}
          />
        ))}
        <path d={path + "V102H10Z"} fill={"url(#" + id + ")"} />
        <path d={path} fill="none" stroke="#09af90" strokeWidth="2.3" />
        {[0, 6, 12, 18, 24, 30, 35].map((i) => (
          <text
            x={points[i][0]}
            y="124"
            key={i}
            fontSize="12"
            textAnchor={i === 0 ? "start" : i === 35 ? "end" : "middle"}
            fill="#8795a1"
          >
            {i % 12 === 0 ? 2024 + i / 12 + "年" : i === 35 ? "12月" : "7月"}
          </text>
        ))}
        {peaks.map((i) => (
          <circle
            key={i}
            cx={points[i][0]}
            cy={points[i][1]}
            r="4.5"
            strokeWidth="2"
            fill="#04b291"
            stroke="white"
          />
        ))}
        {hover !== null && (
          <g>
            <path
              d={`M${points[hover][0]} 12V102`}
              stroke="#6e8c8e"
              strokeDasharray="3 3"
            />
            <circle
              cx={points[hover][0]}
              cy={points[hover][1]}
              r="4"
              fill="#007861"
            />
            <g
              transform={`translate(${Math.min(267, Math.max(0, points[hover][0] - 65))},${points[hover][1] < 51 ? 66 : 3})`}
            >
              <rect width="132" height="28" rx="6" fill="#203c43" />
              <text
                x="66"
                y="19"
                textAnchor="middle"
                fontSize="13"
                fill="white"
              >
                {2024 + Math.floor(hover / 12)}年{(hover % 12) + 1}月 ·{" "}
                {data[hover]} 篇
              </text>
            </g>
          </g>
        )}
        {points.map(([x], i) => (
          <rect
            key={i}
            x={x - 5.4}
            y="0"
            width="10.8"
            height="108"
            fill="transparent"
            onMouseEnter={() => setHover(i)}
            onPointerDown={() => setHover(i)}
          />
        ))}
      </svg>
    </section>
  );
}
