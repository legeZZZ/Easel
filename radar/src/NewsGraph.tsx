import { SourceLink, PublicLink } from "./Sources";
import { references } from "./guidance";
import { useRef } from "react";
import {
  ArrowDown,
  ArrowRight,
  BookOpenText,
  ChartNoAxesCombined,
  ChevronRight,
  Expand,
  FileText,
  History,
  Link2,
  Network,
  ScanSearch,
  Waypoints,
} from "lucide-react";
import { card, heading, Cycle } from "./Charts";
import { Save, type Jump, type Saves } from "./Board";
import { cn } from "./lib/utils";
import type { Topic } from "./data";
import {
  news,
  linkedFinding,
  type Article,
  type Link,
  type News,
} from "./news";

type Mode = "article" | "edge" | "finding";
type Picked = { mode: Mode; index: number };
type Select = (mode: Mode, index: number) => void;

function readSelection(value: string | null, data: News, node: number): Picked {
  const [mode, num] = value?.split("-") ?? [];
  const index = Number(num);
  if (
    Number.isInteger(index) &&
    ((mode === "article" && data.articles[index]) ||
      (mode === "edge" && data.links[index]) ||
      (mode === "finding" && data.findings[index]))
  )
    return { mode, index };
  if (node === 1 || node === 0)
    return {
      mode: "article",
      index: data.articles.findIndex((a) => a.story === node),
    };
  return { mode: "edge", index: 6 };
}
const date = (item: Article) => item.date.replaceAll("-", ".");
function active(data: News, picked: Picked) {
  const { mode, index } = picked;
  const link = data.links[index];
  const nodes =
    mode === "edge"
      ? [link.from, link.to]
      : mode === "finding"
        ? data.findings[index].ids
        : [index];
  const edges = data.links.map((l, i) =>
    mode === "edge"
      ? i === index
      : mode === "finding"
        ? nodes.includes(l.from) && nodes.includes(l.to)
        : l.from === index || l.to === index,
  );
  return { nodes, edges };
}

export function NewsPreview({ topic, go }: { topic: Topic; go: Jump }) {
  const data = news[topic.id];
  const open = (inspect: string) =>
    go({
      p: "map",
      t: topic.id,
      inspect,
      node: null,
      view: null,
      returnStory: null,
    });
  return (
    <section className={cn(card, "p-5 xl:p-6")}>
      <div className="flex items-center justify-between">
        <h2 className={heading}>
          <Network />
          关联图谱
        </h2>
        <button
          onClick={() => open("edge-6")}
          className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
        >
          <Expand size={14} />
          展开图谱
        </button>
      </div>
      <button
        className="mt-4 flex w-full items-center gap-2 rounded-lg bg-[#eef9f6] px-3 py-2.5 text-left text-sm leading-6 font-semibold text-[#057b67] hover:bg-[#ddf6ee]"
        onClick={() => open("finding-0")}
      >
        <ChartNoAxesCombined className="shrink-0" size={17} />
        <span className="flex-1">{data.findings[0].title}</span>
        <ChevronRight className="shrink-0" size={15} />
      </button>
      <div className="mt-4">
        {[1, 3, 5].map((i) => {
          const item = data.articles[i];
          return (
            <div key={item.id} className="relative pl-6">
              {i !== 5 && (
                <span className="absolute top-2 bottom-0 left-[5px] w-px border-l border-dashed border-[#93bcd9]" />
              )}
              <span
                className={cn(
                  "absolute top-1 left-px size-[9px] rounded-full bg-[#769ee8] ring-4 ring-[#edf3ff]",
                  i === 5 && "bg-primary ring-[#deefe9]",
                )}
              />
              <button
                onClick={() => open("article-" + i)}
                className="group w-full text-left"
              >
                <div
                  className={cn(
                    "flex items-center gap-2 text-[12px] font-medium tabular-nums",
                    i === 5 ? "text-primary" : "text-[#728497]",
                  )}
                >
                  {date(item)}{" "}
                  <span className="size-0.5 rounded-full bg-current" />
                  {item.source}
                  {i === 5 && <span className="font-semibold">今日</span>}
                </div>
                <div className="mt-1 text-[14px] leading-[1.6] font-medium group-hover:text-primary xl:text-[15px]">
                  {item.title}
                </div>
              </button>
              {i !== 5 && (
                <button
                  onClick={() => open("edge-" + (i === 1 ? 5 : 6))}
                  className="my-2 flex items-center gap-1 text-xs text-[#4d75af] hover:underline"
                >
                  <Link2 size={13} />
                  {data.links[i === 1 ? 5 : 6].kind}
                  <ChevronRight size={12} />
                </button>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

const positions = [
  "col-start-1 row-start-1",
  "col-start-1 row-start-3",
  "col-start-3 row-start-1",
  "col-start-3 row-start-3",
  "col-start-5 row-start-1",
  "col-start-5 row-start-3",
];
const joins = [
  "col-start-1 row-start-2",
  "col-start-3 row-start-2",
  "col-start-5 row-start-2",
  "col-start-2 row-start-1",
  "col-start-4 row-start-1",
  "col-start-2 row-start-3",
  "col-start-4 row-start-3",
];
type ViewProps = { data: News; pick: Select; selected: Picked };
function Bridge({
  link,
  i,
  lit,
  pick,
}: {
  link: Link;
  i: number;
  lit: boolean;
  pick: Select;
}) {
  const vertical = i < 3;
  const text = vertical ? link.kind + " · " + link.days + " 天后" : link.kind;
  const label = link.kind + "，两篇报道相隔 " + link.days + " 天";
  return (
    <button
      title={label}
      onClick={() => pick("edge", i)}
      aria-label={
        "查看关联 " + (link.from + 1) + " 到 " + (link.to + 1) + " " + label
      }
      className={cn(
        joins[i],
        "group relative flex items-center justify-center",
        vertical ? "mx-auto w-full" : "my-auto h-20",
        vertical ? "text-[#068777]" : "text-[#466ec0]",
      )}
    >
      <span
        className={cn(
          "absolute",
          vertical
            ? "inset-y-0 left-1/2 border-l-2 border-[#72cbb9]"
            : "inset-x-0 top-1/2 border-t-2 border-dashed border-[#99b7e8]",
          lit && "border-current",
          "group-hover:border-current",
        )}
      />
      {vertical ? (
        <ArrowDown
          size={14}
          strokeWidth={2.7}
          className="absolute -bottom-[2px] left-1/2 translate-x-[-43%]"
        />
      ) : (
        <>
          <span className="absolute top-1/2 -left-0.5 size-[6px] -translate-y-[35%] rounded-full bg-current" />
          <span className="absolute top-1/2 -right-0.5 size-[6px] -translate-y-[35%] rounded-full bg-current" />
        </>
      )}
      <span
        className={cn(
          "relative rounded-md border px-1.5 py-1 text-[12px] leading-4 font-medium whitespace-nowrap transition group-hover:shadow-sm",
          vertical
            ? "border-[#c0eade] bg-[#effaf6] group-hover:border-primary"
            : "border-[#ceddf6] bg-[#f2f6ff] group-hover:border-[#426fc2]",
          lit &&
            (vertical
              ? "border-[#058f7a] bg-[#058f7a] text-white"
              : "border-[#4b76cd] bg-[#4b76cd] text-white"),
        )}
      >
        {text}
      </span>
    </button>
  );
}
function NetworkView({ data, pick, selected }: ViewProps) {
  const { nodes, edges } = active(data, selected);
  return (
    <div className="rounded-xl border border-[#e6eef1] bg-[#f8fbfc] bg-[radial-gradient(#dfeaec_0.85px,transparent_0.85px)] bg-size-[14px_14px] p-4 xl:p-6">
      <div className="grid grid-cols-[minmax(0,1fr)_70px_minmax(0,1fr)_70px_minmax(0,1fr)] grid-rows-[1fr_74px_1fr] xl:grid-cols-[minmax(0,1fr)_82px_minmax(0,1fr)_82px_minmax(0,1fr)]">
        {data.articles.map((item, i) => {
          const lit = nodes.includes(i),
            today = i === 5;
          return (
            <button
              key={item.id}
              aria-pressed={selected.mode === "article" && selected.index === i}
              title={"查看报道 · " + item.title}
              onClick={() => pick("article", i)}
              className={cn(
                positions[i],
                "relative flex min-h-[126px] flex-col items-start rounded-xl border border-[#d9e4ea] bg-white px-3 py-3 text-left shadow-[0_2px_4px_#253b4a08] transition hover:border-primary hover:shadow-md xl:px-4 xl:py-3.5",
                lit && "border-[#5787dd] ring-[3px] ring-[#5681d719]",
                today &&
                  "border-[#048f7c] bg-linear-to-br from-[#069c84] to-[#00816f] text-white shadow-[0_4px_12px_#09776525]",
                today && lit && "ring-[#20b69834]",
              )}
            >
              <span
                className={cn(
                  "inline-flex w-full items-center justify-between gap-1 text-[12px] leading-5 font-semibold tabular-nums xl:text-[13px]",
                  today
                    ? "text-white"
                    : lit
                      ? "text-[#426bb4]"
                      : "text-[#637985]",
                )}
              >
                {date(item)}
                {today ? (
                  <span className="rounded bg-white/20 px-1.5 text-[11px]">
                    今日
                  </span>
                ) : (
                  <FileText size={14} className="opacity-65" />
                )}
              </span>
              <span className="my-1.5 flex-1 text-[14px] leading-[1.55] font-semibold xl:text-[15px]">
                {item.title}
              </span>
              <span
                className={cn(
                  "text-xs",
                  today ? "text-[#d7fbf2]" : "text-[#728390]",
                )}
              >
                {item.source}
              </span>
            </button>
          );
        })}
        {data.links.map((link, i) => (
          <Bridge key={i} link={link} i={i} lit={edges[i]} pick={pick} />
        ))}
      </div>
    </div>
  );
}
function TimeView({ data, pick, selected }: ViewProps) {
  const { nodes } = active(data, selected);
  return (
    <div className="divide-y divide-border border-y border-border">
      {data.articles.map((item, i) => {
        const back = data.links
          .map((l, k) => ({ l, k }))
          .filter(({ l }) => l.to === i);
        return (
          <div
            key={item.id}
            className={cn(
              "flex items-center gap-3 rounded-lg px-3 py-2",
              nodes.includes(i) && "bg-[#eef9f6]",
            )}
          >
            <button
              onClick={() => pick("article", i)}
              className="flex flex-1 items-center gap-4 text-left hover:text-primary"
            >
              <span
                className={cn(
                  "flex shrink-0 items-center gap-2 text-[13px] font-medium tabular-nums",
                  nodes.includes(i) ? "text-primary" : "text-[#697e89]",
                )}
              >
                <span className="size-2 rounded-full bg-current" />
                {date(item)}
              </span>
              <span>
                <span className="block text-[15px] font-medium">
                  {item.title}
                </span>
                <span className="text-xs text-muted-foreground">
                  {item.source}
                </span>
              </span>
            </button>
            <div className="flex flex-col items-end">
              {back.map(({ l, k }) => (
                <button
                  className={cn(
                    "flex items-center gap-1 py-0.5 text-xs text-[#567089] hover:underline",
                    selected.mode === "edge" &&
                      selected.index === k &&
                      "font-semibold text-primary",
                  )}
                  key={k}
                  onClick={() => pick("edge", k)}
                >
                  <Link2 size={12} />
                  {date(data.articles[l.from])} {l.kind}
                </button>
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}
function RelatedFinding({
  data,
  link,
  pick,
}: {
  data: News;
  link: Link;
  pick: Select;
}) {
  const { finding, index, direct } = linkedFinding(data, link);
  return (
    <div className="mt-auto pt-4">
      <button
        onClick={() => pick("finding", index)}
        className="group w-full border-t border-border pt-3.5 text-left"
      >
        <span className="flex items-center gap-1.5 text-[13px] font-semibold text-[#456585]">
          <ChartNoAxesCombined size={16} />
          {direct ? "关联规律" : "专题规律"}
          <span className="ml-auto inline-flex items-center gap-1 font-medium text-primary group-hover:underline">
            查看依据
            <ChevronRight size={14} />
          </span>
        </span>
        <span className="mt-2 block text-[15px] leading-6 font-semibold group-hover:text-primary">
          {finding.title}
        </span>
        <span className="mt-1.5 block text-sm leading-6 text-[#526974]">
          {finding.text}
        </span>
      </button>
    </div>
  );
}
function Compare({
  data,
  pick,
  selected,
  read,
  saves,
}: { read: (i: number) => void; saves: Saves } & ViewProps) {
  const i = selected.index,
    l = data.links[i],
    a = data.articles[i],
    f = data.findings[i];
  function headline(index: number) {
    const item = data.articles[index];
    return (
      <button
        key={index}
        className="group flex w-full items-center gap-3 text-left hover:text-primary"
        onClick={() => pick("article", index)}
      >
        <span className="flex-1">
          <span className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
            <span
              className={cn(
                "size-2 rounded-full",
                index === 5 ? "bg-primary" : "bg-[#6590e2]",
              )}
            />
            {date(item)}　{item.source}
          </span>
          <span className="mt-1.5 block text-[15px] leading-6 font-semibold">
            {item.title}
          </span>
        </span>
        <ChevronRight
          size={16}
          className="text-[#92a3ad] group-hover:text-primary"
        />
      </button>
    );
  }
  return (
    <section
      aria-live="polite"
      className={cn(card, "flex min-w-0 flex-col self-stretch p-5 xl:p-6")}
    >
      {selected.mode === "edge" ? (
        <>
          <div className="flex items-center justify-between">
            <h2 className={heading}>
              <Link2 />
              关联解读
            </h2>
            <span className="rounded-md bg-[#edf3ff] px-2.5 py-1 text-[13px] font-medium text-[#3f67ac]">
              {l.kind}
            </span>
          </div>
          <div className="mt-5">{headline(l.from)}</div>
          <div className="my-2.5 flex items-center gap-2 pl-1 text-[12px] text-[#587181]">
            <ArrowDown className="text-[#7d98ab]" size={18} />
            报道相隔 {l.days} 天
          </div>
          {headline(l.to)}
          <div className="mt-5 rounded-xl bg-[#eef9f6] px-4 py-3.5 text-[14px] leading-[1.8] text-[#335853]">
            <h3 className="mb-1 flex items-center gap-2 font-semibold text-[#007d69]">
              <ScanSearch size={16} />
              关联依据
            </h3>
            {l.why}
          </div>
          <RelatedFinding data={data} link={l} pick={pick} />
        </>
      ) : selected.mode === "article" ? (
        <>
          <div className="flex items-center justify-between">
            <h2 className={heading}>
              <BookOpenText />
              新闻摘要
            </h2>
            <Save {...saves} id={a.id} label={a.title} />
          </div>
          <p className="mt-3 text-[13px] text-muted-foreground">
            {date(a)}　{a.source}
          </p>
          <h3 className="mt-1.5 text-[16px] leading-6 font-semibold">
            {a.title}
          </h3>
          <p className="mt-2 text-[14px] leading-6 text-[#455f6b]">
            {a.summary}
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <SourceLink article={a} />
            {a.story !== undefined && (
              <button
                className="flex items-center gap-1 text-sm text-primary hover:underline"
                onClick={() => read(i)}
              >
                查看新闻详情
                <ArrowRight size={14} />
              </button>
            )}
          </div>
          <div className="mt-2 text-xs leading-6 text-muted-foreground">
            公开参考　
            <PublicLink reference={references[data.topicId]} />
          </div>
          <h4 className="mt-4 border-t border-border pt-3 text-sm font-semibold">
            与这篇新闻直接相连
          </h4>
          {data.links.map(({ from, to, kind }, k) => {
            if (i !== from && i !== to) return null;
            const other = data.articles[i === from ? to : from];
            return (
              <button
                key={k}
                className="mt-2.5 flex w-full items-center gap-2 text-left text-[13px] leading-5 hover:text-primary"
                onClick={() => pick("edge", k)}
              >
                <span className="shrink-0 rounded bg-[#edf3ff] px-1.5 py-1 text-xs text-[#486eb8]">
                  {kind}
                </span>
                <span className="line-clamp-2 flex-1">{other.title}</span>
                <ChevronRight size={14} />
              </button>
            );
          })}
        </>
      ) : (
        <>
          <h2 className={heading}>
            <ScanSearch />
            规律依据
          </h2>
          <p className="mt-3 text-[15px] font-semibold leading-6 text-[#007d69]">
            {f.title}
          </p>
          <p className="mt-1.5 text-sm leading-6 text-[#456170]">{f.text}</p>
          <div className="mt-3 divide-y divide-border">
            {f.ids.map((j) => (
              <button
                key={j}
                onClick={() => pick("article", j)}
                className="flex w-full items-center gap-2 py-2.5 text-left text-[13px] leading-5 hover:text-primary"
              >
                <span className="text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                  {date(data.articles[j])}
                </span>
                <span className="flex-1">{data.articles[j].title}</span>
                <ChevronRight size={13} />
              </button>
            ))}
          </div>
        </>
      )}
    </section>
  );
}

export function NewsGraph({
  topic,
  node,
  params,
  go,
  saves,
}: {
  topic: Topic;
  node: number;
  params: URLSearchParams;
  go: Jump;
  saves: Saves;
}) {
  const data = news[topic.id],
    selected = readSelection(params.get("inspect"), data, node);
  const panel = useRef<HTMLDivElement>(null);
  const pick: Select = (mode, i) => {
    go({ inspect: mode + "-" + i, node: null, t: topic.id });
    if (panel.current && panel.current.getBoundingClientRect().top < -12)
      panel.current.scrollIntoView({ block: "start" });
  };
  const timeline = params.get("view") === "time";
  const view = { data, selected, pick };
  return (
    <div
      ref={panel}
      className="grid scroll-mt-4 grid-cols-[minmax(0,2.1fr)_minmax(328px,1fr)] items-start gap-5 xl:gap-6"
    >
      <section className={cn(card, "min-w-0 p-5 xl:p-6")}>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <h2 className={heading}>
              <Waypoints />
              {topic.name}
            </h2>
            <span className="text-[13px] text-muted-foreground">
              {data.articles.length} 篇报道 · {data.links.length} 条关联
            </span>
          </div>
          <div className="flex rounded-lg bg-[#f1f5f6] p-1">
            {[Network, History].map((Icon, i) => (
              <button
                key={i}
                onClick={() => go({ view: i ? "time" : null })}
                aria-pressed={timeline === !!i}
                className={cn(
                  "flex items-center gap-1.5 rounded-md px-3 py-1.5 text-[13px] font-medium text-[#607381]",
                  timeline === !!i && "bg-white text-primary shadow-sm",
                )}
              >
                <Icon size={15} />
                {i ? "时间轴" : "关系网络"}
              </button>
            ))}
          </div>
        </div>
        {timeline ? <TimeView {...view} /> : <NetworkView {...view} />}
        <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-1 text-[12px] text-[#627782] xl:text-[13px]">
          {!timeline && (
            <>
              <span className="inline-flex items-center gap-1.5">
                <span className="w-5 border-t-2 border-dashed border-[#6990df]" />
                跨期对照
              </span>
              <span className="inline-flex items-center gap-1">
                <ArrowDown size={15} className="text-primary" />
                同年先后
              </span>
            </>
          )}
          <span className="ml-auto">
            {timeline ? "点右侧关联标签查看对照" : "点新闻看摘要，点连线看依据"}{" "}
            · 时间先后不代表因果
          </span>
        </div>
      </section>
      <Compare
        {...view}
        saves={saves}
        read={(i) =>
          go({
            p: "story",
            t: topic.id,
            node: data.articles[i].story ?? null,
            angle: null,
            channel: null,
            viaGraph: i,
          })
        }
      />
      <section className={cn(card, "p-5 xl:p-6")}>
        <div className="flex items-center justify-between">
          <h2 className={heading}>
            <ChartNoAxesCombined />
            规律发现
          </h2>
          <span className="text-xs text-muted-foreground">
            基于图中 6 篇报道
          </span>
        </div>
        <div className="mt-3 divide-y divide-border">
          {data.findings.map((f, i) => (
            <button
              key={i}
              onClick={() => pick("finding", i)}
              aria-pressed={selected.mode === "finding" && selected.index === i}
              className={cn(
                "group flex w-full items-start gap-3 py-3.5 text-left last:pb-1",
                selected.mode === "finding" &&
                  selected.index === i &&
                  "text-primary",
              )}
            >
              <span className="mt-0.5 text-[16px] font-bold text-primary tabular-nums">
                0{i + 1}
              </span>
              <span className="flex-1">
                <span className="flex items-center justify-between gap-3 text-[16px] font-semibold group-hover:text-primary">
                  {f.title}
                  <span className="inline-flex shrink-0 items-center gap-1 text-[13px] font-medium text-primary">
                    查看 {f.ids.length} 篇报道
                    <ChevronRight size={14} />
                  </span>
                </span>
                <span className="mt-1.5 block text-[14px] leading-6 text-[#526974]">
                  {f.text}
                </span>
              </span>
            </button>
          ))}
        </div>
      </section>
      <Cycle topic={topic} />
    </div>
  );
}
