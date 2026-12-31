import { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  BookOpenText,
  Check,
  ChevronRight,
  CircleCheck,
  Copy,
  Lightbulb,
  Network,
  Sparkles,
  LoaderCircle,
  Link2,
  RotateCcw,
  UsersRound,
} from "lucide-react";
import { Feedback } from "./FeedbackControls";
import { Tag, Save, Segments, type Jump, type Saves } from "./Board";
import { card, heading } from "./Charts";
import { Button } from "./components/ui/button";
import { getBrief, type Topic } from "./data";
import {
  Dialog,
  DialogTrigger,
  DialogContent,
  DialogTitle,
  DialogDescription,
} from "./components/ui/dialog";
import { news, type Article } from "./news";
import { platforms, createGuide, readings } from "./guidance";
import { PublicLink, SourceLink } from "./Sources";
import { cn } from "./lib/utils";

export function StoryPreview({ topic, go }: { topic: Topic; go: Jump }) {
  const open = (angle: number) =>
    go({ p: "story", t: topic.id, node: null, angle, channel: null });
  return (
    <section className={cn(card, "p-5 sm:p-6")}>
      <div className="flex items-center justify-between gap-2">
        <h2 className={heading}>
          <Lightbulb />
          选题灵感
        </h2>
        <button
          className="flex items-center gap-1 text-[13px] text-primary hover:underline"
          onClick={() => open(0)}
        >
          查看详情
          <ArrowRight size={14} />
        </button>
      </div>
      <p className="mt-4 mb-2 text-sm text-muted-foreground">
        {topic.name} · 写给{topic.audience}
      </p>
      {getBrief(topic).angles.map((angle, i) => (
        <button
          key={angle.field}
          onClick={() => open(i)}
          className="flex w-full items-center gap-2.5 border-b border-border py-3 text-left text-[15px] font-medium last:border-none last:pb-0 hover:text-primary"
        >
          <span className="shrink-0 rounded-md bg-accent px-2 py-1 text-xs text-primary">
            {angle.field}
          </span>
          <span className="grow">{angle.question}</span>
          <ChevronRight size={15} className="shrink-0 text-muted-foreground" />
        </button>
      ))}
    </section>
  );
}

function GuideEditor({
  sample,
  storageKey,
}: {
  sample: string;
  storageKey: string;
}) {
  const editor = useRef<HTMLTextAreaElement>(null);
  const [draft, setDraft] = useState(() => {
    try {
      return sessionStorage.getItem(storageKey) ?? sample;
    } catch {
      return sample;
    }
  });
  const [copyState, setCopyState] = useState<"idle" | "copied" | "manual">(
    "idle",
  );
  const [confirm, setConfirm] = useState(false);
  const [temporary, setTemporary] = useState(false);
  const change = (value: string) => {
    setDraft(value);
    setCopyState("idle");
    setConfirm(false);
    try {
      if (value === sample) sessionStorage.removeItem(storageKey);
      else sessionStorage.setItem(storageKey, value);
    } catch {
      setTemporary(true);
    }
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(draft);
      setCopyState("copied");
    } catch {
      editor.current?.focus();
      editor.current?.select();
      setCopyState("manual");
    }
  };
  return (
    <>
      <div className="overflow-hidden rounded-xl border border-input bg-[#fbfdfd] focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/10">
        <textarea
          ref={editor}
          aria-label="创作指导内容"
          spellCheck={false}
          value={draft}
          onChange={(e) => change(e.target.value)}
          className="block h-[min(56vh,610px)] w-full resize-none p-5 text-[15px] leading-[1.8] text-[#223b42] outline-none"
        />
        <div className="flex items-center justify-between gap-3 px-4 pb-3 text-xs text-muted-foreground sm:px-5">
          <span>
            {draft === sample
              ? "可编辑 · 向下滚动查看参考链接"
              : temporary
                ? "仅当前页面保留"
                : "已暂存至当前标签页"}
          </span>
          <span>{Array.from(draft.trim()).length} 字符</span>
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        {confirm ? (
          <div className="flex items-center gap-1 text-sm">
            放弃修改？
            <Button
              variant="secondary"
              size="sm"
              onClick={() => change(sample)}
            >
              确定
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setConfirm(false)}>
              取消
            </Button>
          </div>
        ) : (
          <Button
            variant="ghost"
            className="px-1! text-muted-foreground"
            size="sm"
            disabled={draft === sample}
            onClick={() => setConfirm(true)}
          >
            <RotateCcw />
            恢复生成内容
          </Button>
        )}
        <Button
          size="lg"
          disabled={!draft.trim()}
          className="ml-auto min-w-32 rounded-lg"
          onClick={copy}
        >
          {copyState === "copied" ? (
            <>
              <Check />
              已复制，粘贴给内容 Agent
            </>
          ) : (
            <>
              <Copy />
              复制创作指导
            </>
          )}
        </Button>
      </div>
      <p
        className={cn(
          "text-sm text-primary",
          copyState !== "manual" && "sr-only",
        )}
        role="status"
      >
        {copyState === "manual" ? (
          "浏览器限制了自动复制，已选中指导内容。请使用系统复制。"
        ) : copyState === "copied" ? (
          <span className="sr-only">已复制创作指导</span>
        ) : null}
      </p>
    </>
  );
}

function GenerateGuide({
  topic,
  article,
  angle,
  channel,
  storageKey,
}: {
  topic: Topic;
  article: Article;
  angle: number;
  channel: number;
  storageKey: string;
}) {
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState("");
  const choice = getBrief(topic).angles[angle];
  useEffect(() => {
    if (!open || result) return;
    if (topic.hot) {
      setResult(createGuide(topic, article, angle, channel));
      return;
    }
    const timer = window.setTimeout(
      () => setResult(createGuide(topic, article, angle, channel)),
      650,
    );
    return () => window.clearTimeout(timer);
  }, [open, result, topic, article, angle, channel]);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button
          size="lg"
          className="h-11 rounded-xl px-6! text-[15px] shadow-sm"
        >
          <Sparkles className="size-[18px]!" />
          {result ? "查看创作指导" : "一键生成创作指导"}
        </Button>
      </DialogTrigger>
      <DialogContent
        className="max-h-[94vh] overflow-y-auto rounded-2xl p-6 sm:max-w-[810px]"
        onOpenAutoFocus={(e) => e.preventDefault()}
      >
        <div>
          <DialogTitle className="flex items-center gap-2.5 text-xl">
            <Sparkles size={21} className="text-primary" />
            创作指导
            <span className="rounded bg-accent px-2 py-1 text-xs font-normal text-primary">
              {topic.hot ? "本地模板" : "模拟生成"}
            </span>
          </DialogTitle>
          <DialogDescription className="mt-2 text-sm">
            {choice.field}视角 · {topic.audience} · {platforms[channel]}
            　复制后粘贴给内容 Agent，由它撰写成稿。
          </DialogDescription>
        </div>
        {result ? (
          <GuideEditor sample={result} storageKey={storageKey} />
        ) : (
          <div
            role="status"
            className="flex min-h-44 items-center justify-center gap-2 text-sm text-primary"
          >
            <LoaderCircle className="animate-spin" size={18} />
            正在整理新闻背景、创作要点和参考链接…
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function Story({
  name,
  topic,
  node,
  go,
  saves,
  angle,
  channel,
  back,
  backLabel,
}: {
  name: string;
  topic: Topic;
  node: number;
  go: Jump;
  saves: Saves;
  angle: number;
  channel: number;
  back: () => void;
  backLabel: string;
}) {
  const brief = getBrief(topic);
  const article = news[topic.id].articles.find((a) => a.story === node)!;
  const { id, title } = article;
  const history = topic.history[node];
  const storageKey = ["radar-guide-v1", name, id, angle, channel].join("/");
  return (
    <div className="mx-auto max-w-[1040px]">
      <div className="flex items-center justify-between gap-2 py-4 lg:py-5">
        <button
          className="flex items-center gap-1.5 text-sm font-medium text-[#48646a] hover:text-primary"
          onClick={back}
        >
          <ArrowLeft size={16} />
          返回{backLabel}
        </button>
        <Button
          size="sm"
          variant="outline"
          className="rounded-lg border-[#c8e2dd] bg-white/75 text-primary"
          onClick={() =>
            go({ p: "map", t: topic.id, node: history ? node : null })
          }
        >
          <Network />
          关联图谱
        </Button>
      </div>
      <article className="grid gap-5">
        <section className={cn(card, "px-7 py-5")}>
          <div className="flex flex-wrap items-center gap-3">
            <Tag topic={topic} />
            <span className="text-[13px] text-muted-foreground">
              {history ? "历史报道 · " : ""}
              {article.source}　{article.date}{" "}
              {topic.hot
                ? topic.time.slice(-5) + " 上榜"
                : history
                  ? ""
                  : topic.time}
            </span>
            <span className="rounded-md border border-[#f2e2c9] bg-[#fffbf3] px-1.5 py-0.5 text-xs text-[#876429]">
              {topic.hot ? "平台热榜" : "模拟新闻"}
            </span>
            <div className="ml-auto flex items-center gap-2">
              {!history && (
                <>
                  <span className="text-sm text-muted-foreground">
                    这条新闻有用吗？
                  </span>
                  <Feedback topic={topic} name={name} />
                  <span className="mx-1 h-4 w-px bg-border" />
                </>
              )}
              <Save {...saves} id={id} label={title} />
            </div>
          </div>
          <h1 className="mt-3 text-[27px] leading-snug font-bold tracking-tight text-[#152e39]">
            {title}
          </h1>
          <h2 className={cn(heading, "mt-5 text-base [&>svg]:size-[18px]")}>
            <BookOpenText />
            {topic.hot ? "平台记录" : "新闻摘要"}
          </h2>
          <p className="mt-2 text-base leading-[1.85] text-[#445963]">
            {article.summary}
          </p>
          {history && (
            <div className="mt-2 text-sm leading-6 text-muted-foreground">
              {history.reason}
              <button
                className="ml-2 text-primary hover:underline"
                onClick={() => go({ node: null, angle: null })}
              >
                查看本期热点 ↗
              </button>
            </div>
          )}
          <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-border pt-4">
            <span className="inline-flex items-center gap-2 text-sm font-semibold">
              <Link2 size={17} className="text-primary" />
              来源链接
            </span>
            {!topic.hot && (
              <>
                <SourceLink article={article} />
                <span className="h-4 w-px bg-border" />
                <span className="text-sm text-muted-foreground">公开参考</span>
              </>
            )}
            <div className="flex flex-wrap gap-x-4 gap-y-1">
              {readings(topic, angle).map((r) => (
                <PublicLink
                  key={r.publisher + r.url}
                  reference={topic.hot ? { ...r, title: "查看来源" } : r}
                />
              ))}
            </div>
          </div>
        </section>
        <section className={cn(card, "px-7 py-6")}>
          <div className="flex items-center justify-between">
            <h2 className={heading}>
              <Lightbulb />
              选择创作角度
            </h2>
            <span className="flex items-center gap-1.5 text-sm text-muted-foreground">
              <UsersRound size={16} />
              写给{topic.audience}
            </span>
          </div>
          <div
            className="mt-4 grid sm:grid-cols-2 gap-4"
            role="group"
            aria-label="选择创作角度"
          >
            {brief.angles.map((a, i) => (
              <button
                key={a.field}
                aria-pressed={angle === i}
                onClick={() => go({ angle: i })}
                className={cn(
                  "flex w-full items-start gap-2 rounded-xl border p-3.5 text-left transition-colors sm:gap-3 sm:p-4",
                  angle === i
                    ? "border-[#15ab92] bg-[#f0fbf8] ring-1 ring-[#15ab92]"
                    : "border-[#dae5e8] hover:border-primary/60",
                )}
              >
                <span className="grid grow gap-2">
                  <span className="flex items-start gap-2.5">
                    <span
                      className={cn(
                        "mt-0.5 shrink-0 rounded-md px-2 py-[3px] text-xs font-semibold",
                        a.field === "保险"
                          ? "bg-[#f0eaff] text-[#7752bd]"
                          : a.field === "医保"
                            ? "bg-[#e9f2ff] text-[#3266ac]"
                            : "bg-[#dcf5ed] text-[#007562]",
                      )}
                    >
                      {a.field}
                    </span>
                    <span className="text-[15px] leading-6 font-semibold text-balance sm:text-[16px]">
                      {a.question}
                    </span>
                  </span>
                  <span className="text-[14px] leading-6 text-[#516671]">
                    {history
                      ? a.tips.map((t) => t.split("｜")[0]).join(" · ")
                      : a.link}
                  </span>
                </span>
                {angle === i ? (
                  <CircleCheck
                    size={20}
                    className="mt-0.5 shrink-0 fill-primary text-white"
                  />
                ) : (
                  <span className="mt-1 size-4 shrink-0 rounded-full border border-[#bcccd3]" />
                )}
              </button>
            ))}
          </div>
          <div className="mt-5 flex flex-wrap items-center justify-between gap-4 border-t border-border pt-5">
            <div
              className="flex flex-wrap items-center gap-4"
              role="group"
              aria-label="发布平台"
            >
              <span className="text-sm font-medium">发布平台</span>
              <Segments
                options={platforms}
                value={channel}
                change={(i) => go({ channel: i })}
              />
            </div>
            <div className="flex flex-wrap items-center gap-4">
              <span className="text-[13px] text-muted-foreground">
                生成后可复制给内容 Agent
              </span>
              <GenerateGuide
                key={storageKey}
                {...{ storageKey, topic, article, angle, channel }}
              />
            </div>
          </div>
        </section>
      </article>
    </div>
  );
}
