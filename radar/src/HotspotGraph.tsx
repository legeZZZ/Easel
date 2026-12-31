import {
  ChevronRight,
  ExternalLink,
  Network,
  Waypoints,
  ArrowRight,
  ChartNoAxesCombined,
  Expand,
  Link2,
} from "lucide-react";
import { card, heading } from "./Charts";
import { Tag, Save, Segments, type Jump, type Saves } from "./Board";
import { Button } from "./components/ui/button";
import { topics, type Topic } from "./data";
import { bestRanks, localTime, platformsOf, type Hotspot } from "./feed";
import { cn } from "./lib/utils";

function related(topic: Topic) {
  return topics.filter((t) => t !== topic && t.name === topic.name);
}

export function HotPreview({ topic, go }: { topic: Topic; go: Jump }) {
  const h = topic.hot!,
    sources = platformsOf(h.points);
  const open = (platform?: string) =>
    go({
      p: "map",
      t: topic.id,
      node: null,
      inspect: platform ?? null,
      view: null,
    });
  return (
    <section className={cn(card, "p-5 xl:p-6")}>
      <div className="flex items-center justify-between">
        <h2 className={heading}>
          <Network />
          关联图谱
        </h2>
        <button
          onClick={() => open()}
          className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
        >
          <Expand size={14} />
          展开图谱
        </button>
      </div>
      <button
        onClick={() => open()}
        className="mt-4 flex w-full items-center gap-2 rounded-lg bg-[#eef9f6] px-3 py-2.5 text-left text-sm font-semibold text-[#057b67] hover:bg-[#ddf6ee]"
      >
        <ChartNoAxesCombined size={17} />
        {sources.length} 个平台 · 最高第 {Math.min(...bestRanks(h.points))} 名
        <ChevronRight className="ml-auto" size={15} />
      </button>
      <p className="mt-4 text-[15px] font-semibold leading-6">{topic.title}</p>
      <div className="mt-2 divide-y divide-border">
        {sources.map((p) => (
          <button
            key={p.platform}
            onClick={() => open(p.platform)}
            className="flex w-full items-center gap-2 py-3 text-sm hover:text-primary"
          >
            <span className="size-2 rounded-full bg-primary/70" />
            {p.label}
            <span className="text-xs text-muted-foreground">
              {localTime(p.at).slice(5)}
            </span>
            <span className="ml-auto font-medium text-primary">
              第 {p.rank} 名
            </span>
            <ChevronRight size={14} />
          </button>
        ))}
      </div>
    </section>
  );
}

// Archive topics have a variable number of observations. Each node links to an actual platform record.
export function HotspotGraph({
  topic,
  go,
  params,
  saves,
}: {
  topic: Topic;
  go: Jump;
  params: URLSearchParams;
  saves: Saves;
}) {
  const h = topic.hot!,
    sources = platformsOf(h.points),
    others = related(topic);
  const timeline = params.get("view") === "time";
  const rows = timeline ? h.points : sources;
  const picked = params.get("inspect");
  const selected =
    rows.find((p) => picked === p.platform + "-" + p.at) ||
    rows.find((p) => picked === p.platform) ||
    rows[0];
  const openStory = () =>
    go({
      p: "story",
      t: topic.id,
      node: null,
      viaGraph: 0,
      angle: null,
      channel: null,
    });
  return (
    <div className="grid min-w-0 items-start gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(315px,1fr)] lg:grid-rows-[auto_1fr] xl:gap-6">
      <section className={cn(card, "min-w-0 p-5 xl:p-6")}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className={heading}>
            <Waypoints />
            {h.group}
            <span className="text-sm font-normal text-muted-foreground">
              {sources.length} 个平台 · {h.points.length} 条记录
            </span>
          </h2>
          <Segments
            options={["关系网络", "时间轴"]}
            value={Number(timeline)}
            change={(v) =>
              go({
                view: v ? "time" : null,
                inspect: timeline
                  ? selected.platform
                  : selected.platform + "-" + selected.at,
              })
            }
          />
        </div>
        <div className="my-5 rounded-xl border border-[#e3eeef] bg-[#f7fafb] px-4 py-7 sm:px-7">
          <div
            className={cn(
              "grid items-center",
              !timeline && "sm:grid-cols-[minmax(0,1fr)_85px_minmax(0,1fr)]",
            )}
          >
            <button
              onClick={openStory}
              className="rounded-xl border border-[#71cdb9] bg-white p-5 text-left shadow-sm hover:border-primary"
            >
              <span className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                <Tag topic={topic} />
                热度 {h.heat_score.toFixed(1)}
              </span>
              <span className="my-3 block text-lg font-bold leading-7 text-[#143f42]">
                {topic.title}
              </span>
              <span className="flex items-center gap-1 text-sm font-medium text-primary">
                查看新闻详情
                <ArrowRight size={15} />
              </span>
            </button>
            {!timeline && (
              <span className="relative flex h-14 items-center justify-center text-xs text-primary">
                <span className="absolute h-full border-l border-[#7bc8bb] sm:h-0 sm:w-full sm:border-t sm:border-l-0" />
                <span className="relative rounded-md border border-[#c7e9e2] bg-[#ecf9f6] px-1.5 py-1 font-medium">
                  同一热点
                </span>
              </span>
            )}
            <div
              className={cn(
                "grid gap-3",
                timeline ? "mt-6 max-h-[410px] overflow-y-auto" : "sm:gap-0",
              )}
            >
              {rows.map((p, i) => (
                <div
                  key={p.platform + p.at + i}
                  className={cn("relative", !timeline && "sm:py-2 sm:pl-5")}
                >
                  {!timeline && (
                    <span
                      className={cn(
                        "absolute inset-y-0 left-0 hidden w-5 border-[#7bc8bb] before:absolute before:top-1/2 before:w-full before:border-t before:border-[#7bc8bb] sm:block",
                        rows.length > 1 && "border-l",
                        i === 0 && rows.length > 1 && "top-1/2! before:top-0!",
                        i === rows.length - 1 &&
                          rows.length > 1 &&
                          "bottom-1/2! before:top-full!",
                      )}
                    />
                  )}
                  <button
                    onClick={() =>
                      go({ inspect: p.platform + "-" + p.at, t: topic.id })
                    }
                    aria-pressed={selected === p}
                    className={cn(
                      "relative w-full rounded-xl border p-4 text-left transition hover:border-primary",
                      p === selected
                        ? "border-[#23ac97] bg-[#e9f9f5] ring-2 ring-[#d0eee7]"
                        : "border-[#dce7eb] bg-white",
                    )}
                  >
                    <span className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                      {p.label}
                      <span className="text-xs font-normal tabular-nums text-muted-foreground">
                        {localTime(p.at).slice(5)}
                      </span>
                      <span className="ml-auto text-primary">
                        第 {p.rank} 名
                      </span>
                    </span>
                    <span className="mt-2 block text-sm leading-6 text-[#405562]">
                      {p.title}
                    </span>
                  </button>
                </div>
              ))}
            </div>
          </div>
        </div>
        <p className="text-xs leading-5 text-muted-foreground">
          {timeline
            ? "按上榜时段倒序排列，仅列出采集到的名次。"
            : "点平台查看来源。每个平台显示最近一次上榜记录，完整记录见时间轴。"}{" "}
          时间均为北京时间。
        </p>
      </section>
      <aside className="grid min-w-0 gap-5 lg:row-span-2">
        <section className={cn(card, "p-5 xl:p-6")}>
          <div className="flex items-center justify-between">
            <h2 className={heading}>
              <Link2 />
              上榜依据
            </h2>
            <Save {...saves} id={topic.id} label={topic.title} />
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-2 text-sm font-medium text-primary">
            {selected.label} · 第 {selected.rank} 名
            <span className="text-xs font-normal text-muted-foreground">
              {localTime(selected.at)}
            </span>
          </div>
          <h3 className="mt-2 font-semibold leading-7">{selected.title}</h3>
          <p className="mt-3 max-h-56 overflow-y-auto text-sm leading-6 text-[#536775]">
            {selected.summary
              ? "平台摘录 · " + selected.summary
              : "这次采集只有标题和名次，平台未提供摘要。"}
          </p>
          {selected.url && (
            <a
              href={selected.url}
              target="_blank"
              rel="noopener noreferrer"
              className="mt-4 inline-flex items-center gap-1 text-sm font-medium text-primary hover:underline"
            >
              查看平台来源
              <ExternalLink size={14} />
            </a>
          )}
          <Button className="mt-5 w-full" onClick={openStory}>
            查看详情与创作角度
            <ArrowRight />
          </Button>
        </section>
        <Stats hot={h} />
      </aside>
      {others.length > 0 && (
        <section
          className={cn(card, "p-5 lg:col-start-1 lg:row-start-2 xl:p-6")}
        >
          <h2 className={heading}>
            <Network />
            同类话题
            <span className="text-xs font-normal text-muted-foreground">
              按「{topic.name}」归类，仅供对照
            </span>
          </h2>
          <div className="mt-3 divide-y divide-border">
            {others.map((t) => (
              <button
                key={t.id}
                onClick={() =>
                  go({ t: t.id, inspect: null, returnStory: null })
                }
                className="flex w-full items-center gap-3 py-3 text-left hover:text-primary"
              >
                <span className="grow text-[15px] font-medium">{t.title}</span>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {t.source}
                </span>
                <ChevronRight className="shrink-0" size={16} />
              </button>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
function Stats({ hot }: { hot: Hotspot }) {
  const metrics = [
    ["最高排名", "第 " + Math.min(...bestRanks(hot.points)) + " 名"],
    ["首次记录", localTime(hot.points.at(-1)!.at).slice(5)],
    ["最后记录", localTime(hot.points[0].at).slice(5)],
  ];
  return (
    <section className={cn(card, "p-5 xl:p-6")}>
      <h2 className={heading}>
        <ChartNoAxesCombined />近 7 天上榜情况
      </h2>
      <dl className="mt-4 grid gap-3">
        {metrics.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-2 text-sm">
            <dt className="text-muted-foreground">{k}</dt>
            <dd className="font-medium tabular-nums">{v}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
