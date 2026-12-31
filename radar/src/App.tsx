import { HotPreview, HotspotGraph } from "./HotspotGraph";
import { feed, captured, recent } from "./feed";
import { samples } from "./data";
import { NewsGraph, NewsPreview } from "./NewsGraph";
import { news } from "./news";
import { Admin } from "./Admin";
import { RoleMenu } from "./FeedbackControls";
import { agents, recommendations } from "./feedback";
import { useDemo } from "./useDemo";
import { Toaster } from "./components/ui/sonner";
import { useState, useEffect } from "react";
import {
  Search,
  Bookmark,
  ChartNoAxesCombined,
  Network,
  Sprout,
  CalendarDays,
  ChevronRight,
  ArrowLeft,
  ArrowUpRight,
  Clock3,
} from "lucide-react";
import {
  Dialog,
  DialogTitle,
  DialogDescription,
  DialogContent,
} from "./components/ui/dialog";
import { Button } from "./components/ui/button";
import {
  Board,
  Categories,
  Filters,
  Segments,
  Save,
  Tag,
  Empty,
  type Jump,
  type Saves,
} from "./Board";
import { Cycle, card, kinds } from "./Charts";
import { SourcePage } from "./Sources";
import { Story, StoryPreview } from "./Story";
import { topics, allNodes, categories, type Topic } from "./data";
import { cn } from "./lib/utils";

const container = "mx-auto w-[93%] max-w-[1320px] sm:w-[92%] 2xl:w-[90%]";
const nav = [
  { id: "rank", title: "热点排行", icon: ChartNoAxesCombined },
  { id: "ever", title: "长青话题", icon: Sprout },
  { id: "map", title: "关联图谱", icon: Network },
  { id: "saved", title: "我的收藏", icon: Bookmark },
];

function Header({
  index,
  page,
  go,
  search,
  count,
}: {
  index: number;
  page: string;
  go: Jump;
  search: () => void;
  count: number;
}) {
  return (
    <header className="relative z-10 border-b border-[#e2ecec] bg-white">
      <div
        className={cn(
          container,
          "flex h-[62px] items-center justify-between gap-2 lg:gap-5 lg:h-[72px]",
        )}
      >
        <a
          href={
            page === "admin"
              ? "#p=admin&agent=" + index
              : "#p=rank&agent=" + index
          }
          className="flex shrink-0 items-center gap-2 text-[21px] font-bold tracking-[-.4px] text-[#112f35] sm:text-[23px]"
        >
          <svg width="39" height="39" viewBox="0 0 42 42" aria-hidden="true">
            <defs>
              <linearGradient id="logo" x2="1" y2="1">
                <stop stopColor="#15c8a3" />
                <stop offset="1" stopColor="#008575" />
              </linearGradient>
            </defs>
            <rect
              x="1"
              y="1"
              width="40"
              height="40"
              rx="13"
              fill="url(#logo)"
            />
            <path
              d="M7 23H14L18.5 12L23.5 30L27.5 20H35"
              fill="none"
              stroke="white"
              strokeWidth="3"
              strokeLinejoin="round"
              strokeLinecap="round"
            />
            <circle cx="31" cy="11" r="2.5" fill="#acffe3" />
          </svg>
          健闻雷达
        </a>
        {page === "admin" ? (
          <span className="hidden flex-1 border-l border-border pl-5 text-base font-medium text-muted-foreground sm:block">
            管理员后台
          </span>
        ) : (
          <nav className="hidden h-full flex-1 items-center gap-2 md:flex lg:ml-3 lg:gap-5 xl:ml-8 xl:gap-8">
            {nav.slice(0, 3).map(({ icon: Icon, title, id }) => (
              <button
                key={id}
                onClick={() => go({ p: id, node: null })}
                aria-current={page === id ? "page" : undefined}
                className={cn(
                  "relative flex h-full shrink-0 items-center gap-1.5 px-1 text-[14px] lg:text-[15px] font-medium hover:text-primary xl:text-base",
                  page === id
                    ? "font-semibold text-primary after:absolute after:inset-x-0 after:bottom-0 after:h-[3px] after:rounded-t after:bg-primary"
                    : "text-[#596976]",
                )}
              >
                <Icon size={18} strokeWidth={2} />
                {title}
              </button>
            ))}
          </nav>
        )}
        <div className="flex items-center gap-2 lg:gap-4 xl:gap-5">
          {page !== "admin" && (
            <>
              <button
                aria-label="搜索新闻、话题"
                onClick={search}
                className="flex h-10 items-center gap-2.5 rounded-xl border border-[#e7edef] bg-[#f6f8f9] px-3 text-[13px] whitespace-nowrap text-[#85949e] hover:border-primary/30 sm:w-48 md:w-auto lg:w-48 xl:w-[235px]"
              >
                <Search size={17} />
                <span className="hidden sm:block sm:flex-1 sm:text-left md:hidden lg:block">
                  搜索新闻、话题
                </span>
                <kbd className="hidden rounded border border-[#dfe6e9] bg-white px-1.5 font-sans text-xs leading-5 lg:block">
                  ⌘ K
                </kbd>
              </button>
              <div className="hidden h-5 w-px bg-border md:block" />
              <button
                aria-label="我的收藏"
                onClick={() => go({ p: "saved" })}
                className={cn(
                  "hidden items-center gap-2 text-[15px] font-medium whitespace-nowrap hover:text-primary md:flex",
                  page === "saved" ? "text-primary" : "text-[#4e616f]",
                )}
              >
                <Bookmark size={18} />
                <span className="hidden lg:inline">我的收藏</span>
                {count > 0 && (
                  <span className="rounded-md bg-accent px-1.5 text-xs leading-5 text-primary">
                    {count}
                  </span>
                )}
              </button>
            </>
          )}{" "}
          <RoleMenu index={index} admin={page === "admin"} />
        </div>
      </div>
      {page !== "admin" && (
        <nav className="flex justify-around md:hidden">
          {nav.map(({ title, id }) => (
            <button
              key={id}
              className={cn(
                "border-b-2 border-transparent px-1 py-3 text-sm",
                id === page && "border-primary font-semibold text-primary",
              )}
              onClick={() => go({ p: id, node: null })}
            >
              {title}
            </button>
          ))}
        </nav>
      )}
    </header>
  );
}
function Backdrop() {
  return (
    <div className="pointer-events-none absolute inset-x-0 top-0 h-[318px] overflow-hidden bg-linear-to-b from-[#e6f6f3] via-[#edf7f6] to-transparent">
      <svg
        viewBox="0 0 1440 270"
        preserveAspectRatio="none"
        className="absolute top-0 h-[240px] w-full opacity-80"
      >
        <defs>
          <linearGradient id="wave">
            <stop stopColor="#6ed1be" stopOpacity="0" />
            <stop offset=".48" stopColor="#75d8c2" stopOpacity=".33" />
            <stop offset="1" stopColor="#71bcd3" stopOpacity=".14" />
          </linearGradient>
        </defs>
        {Array.from({ length: 22 }, (_, i) => (
          <path
            key={i}
            d={`M220 ${30 + i * 6} C520 ${280 - i * 5} 660 ${-120 + i * 10} 955 ${48 + i * 3} S1275 ${154 - i * 9} 1500 ${-36 + i * 7}`}
            stroke="url(#wave)"
            strokeWidth=".85"
            fill="none"
          />
        ))}
      </svg>
    </div>
  );
}
// A shared index keeps search, favourites, and the evergreen library on the same nodes.
const entries = topics.flatMap((t) => [
  { t, node: -1, title: t.title, id: t.id },
  ...news[t.id].articles.flatMap((item, i) =>
    item.story === undefined
      ? [{ t, node: 6 + i, title: item.title, id: item.id }]
      : [],
  ),
  ...allNodes(t).flatMap((item, node) => ({
    t,
    node,
    title: item.title,
    id: t.id + "-" + node,
  })),
]);
function entryTarget({
  t,
  node,
}: Pick<(typeof entries)[number], "t" | "node">): Parameters<Jump>[0] {
  if (node >= 6)
    return {
      p: "map",
      t: t.id,
      node: null,
      inspect: "article-" + (node - 6),
      view: null,
      returnStory: null,
    };
  return {
    p: node < 2 ? "story" : "resource",
    t: t.id,
    node: node < 0 ? null : node,
    angle: null,
    channel: null,
  };
}
function EntryList({
  list,
  go,
  saves,
}: {
  list: typeof entries;
  go: Jump;
  saves?: Saves;
}) {
  return (
    <div className="divide-y divide-border">
      {list.map(({ t, node, title, id }) => (
        <div key={id} className="flex items-center gap-2 py-3.5">
          <button
            onClick={() => go(entryTarget({ t, node }))}
            className="flex flex-1 items-center justify-between gap-3 text-left hover:text-primary"
          >
            <span className="space-y-1">
              <span className="block text-xs text-muted-foreground">
                {node === -1
                  ? "热点新闻"
                  : node >= 6
                    ? "历史热点"
                    : kinds[Math.floor(node / 2)]}{" "}
                · {t.name}{" "}
                {node >= 6
                  ? news[t.id].articles[node - 6]?.date
                  : allNodes(t)[node]?.date}
              </span>
              <span className="block text-[15px] leading-6 font-medium">
                {title}
              </span>
            </span>
            <ChevronRight
              size={16}
              className="shrink-0 text-muted-foreground"
            />
          </button>
          {saves && <Save {...saves} id={id} label={title} />}
        </div>
      ))}
    </div>
  );
}
function SearchBox({
  open,
  setOpen,
  go,
}: {
  open: boolean;
  setOpen: (v: boolean) => void;
  go: Jump;
}) {
  const [term, setTerm] = useState("");
  const filtered = term.trim()
    ? entries
        .filter(({ t, title, node }) =>
          [
            t.name,
            node === -1
              ? t.hot?.points.map((p) => p.label + " " + p.title).join(" ")
              : "",
            title,
            categories[t.cat],
            node >= 6 ? news[t.id].articles[node - 6].source : t.source,
            allNodes(t)[node]?.name,
            node >= 6
              ? news[t.id].articles[node - 6]?.date
              : allNodes(t)[node]?.date,
          ]
            .join(" ")
            .includes(term.trim()),
        )
        .filter(
          (entry, i, list) =>
            !feed ||
            entry.node === -1 ||
            list.findIndex((other) => other.title === entry.title) === i,
        )
        .sort((a, b) => Number(a.node !== -1) - Number(b.node !== -1))
    : entries.filter((e) => e.node === -1).slice(0, 5);
  const jump: Jump = (p) => {
    go(p);
    setOpen(false);
  };
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="block rounded-2xl border-border sm:max-w-xl">
        <DialogTitle>搜索新闻、话题</DialogTitle>
        <DialogDescription className="sr-only">
          搜索热点、历史报道与长青话题
        </DialogDescription>
        <div className="mt-5 flex items-center gap-2 rounded-lg border border-input px-3 focus-within:border-primary">
          <Search size={18} className="text-muted-foreground" />
          <input
            aria-label="关键词"
            type="search"
            className="h-11 flex-1 outline-none"
            value={term}
            onChange={(e) => setTerm(e.target.value)}
            placeholder={
              feed
                ? "输入标题、分类或平台名称"
                : "试试「流感」「医保」或「2025-12」"
            }
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.nativeEvent.isComposing &&
                filtered.length
              )
                jump(entryTarget(filtered[0]));
            }}
          />
        </div>
        <p className="mt-5 text-xs font-medium text-primary">
          {term.trim() ? "找到 " + filtered.length + " 条结果" : "热门搜索"}
        </p>
        <div className="max-h-[51vh] overflow-y-auto">
          {filtered.length ? (
            <EntryList list={filtered} go={jump} />
          ) : (
            <p className="py-8 text-center text-sm text-muted-foreground">
              换个关键词试试
            </p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

function Resource({
  topic,
  node,
  go,
  saves,
}: {
  topic: Topic;
  node: number;
  go: Jump;
  saves: Saves;
}) {
  const item = allNodes(topic)[node];
  return (
    <section className={cn(card, "p-7")}>
      <div className="flex items-center justify-between">
        <Tag topic={topic} />
        <Save {...saves} label={item.title} id={topic.id + "-" + node} />
      </div>
      <h2 className="mt-2 text-xl font-semibold">{item.title}</h2>
      <p className="mt-3 text-base leading-7 text-muted-foreground">
        {item.reason}
      </p>
      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-5">
        <button
          className="text-primary hover:underline"
          onClick={() => go(entryTarget({ t: topic, node: -1 }))}
        >
          关联新闻 · {topic.title} ↗
        </button>
        <Button onClick={() => go({ p: "map", t: topic.id, node: null })}>
          <Network />
          查看新闻关系
        </Button>
      </div>
    </section>
  );
}
const storageKey = (index: number) =>
  feed
    ? "radar-easel-saved-" + index
    : index
      ? "zhijian-saved-v1-" + index
      : "zhijian-saved-v1";
const seasons = ["全部时段", "春季", "夏季", "秋季", "冬季", "全年"];
export default function App() {
  const [hash, setHash] = useState(location.hash);
  const [search, setSearch] = useState(false);
  const demo = useDemo();
  const [library, setLibrary] = useState<Record<string, string[]>>(() => {
    try {
      return Object.fromEntries(
        agents.map((a, i) => [
          a.name,
          JSON.parse(localStorage.getItem(storageKey(i)) || "[]"),
        ]),
      );
    } catch {
      return {};
    }
  });
  useEffect(() => {
    const update = () => setHash(location.hash);
    const open = (e: KeyboardEvent) => {
      if (
        !location.hash.includes("p=admin") &&
        (e.metaKey || e.ctrlKey) &&
        e.key.toLowerCase() === "k"
      ) {
        e.preventDefault();
        setSearch(true);
      }
    };
    window.addEventListener("hashchange", update);
    window.addEventListener("keydown", open);
    return () => {
      window.removeEventListener("hashchange", update);
      window.removeEventListener("keydown", open);
    };
  }, []);
  const params = new URLSearchParams(hash.slice(1));
  const requested = params.get("t")?.trim();
  const sample = feed && samples.find((t) => t.id === requested);
  const topicId =
    sample && requested === "flu"
      ? topics.find((t) => t.title.includes("流感"))?.id
      : requested;
  const page =
    params.get("p") === "admin"
      ? "admin"
      : params.get("p") === "resource"
        ? "resource"
        : params.get("p") === "story"
          ? "story"
          : nav.find((n) => n.id === params.get("p"))?.id || "rank";
  const int = (name: string, len: number, fallback = 0) => {
    const i = Number(params.get(name) ?? fallback);
    return Number.isInteger(i) && i >= 0 && i < len ? i : fallback;
  };
  const index = int("agent", agents.length);
  const name = agents[index].name;
  const saved = (library[name] || []).filter((id) =>
    entries.some((e) => e.id === id),
  );
  const saves = {
    saved,
    toggle: (id: string) => {
      const next = saved.includes(id)
        ? saved.filter((v) => v !== id)
        : [id, ...saved];
      setLibrary({ ...library, [name]: next });
      try {
        localStorage.setItem(storageKey(index), JSON.stringify(next));
      } catch {
        /* In-memory fallback */
      }
    },
  };
  const range = int("range", 3),
    cat =
      page === "ever"
        ? int("everCat", categories.length)
        : int("cat", categories.length, -1),
    season = int("season", seasons.length),
    node = feed
      ? page === "resource"
        ? 4
        : -1
      : int("node", page === "story" ? 2 : 6, -1),
    ascending = cat !== -1 && params.get("sort") === "asc",
    audience = params.get("audience") || "";
  const go: Jump = (patch) => {
    const q = new URLSearchParams(params);
    if (
      patch.p === "map" ||
      (page === "map" && patch.t && patch.t !== topic.id)
    ) {
      q.delete("inspect");
      if (page !== "map") q.delete("view");
    }
    if (patch.p) q.delete("viaGraph");
    if (feed && patch.p && patch.p !== "map" && !("viaGraph" in patch)) {
      q.delete("inspect");
      q.delete("view");
    }
    if (patch.p && patch.p !== page) {
      if (page !== "story" && page !== "map" && page !== "resource")
        q.set("from", page);
      if (
        patch.p === "map" &&
        page === "story" &&
        (!patch.t || patch.t === topicId)
      ) {
        q.set("returnStory", String(node));
      } else q.delete("returnStory");
      if (patch.p !== "story" && patch.p !== "map") {
        q.delete("angle");
        q.delete("channel");
      }
    }
    Object.entries(patch).forEach(([k, v]) => {
      if (v === null || v === "") q.delete(k);
      else q.set(k, String(v));
    });
    if (page === "story" && !patch.p && patch.node === undefined) {
      try {
        history.replaceState(null, "", "#" + q.toString());
        setHash(location.hash);
        return;
      } catch {
        /* fall back to normal navigation on restrictive file origins */
      }
    }
    location.hash = q.toString();
  };
  useEffect(() => {
    window.scrollTo(0, 0);
    setSearch(false);
  }, [page, index, page === "story" ? topicId + "-" + node : ""]);
  const ranked = recommendations(name, demo, range);
  const reasons = new Map(ranked.map(({ t, reason }) => [t.id, reason]));
  const items = (
    cat === -1
      ? ranked.map((r) => r.t)
      : [...topics].sort(
          (a, b) => (ascending ? 1 : -1) * (a.heat[range] - b.heat[range]),
        )
  ).filter(
    (t) =>
      (!t.hot || recent(t.hot, range).length > 0) &&
      demo.votes[name]?.[t.id] !== -1 &&
      (cat <= 0 || cat === t.cat) &&
      (!audience || audience === t.audience),
  );
  const topic =
    (page === "rank" ? items : topics).find((t) => t.id === topicId) ||
    (feed && page === "map" && requested && topics[0]) ||
    items[0] ||
    topics[0];
  const ever = entries
    .filter(
      (e) =>
        e.node >= 4 &&
        e.node < 6 &&
        (!season || e.t.season === seasons[season]) &&
        (!cat || e.t.cat === cat),
    )
    .filter(
      (e, i, all) => !feed || all.findIndex((o) => o.title === e.title) === i,
    );
  const everGo: Jump = (patch) => {
    const { cat, ...rest } = patch;
    go({ ...rest, everCat: cat ?? 0 });
  };
  const unavailable = !!(
    feed &&
    requested &&
    !topics.some((t) => t.id === topicId)
  );
  const returnStory =
    page === "map" && params.has("returnStory") && !unavailable;
  const returnMap = page === "story" && params.has("viaGraph");
  const back = () =>
    returnMap
      ? go({
          p: "map",
          node: null,
          t: topic.id,
          inspect: feed
            ? params.get("inspect")
            : "article-" + int("viaGraph", 6),
          view: params.get("view"),
          returnStory: null,
          viaGraph: null,
        })
      : returnStory
        ? go({ p: "story", t: topic.id, node: int("returnStory", 2, -1) })
        : go({ p: from.id, node: null });
  const from =
    nav.find((n) => n.id === params.get("from") && n.id !== "map") || nav[0];
  if (
    feed &&
    (params.get("p") === "source" ||
      (unavailable && (page === "story" || page === "resource")))
  ) {
    return (
      <main className={cn(card, "mx-auto mt-16 max-w-lg space-y-4 p-7")}>
        <h1 className="text-xl font-semibold">本期热榜未收录这条内容</h1>
        <a className="mr-4 text-primary" href="#p=rank">
          返回热点排行
        </a>
        {(sample || params.get("p") === "source") && (
          <a className="text-primary" href={"?demo=1" + hash}>
            查看原示例 ↗
          </a>
        )}
      </main>
    );
  }
  if (!feed && params.get("p") === "source") {
    const id = params.get("id");
    for (const t of topics) {
      const article = news[t.id].articles.find((a) => a.id === id);
      if (article) return <SourcePage topic={t} article={article} />;
    }
    return (
      <main className="p-10">
        未找到这篇模拟报道。
        <a href="#p=rank" className="text-primary">
          返回热点排行
        </a>
      </main>
    );
  }
  return (
    <>
      <Toaster
        position="bottom-center"
        toastOptions={{
          classNames: {
            toast: "rounded-xl! border-border! text-sm! font-sans! shadow-lg!",
            actionButton: "bg-primary! text-white!",
          },
        }}
      />
      <Header
        index={index}
        page={page === "resource" ? "ever" : page === "story" ? from.id : page}
        count={saved.length}
        search={() => setSearch(true)}
        go={go}
      />
      <main className="relative min-h-screen">
        <Backdrop />
        <div className={cn(container, "relative pb-6")}>
          {page === "admin" ? (
            <Admin agent={index} />
          ) : page === "story" ? (
            <Story
              {...{ topic, node, go, saves, back, name }}
              angle={int("angle", 2)}
              channel={int("channel", 3)}
              backLabel={returnMap ? "关联图谱" : from.title}
            />
          ) : (
            <>
              <div className="flex min-h-[88px] flex-wrap items-center justify-between gap-4 py-5 sm:py-6 lg:min-h-[116px]">
                <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                  {(page === "resource" || page === "map") && (
                    <Button
                      size="icon-sm"
                      variant="outline"
                      className="border-input"
                      title={"返回" + (returnStory ? "新闻详情" : from.title)}
                      onClick={back}
                    >
                      <ArrowLeft />
                    </Button>
                  )}
                  <h1 className="text-[26px] font-bold tracking-tight sm:text-[30px]">
                    {
                      {
                        rank: "热点排行",
                        map: "关联图谱",
                        resource: node >= 4 ? "长青话题" : "相关议题",
                        ever: "长青话题",
                        saved: "我的收藏",
                      }[page]
                    }
                  </h1>
                  {page === "rank" ? (
                    <div className="flex flex-wrap items-center gap-3 text-[13px] text-[#60767c] sm:text-[14px]">
                      <span className="hidden h-5 w-px bg-[#cbdeda] sm:block" />
                      <span className="flex items-center gap-2">
                        <CalendarDays size={16} />
                        {feed ? captured.slice(0, 10) : "12月30日 周三"}
                      </span>
                      <span className="flex items-center gap-2">
                        <i className="size-1.5 rounded-full bg-[#0fb48b] ring-3 ring-[#d2f3e9]" />
                        {feed ? captured.slice(-5) + " 采集" : "10:30 更新"}
                      </span>
                      <span className="rounded-md border border-[#cddfdf] px-1.5 py-0.5 text-xs text-[#778e93]">
                        {feed ? "Easel · " + items.length + " 条" : "模拟数据"}
                      </span>
                    </div>
                  ) : page === "map" ? (
                    <span className="flex items-center gap-2 text-sm text-[#597578]">
                      {feed ? captured + " 采集" : "2024 — 2026"}
                      <span className="rounded-md border border-[#cddfdf] px-1.5 py-0.5 text-xs">
                        {feed ? "Easel 热榜" : "模拟新闻"}
                      </span>
                    </span>
                  ) : page === "resource" ? null : (
                    <span className="text-sm text-[#60767c]">
                      {page === "ever"
                        ? feed
                          ? "从本期热点延伸的创作问题"
                          : "按适用季节，回看可反复关注的问题"
                        : "保存在当前浏览器 · " + saved.length + " 条"}
                    </span>
                  )}
                </div>
                {page === "rank" ? (
                  <Filters
                    name={name}
                    range={range}
                    go={go}
                    audience={audience}
                  />
                ) : page === "ever" ? (
                  <Segments
                    value={season}
                    options={seasons}
                    change={(i) => everGo({ season: i, cat: 0 })}
                  />
                ) : page === "map" ? (
                  <select
                    className="w-full max-w-full truncate rounded-lg border border-input bg-white px-3 py-2.5 text-sm sm:w-80"
                    aria-label="切换新闻专题"
                    value={topic.id}
                    onChange={(e) =>
                      go({ t: e.target.value, node: null, returnStory: null })
                    }
                  >
                    {topics.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.hot ? t.title : t.name}
                      </option>
                    ))}
                  </select>
                ) : null}
              </div>
              {page === "rank" && (
                <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(0,1.88fr)_minmax(348px,1fr)] xl:gap-6">
                  <Board
                    allHidden={topics.every(
                      (t) => demo.votes[name]?.[t.id] === -1,
                    )}
                    name={name}
                    reasons={reasons}
                    {...{ cat, range, ascending, items, topic, go }}
                    {...saves}
                  />
                  {!!items.length && (
                    <aside
                      id="analysis"
                      className="hidden min-w-0 scroll-mt-3 gap-5 lg:grid"
                    >
                      {topic.hot ? (
                        <HotPreview topic={topic} go={go} />
                      ) : (
                        <>
                          <NewsPreview topic={topic} go={go} />
                          <Cycle topic={topic} />
                        </>
                      )}
                      <StoryPreview topic={topic} go={go} />
                    </aside>
                  )}
                </div>
              )}
              {page === "map" && unavailable && (
                <div className="mb-4 flex flex-wrap items-center gap-2 text-sm text-[#546f75]">
                  {sample
                    ? "本期没有「" +
                      sample.name +
                      "」的上榜记录，当前显示热度最高的话题。"
                    : "这条热点已不在本期榜单中，当前显示热度最高的话题。"}
                  {sample && (
                    <a
                      className="font-medium text-primary hover:underline"
                      href={"?demo=1" + hash}
                    >
                      查看原示例 ↗
                    </a>
                  )}
                </div>
              )}
              {page === "map" && topic.hot && (
                <HotspotGraph
                  key={topic.id}
                  {...{ topic, params, go, saves }}
                />
              )}
              {page === "map" && !topic.hot && (
                <NewsGraph
                  key={topic.id}
                  {...{ topic, node, params, go, saves }}
                />
              )}
              {page === "resource" && (
                <Resource
                  {...{ topic, node: node >= 2 ? node : 4, go, saves }}
                />
              )}
              {page === "ever" && (
                <>
                  <section className={cn(card, "mb-5")}>
                    <Categories go={everGo} cat={cat} />
                  </section>
                  {ever.length ? (
                    <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
                      {ever.map(({ t, node, title, id }) => (
                        <article
                          key={id}
                          className={cn(
                            card,
                            "group relative flex flex-col p-5 sm:p-6",
                          )}
                        >
                          <div className="flex items-center gap-3">
                            <Tag topic={t} />
                            <span className="flex flex-1 items-center gap-1.5 text-[13px] text-muted-foreground">
                              <Clock3 size={14} />
                              {t.season}
                            </span>
                            <div className="relative z-10">
                              <Save {...saves} id={id} label={title} />
                            </div>
                          </div>
                          <button
                            className="mt-3 text-left text-lg leading-7 font-semibold after:absolute after:inset-0 group-hover:text-primary"
                            onClick={() => go(entryTarget({ t, node }))}
                          >
                            {title}
                          </button>
                          <p className="mt-2 mb-6 grow text-sm leading-6 text-muted-foreground">
                            {allNodes(t)[node].reason}
                          </p>
                          <span className="flex items-center justify-between border-t border-border pt-4 text-sm text-primary">
                            关联热点 · {t.name}
                            <ArrowUpRight size={16} />
                          </span>
                        </article>
                      ))}
                    </div>
                  ) : (
                    <Empty clear={() => everGo({ cat: 0, season: 0 })} />
                  )}
                </>
              )}
              {page === "saved" && (
                <section className={cn(card, "px-6 py-3")}>
                  {saved.length ? (
                    <EntryList
                      list={saved.flatMap((id) =>
                        entries.filter((e) => e.id === id),
                      )}
                      saves={saves}
                      go={go}
                    />
                  ) : (
                    <div className="flex h-72 flex-col items-center justify-center gap-4 text-muted-foreground">
                      <Bookmark size={32} />
                      <p>点击新闻或话题旁的收藏图标，稍后回来查看</p>
                      <Button onClick={() => go({ p: "rank" })}>
                        浏览热点
                      </Button>
                    </div>
                  )}
                </section>
              )}
            </>
          )}
          <footer className="mt-7 text-center text-[12px] leading-6 text-[#85949e]">
            健闻雷达 ·{" "}
            {feed
              ? "Easel 热榜归档 · " +
                captured +
                "（北京时间） · 平台内容未经独立核实，分类与创作角度仅供参考"
              : "原型演示　新闻、媒体与人物均为模拟，公开参考资料来自外部网站"}
            {!feed && (
              <a
                className="ml-2 text-primary"
                href={location.pathname + "#p=rank"}
              >
                返回 Easel 热榜
              </a>
            )}
          </footer>
        </div>
      </main>
      {search && <SearchBox open={search} setOpen={setSearch} go={go} />}
    </>
  );
}
