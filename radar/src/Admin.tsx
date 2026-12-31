import { useState } from "react";
import {
  ArrowLeft,
  ThumbsUp,
  ThumbsDown,
  Check,
  Star,
  ArrowDownToLine,
  ChevronRight,
  UsersRound,
  Undo2,
} from "lucide-react";
import { Button } from "./components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
} from "./components/ui/dialog";
import { card, Hint } from "./Charts";
import { Tag } from "./Board";
import { topics } from "./data";
import { agents, records, feedbackFor, type Vote } from "./feedback";
import { moderate, useDemo } from "./useDemo";
import { cn } from "./lib/utils";

type Row = ReturnType<typeof records>;
function Decision({ row }: { row: Row }) {
  const { policy, t } = row;
  if (policy)
    return (
      <div className="flex items-center gap-2">
        <span
          className={cn(
            "inline-flex items-center gap-1 text-sm font-medium",
            policy === 1 ? "text-primary" : "text-[#aa6440]",
          )}
        >
          <Check size={15} />
          {policy === 1 ? "已精选" : "已降权"}
        </span>
        <Button
          size="sm"
          variant="ghost"
          className="px-2! text-xs text-muted-foreground"
          onClick={() => moderate(t, policy)}
        >
          <Undo2 />
          撤销
        </Button>
      </div>
    );
  return (
    <div className="flex items-center gap-1">
      <Button
        variant="ghost"
        size="sm"
        className="text-sm text-primary"
        onClick={() => moderate(t, 1)}
      >
        <Star />
        精选
      </Button>
      <Button
        variant="ghost"
        size="sm"
        className="text-sm text-muted-foreground hover:bg-orange-50 hover:text-orange-700"
        onClick={() => moderate(t, -1)}
      >
        <ArrowDownToLine />
        降权
      </Button>
    </div>
  );
}

function Mark({ vote }: { vote: Vote }) {
  return vote === 1 ? (
    <span className="inline-flex items-center gap-1.5 text-sm text-primary">
      <ThumbsUp size={15} />
      点赞
    </span>
  ) : (
    <span className="inline-flex items-center gap-1.5 text-sm text-[#ce644c]">
      <ThumbsDown size={15} />
      点踩
    </span>
  );
}

const columns =
  "grid items-center gap-x-3 gap-y-3 grid-cols-[62px_62px_minmax(0,1fr)] sm:grid-cols-[minmax(0,1fr)_60px_60px_84px_150px] lg:grid-cols-[minmax(0,1fr)_95px_95px_170px_165px] xl:grid-cols-[minmax(0,1fr)_115px_115px_210px_180px]";
export function Admin({ agent }: { agent: number }) {
  const demo = useDemo();
  const [tab, setTab] = useState(0);
  const [filter, setFilter] = useState("");
  const [article, setArticle] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const rows = topics.map((t) => records(t, demo));
  const current = rows.find((r) => r.t.id === article);
  const interactive = agents.some((a) => a.name === filter);
  const people = Array.from(
    new Set([
      ...agents.map((a) => a.name),
      ...rows.flatMap((r) => r.votes.map((v) => v.name)),
    ]),
  );
  const matching = rows.filter(
    (r) => !filter || r.votes.some((v) => v.name === filter),
  );
  const kind = (r: Row) =>
    filter
      ? r.votes.find((v) => v.name === filter)?.vote || 0
      : Math.sign(r.up - r.down);
  const grouped = [
    matching,
    matching.filter((r) => kind(r) === 1),
    matching.filter((r) => kind(r) === -1),
  ];
  const sorted = [...grouped[tab]].sort((a, b) =>
    tab === 1 ? b.up - a.up : tab === 2 ? b.down - a.down : 0,
  );
  function byPerson(name: string) {
    setArticle("");
    setFilter(name);
    setTab(0);
    window.scrollTo(0, 0);
  }
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-4 py-7 lg:py-9">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-[28px] font-bold">反馈管理</h1>
            <span className="rounded-md border border-[#cddfdf] px-1.5 py-0.5 text-xs text-[#68818a]">
              本地反馈
            </span>
          </div>
          <p className="mt-2 text-sm leading-6 text-[#586e78]">
            查看当前新闻收到的反馈。精选和降权会调整所有代理人的推荐顺序，保留原始热度。
          </p>
        </div>
        <Button
          variant="outline"
          className="rounded-lg border-border"
          onClick={() => (location.hash = "p=rank&agent=" + agent)}
        >
          <ArrowLeft />
          返回{agents[agent].name}的首页
        </Button>
      </div>
      <section className={cn(card, "overflow-hidden")}>
        <div className="flex flex-wrap items-center justify-between gap-3 p-4 sm:px-6">
          <div className="flex flex-wrap items-center gap-0 sm:gap-3">
            {["全部新闻", "Good Case", "Bad Case"].map((title, i) => (
              <button
                key={i}
                aria-pressed={tab === i}
                onClick={() => setTab(i)}
                className={cn(
                  "inline-flex h-9 items-center gap-1.5 rounded-lg px-1.5 text-[12px] font-semibold sm:px-3 sm:text-[15px]",
                  tab === i
                    ? i === 2
                      ? "bg-[#fff1ed] text-[#bf5036]"
                      : "bg-[#e2f7f2] text-primary"
                    : "text-[#63747e] hover:bg-secondary",
                )}
              >
                {i === 1 ? (
                  <ThumbsUp size={15} />
                ) : i === 2 ? (
                  <ThumbsDown size={15} />
                ) : null}
                {title}
                <span className="hidden text-xs tabular-nums sm:inline">
                  {grouped[i].length}
                </span>
              </button>
            ))}
            <Hint text="全部代理人视角下，赞多于踩归为 Good Case，踩多于赞归为 Bad Case。持平仅进全部。筛选个人后按本人赞踩分类，数字仍为全员总计。分类不会自动改变推荐。" />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {interactive && (
              <Button
                variant="ghost"
                className="text-primary"
                size="sm"
                onClick={() => setHistoryOpen(true)}
              >
                个人记录
              </Button>
            )}
            <label className="flex items-center gap-2 rounded-lg border border-input px-3 text-sm text-[#4c6371]">
              <UsersRound size={16} />
              <select
                aria-label="筛选代理人"
                className="h-9 cursor-pointer bg-white"
                value={filter}
                onChange={(e) => byPerson(e.target.value)}
              >
                <option value="">全部代理人</option>
                {people.map((a) => (
                  <option key={a}>{a}</option>
                ))}
              </select>
            </label>
          </div>
        </div>
        <div
          className={cn(
            columns,
            "hidden border-y border-border bg-[#f7fafb] px-6 py-3 text-[13px] font-medium text-muted-foreground sm:grid",
          )}
        >
          <span>热点新闻</span>
          <span className="text-center">点赞人数</span>
          <span className="text-center">点踩人数</span>
          <span className="text-center">
            {filter ? filter + "的反馈" : "反馈人员"}
          </span>
          <span className="pl-2">推荐设置</span>
        </div>
        <div className="divide-y divide-border">
          {!sorted.length && (
            <div className="flex min-h-60 flex-col items-center justify-center gap-3 text-sm text-muted-foreground">
              暂无符合条件的反馈
              <Button variant="outline" onClick={() => byPerson("")}>
                查看全部新闻
              </Button>
            </div>
          )}
          {sorted.map((row) => {
            const { t, votes, up, down } = row;
            return (
              <div
                key={t.id}
                className={cn(
                  columns,
                  "px-4 py-4 transition-colors hover:bg-[#fbfdfd] sm:px-6",
                )}
              >
                <button
                  onClick={() => setArticle(t.id)}
                  className="col-span-3 text-left hover:text-primary sm:col-span-1"
                >
                  <span className="block text-[15px] leading-6 font-semibold xl:text-base">
                    {t.title}
                  </span>
                  <span className="mt-1.5 flex items-center gap-3 text-[12px] text-muted-foreground">
                    <Tag topic={t} />
                    {t.source} · {t.time}
                  </span>
                </button>
                <button
                  className="flex items-center gap-2 font-semibold text-primary sm:justify-center"
                  onClick={() => setArticle(t.id)}
                  aria-label={"查看点赞反馈 " + t.name}
                >
                  <ThumbsUp size={16} />
                  {up}
                </button>
                <button
                  className="flex items-center gap-2 font-semibold text-[#d17159] sm:justify-center"
                  onClick={() => setArticle(t.id)}
                  aria-label={"查看点踩反馈 " + t.name}
                >
                  <ThumbsDown size={16} />
                  {down}
                </button>
                <button
                  className="inline-flex items-center justify-center gap-1.5 text-sm text-slate-600 hover:text-primary max-sm:justify-self-end"
                  onClick={() => setArticle(t.id)}
                >
                  {filter ? (
                    <Mark
                      vote={votes.find((v) => v.name === filter)!.vote as Vote}
                    />
                  ) : (
                    <>
                      <span className="hidden -space-x-1 xl:flex">
                        {votes.slice(0, 3).map((v, i) => (
                          <span
                            key={v.name}
                            className={cn(
                              "grid size-7 place-items-center rounded-full border-2 border-white text-xs font-semibold",
                              agents.find((a) => a.name === v.name)?.color ||
                                [
                                  "bg-[#e9edfe] text-[#616fb0]",
                                  "bg-[#dcf3ef] text-[#2d8578]",
                                  "bg-[#ffefd9] text-[#ad7d46]",
                                ][i],
                            )}
                          >
                            {v.name[0]}
                          </span>
                        ))}
                      </span>
                      {votes.length} 人
                    </>
                  )}
                  <ChevronRight size={14} />
                </button>
                <div className="max-sm:col-span-3">
                  <Decision row={row} />
                </div>
              </div>
            );
          })}
        </div>
      </section>
      <Dialog
        open={!!current}
        onOpenChange={(v) => {
          if (!v) setArticle("");
        }}
      >
        <DialogContent className="max-h-[88dvh] overflow-y-auto rounded-2xl border-border sm:max-w-lg">
          <DialogTitle className="pr-5 leading-7">
            {current?.t.title}
          </DialogTitle>
          <DialogDescription>
            反馈明细 · 点姓名查看该代理人的本地反馈
          </DialogDescription>
          {current && (
            <>
              <div className="grid grid-cols-2 gap-3">
                {([1, -1] as const).map((v) => (
                  <div
                    key={v}
                    className={cn(
                      "rounded-xl p-3",
                      v === 1 ? "bg-[#f0faf7]" : "bg-[#fff6f1]",
                    )}
                  >
                    <div className="flex items-center gap-2">
                      <Mark vote={v} />
                      <span className="text-sm font-medium">
                        {v === 1 ? current.up : current.down}
                      </span>
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                      {current.votes
                        .filter((a) => a.vote === v)
                        .map(({ name }) => (
                          <button
                            key={name}
                            onClick={() => byPerson(name)}
                            className="rounded-md border border-border bg-white px-2 py-1 text-sm text-[#465c66] hover:border-primary hover:text-primary"
                          >
                            {name}
                          </button>
                        ))}
                    </div>
                  </div>
                ))}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-1 border-t border-border pt-3 text-sm text-muted-foreground">
                推荐设置
                <Decision row={current} />
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
      <Dialog open={historyOpen} onOpenChange={setHistoryOpen}>
        <DialogContent className="max-h-[85vh] overflow-y-auto rounded-2xl border-border sm:max-w-lg">
          <DialogTitle>{filter}的反馈记录</DialogTitle>
          <DialogDescription>
            同一条新闻只保留最后一次反馈。
          </DialogDescription>
          <div className="divide-y divide-border">
            {feedbackFor(filter, demo).map(({ id, title, date, vote }) => (
              <div key={id} className="flex items-center gap-3 py-3 text-sm">
                <span className="flex-1">
                  <span className="mb-1 block text-xs text-muted-foreground">
                    {date}
                  </span>
                  {title}
                </span>
                <Mark vote={vote} />
              </div>
            ))}
            {!feedbackFor(filter, demo).length && <p>暂无反馈</p>}
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
