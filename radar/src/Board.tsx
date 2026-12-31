import { bestRanks, recent, feed } from "./feed";
import { Feedback, HiddenNews } from "./FeedbackControls";
import {
  ArrowDown,
  ArrowUp,
  Bookmark,
  Flame,
  Network,
  SlidersHorizontal,
  Check,
  Sparkles,
} from "lucide-react";
import { useState } from "react";
import { categories, ranges, styles, topics, type Topic } from "./data";
import { card, Hint, Spark } from "./Charts";
import { cn } from "./lib/utils";
import { Button } from "./components/ui/button";
import { Badge } from "./components/ui/badge";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "./components/ui/popover";
export type Jump = (p: Record<string, string | number | null>) => void;
export type Saves = { saved: string[]; toggle: (id: string) => void };
export function Save({
  id,
  saved,
  toggle,
  label,
}: { id: string; label: string } & Saves) {
  const on = saved.includes(id);
  return (
    <Button
      aria-pressed={on}
      aria-label={(on ? "取消收藏" : "收藏") + label}
      title={on ? "取消收藏" : "收藏"}
      variant="ghost"
      size="icon-sm"
      className={cn(
        "shrink-0 rounded-full text-[#8d9eaa] hover:text-primary",
        on && "text-primary",
      )}
      onClick={() => toggle(id)}
    >
      <Bookmark className={cn("size-[18px]!", on && "fill-current")} />
    </Button>
  );
}
export function Tag({ topic }: { topic: Topic }) {
  return (
    <Badge
      className={cn(
        "rounded-[5px] px-2 py-[2px] text-[12px] font-medium",
        styles[topic.cat],
      )}
    >
      {categories[topic.cat]}
    </Badge>
  );
}
export function Segments({
  options,
  value,
  change,
}: {
  options: readonly string[];
  value: number;
  change: (i: number) => void;
}) {
  return (
    <div className="inline-flex max-w-full rounded-[10px] border border-border bg-white/80 p-[3px] shadow-xs">
      {options.map((v, i) => (
        <button
          key={v}
          onClick={() => change(i)}
          aria-pressed={value === i}
          className={cn(
            "h-8 rounded-[7px] px-2 text-[13px] font-medium whitespace-nowrap transition-colors sm:px-4 sm:text-[14px]",
            value === i
              ? "bg-primary text-white"
              : "text-[#5e707e] hover:bg-accent",
          )}
        >
          {v}
        </button>
      ))}
    </div>
  );
}
export function Filters({
  name,
  range,
  go,
  audience,
}: {
  range: number;
  go: Jump;
  audience: string;
  name: string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="flex flex-wrap items-center gap-2 sm:gap-3">
      <Segments
        options={ranges}
        value={range}
        change={(i) => go({ range: i, t: null })}
      />
      <HiddenNews name={name} />
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            variant="outline"
            className={cn(
              "h-10 rounded-[10px] border-border bg-white/90 font-normal",
              audience && "border-primary text-primary",
            )}
          >
            <SlidersHorizontal />
            {audience || "筛选"}
          </Button>
        </PopoverTrigger>
        <PopoverContent align="end" className="w-48 rounded-xl p-2">
          <p className="px-3 py-2 text-xs text-muted-foreground">关注人群</p>
          {["", ...new Set(topics.map((t) => t.audience))].map((a) => (
            <button
              key={a}
              onClick={() => {
                go({ audience: a, cat: 0, t: null });
                setOpen(false);
              }}
              className="flex w-full items-center justify-between rounded-lg p-2.5 text-sm hover:bg-accent"
            >
              {a || "全部人群"}
              {a === audience && <Check size={16} className="text-primary" />}
            </button>
          ))}
        </PopoverContent>
      </Popover>
    </div>
  );
}
export function Categories({
  cat,
  go,
  withFeed = false,
}: {
  cat: number;
  go: Jump;
  withFeed?: boolean;
}) {
  return (
    <div
      className={cn(
        "grid grid-cols-3 gap-1 px-2 py-2 sm:flex sm:items-center sm:justify-between sm:px-3 sm:py-4 xl:justify-start xl:gap-1.5 xl:px-5",
        withFeed && "grid-cols-4 border-b border-border sm:border-b-0",
      )}
    >
      {(withFeed ? ["推荐", ...categories] : categories).map((label, k) => {
        const value = withFeed ? k - 1 : k;
        return (
          <button
            key={label}
            onClick={() => go({ cat: value, t: null, sort: null })}
            aria-pressed={value === cat}
            className={cn(
              "inline-flex h-[34px] shrink-0 items-center justify-center gap-1 rounded-lg px-0.5 text-[13px] sm:px-2 sm:text-[14px] font-medium whitespace-nowrap xl:px-3 xl:text-[15px] 2xl:px-4",
              value === cat
                ? "bg-[#def6ef] font-semibold text-[#008573]"
                : "text-[#576773] hover:bg-accent",
            )}
          >
            {value === -1 && <Sparkles size={16} />}
            {label}
          </button>
        );
      })}
    </div>
  );
}
export function Empty({ clear }: { clear: () => void }) {
  return (
    <div className="flex min-h-52 flex-col items-center justify-center gap-4 text-sm text-muted-foreground">
      当前条件下没有匹配话题
      <Button variant="outline" onClick={clear}>
        清除筛选
      </Button>
    </div>
  );
}
const grid =
  "grid grid-cols-[34px_minmax(0,1fr)_auto] items-center sm:grid-cols-[46px_minmax(0,1fr)_72px_82px_110px] xl:grid-cols-[56px_minmax(0,1fr)_85px_91px_112px] 2xl:grid-cols-[64px_minmax(0,1fr)_95px_100px_120px]";
export function Board({
  allHidden,
  name,
  reasons,
  cat,
  range,
  ascending,
  items,
  topic,
  go,
  ...saves
}: {
  allHidden: boolean;
  name: string;
  reasons: Map<string, string>;
  cat: number;
  range: number;
  ascending: boolean;
  items: Topic[];
  topic: Topic;
  go: Jump;
} & Saves) {
  return (
    <section className={cn(card, "min-w-0 self-start overflow-hidden")}>
      <Categories cat={cat} go={go} withFeed />
      <div
        className={cn(
          grid,
          "max-sm:hidden h-[42px] border-y border-[#edf1f3] bg-[#f8fafb] pr-1 text-center text-[12px] font-medium text-muted-foreground sm:pr-3 sm:text-[13px]",
        )}
      >
        <span>排名</span>
        <span className="flex items-center gap-1.5 text-left">
          {cat === -1 ? "推荐热点" : "热点新闻"}
          {cat === -1 && (
            <Hint text="根据你点赞、点踩过的话题和编辑精选调整顺序。点踩会隐藏当前新闻，管理员可查看反馈。切换「全部」按原始热度浏览。" />
          )}
        </span>
        <span className="hidden sm:block">
          {feed ? "上榜名次" : "热度趋势"}
        </span>
        <div className="flex items-center justify-center gap-1">
          <button
            onClick={() =>
              go({
                cat: cat === -1 ? 0 : cat,
                sort: cat === -1 || ascending ? null : "asc",
                t: null,
              })
            }
            className="inline-flex items-center hover:text-primary"
          >
            热度
            {cat === -1 ? null : ascending ? (
              <ArrowUp size={13} />
            ) : (
              <ArrowDown size={13} />
            )}
          </button>
          <span className="hidden sm:flex">
            <Hint
              text={
                feed
                  ? "Easel 热度分综合平台、名次、升降和距最近上榜的时间。时间筛选以最后上榜时段为准。左侧显示各时段最佳名次，越高越靠前。"
                  : "热度以万为单位，模拟所选时间段内的日均关注量。趋势反映同一时段内的相对变化，各行独立缩放。点击热度可切换排序。"
              }
            />
          </span>
        </div>
        <span className="hidden sm:block">反馈与收藏</span>
      </div>
      {allHidden ? (
        <div className="flex flex-col items-center gap-4 px-4 py-14 text-sm text-muted-foreground">
          你已隐藏全部新闻，可随时恢复。
          <HiddenNews name={name} />
        </div>
      ) : (
        !items.length && (
          <Empty
            clear={() => go({ cat: -1, audience: null, range: feed ? 2 : 0 })}
          />
        )
      )}
      {items.map((t, i) => {
        const index = topics.indexOf(t),
          active = t === topic,
          reason = cat === -1 ? reasons.get(t.id) : "",
          rank = ascending ? items.length - i : i + 1;
        const select = () =>
          go({ p: "story", t: t.id, node: null, angle: null, channel: null });
        return (
          <div
            key={t.id}
            className={cn(
              grid,
              "group relative min-h-[88px] max-sm:gap-y-0.5 max-sm:pr-3 border-b border-[#edf1f2] py-3 pr-1 last:border-none sm:pr-3",
              active
                ? "bg-[#eefaf7] before:absolute before:inset-y-0 before:w-[3px] before:bg-[#00ad90]"
                : "hover:bg-[#f8fcfb]",
            )}
          >
            <div
              className={cn(
                "self-start pt-1 text-center font-[Arial] text-[18px] font-bold italic tabular-nums sm:pt-0.5 sm:text-[22px]",
                ["", "text-[#f0503e]", "text-[#ff863e]", "text-[#edac26]"][
                  rank
                ] || "font-medium text-[#83929f]",
              )}
            >
              {rank}
            </div>
            <button
              onClick={select}
              className="min-w-0 pr-2 text-left max-sm:col-span-2 after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-primary"
            >
              <span className="block text-[15px] leading-[1.5] font-semibold text-[#1e303c] group-hover:text-primary sm:text-[16px] 2xl:text-[17px]">
                {t.title}
                {!t.hot && range === 0 && [0, 1, 3].includes(index) && (
                  <span
                    className={cn(
                      "ml-2 hidden lg:max-[1160px]:hidden sm:inline-flex translate-y-[-1px] rounded px-1 py-[2px] align-middle text-[11px] leading-tight font-semibold",
                      index === 0
                        ? "bg-[#ffebe6] text-[#ed5935]"
                        : "bg-[#e2f6ef] text-[#099577]",
                    )}
                  >
                    {index === 0 ? "热" : "新"}
                  </span>
                )}
              </span>
              <span className="mt-2 flex flex-wrap items-center gap-x-1.5 sm:gap-x-2.5 gap-y-1 text-[12px] text-[#80909d] sm:text-[13px]">
                <Tag topic={t} />
                <span className="max-[420px]:hidden">{t.source}</span>
                <span className="size-[3px] rounded-full bg-[#b3bfc7] max-[420px]:hidden" />
                <span>{t.time}</span>
                {reason && (
                  <span className="inline-flex items-center gap-1 text-[12px] text-[#138778]">
                    <Sparkles size={12} />
                    {reason}
                  </span>
                )}
              </span>
            </button>
            <button
              type="button"
              onClick={() => go({ p: "map", t: t.id, node: null })}
              aria-label={"查看" + (t.hot ? t.title : t.name) + "关联图谱"}
              className="relative hidden items-center justify-center focus-visible:text-primary sm:flex"
            >
              <span className="group-hover:invisible group-focus-within:invisible">
                <Spark
                  index={index + range * 3}
                  ranks={t.hot ? bestRanks(recent(t.hot, range)) : undefined}
                />
              </span>
              <span className="absolute hidden items-center gap-1 rounded-md border border-[#b4e3dc] bg-white px-2 py-1.5 text-[13px] font-medium text-primary hover:bg-[#effbf9] group-hover:flex group-focus-within:flex">
                <Network size={14} />
                图谱
              </span>
            </button>
            <div className="flex items-center gap-1 text-[13px] max-sm:col-start-2 sm:justify-center font-semibold tabular-nums sm:text-[15px]">
              <Flame
                className={cn(
                  "size-4 stroke-0",
                  rank < 4 ? "fill-[#ff7648]" : "fill-[#b5c1cb]",
                )}
              />
              {t.heat[range].toFixed(1)}
              {!t.hot && "万"}
            </div>
            <div className="relative flex items-center justify-center gap-1 max-sm:gap-2">
              <Feedback name={name} topic={t} />
              <span className="mx-0.5 h-3.5 w-px bg-[#dfe7eb]" />
              <Save {...saves} id={t.id} label={t.title} />
            </div>
          </div>
        );
      })}
    </section>
  );
}
