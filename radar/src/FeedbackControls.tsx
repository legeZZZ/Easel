import { useState } from "react";
import {
  ThumbsUp,
  ThumbsDown,
  EyeOff,
  ShieldCheck,
  ChevronDown,
  Check,
  RotateCcw,
  ArrowRightLeft,
} from "lucide-react";
import { toast } from "sonner";
import { cn } from "./lib/utils";
import { agents, initial } from "./feedback";
import { useDemo, voteOn, resetDemo } from "./useDemo";
import { topics, type Topic } from "./data";
import { Button } from "./components/ui/button";
import {
  Popover,
  PopoverTrigger,
  PopoverContent,
} from "./components/ui/popover";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
} from "./components/ui/dialog";

export function Feedback({ name, topic }: { name: string; topic: Topic }) {
  const value = useDemo().votes[name]?.[topic.id];
  return (
    <>
      {([1, -1] as const).map((v) => {
        const Icon = v === 1 ? ThumbsUp : ThumbsDown;
        const action =
          v === 1
            ? value === 1
              ? "取消点赞"
              : "点赞"
            : value === -1
              ? "撤销点踩"
              : "点踩并隐藏";
        return (
          <Button
            key={v}
            variant="ghost"
            size="icon-sm"
            title={action}
            aria-label={action + topic.title}
            aria-pressed={value === v}
            className={cn(
              "shrink-0 rounded-full text-[#8395a1]",
              v === 1
                ? "hover:text-primary"
                : "hover:bg-orange-50 hover:text-[#da644c]",
              value === v &&
                (v === 1
                  ? "bg-[#ddf6ee] text-primary"
                  : "bg-orange-50 text-[#da644c]"),
            )}
            onClick={() => voteOn(name, topic, v)}
          >
            <Icon
              className={cn("size-[17px]!", value === v && "fill-current")}
            />
          </Button>
        );
      })}
    </>
  );
}

export function HiddenNews({ name }: { name: string }) {
  const votes = useDemo().votes[name];
  const hidden = topics.filter((t) => votes?.[t.id] === -1);
  if (!hidden.length) return null;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          className="h-10 rounded-[10px] border-border font-normal text-[#546672]"
        >
          <EyeOff />
          <span className="hidden sm:inline">已隐藏</span>
          {hidden.length}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[min(355px,92vw)] rounded-xl">
        <p className="mb-2 font-semibold">已隐藏的新闻</p>
        <div className="max-h-80 divide-y divide-border overflow-auto">
          {hidden.map((t) => (
            <div key={t.id} className="flex items-center gap-2 py-2 text-sm">
              <p className="flex-1 leading-6">{t.title}</p>
              <Button
                variant="ghost"
                className="text-primary"
                size="sm"
                onClick={() => voteOn(name, t, -1)}
              >
                恢复
              </Button>
            </div>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
}
export function RoleMenu({ index, admin }: { index: number; admin: boolean }) {
  const [open, setOpen] = useState(false),
    [confirm, setConfirm] = useState(false);
  const person = agents[index];
  function switchTo(i: number, manage = false) {
    setOpen(false);
    toast.dismiss();
    location.hash = manage ? "p=admin&agent=" + i : "p=rank&agent=" + i;
    window.scrollTo(0, 0);
  }
  const changed = useDemo() !== initial;
  return (
    <>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <button
            aria-label={"切换演示视角，当前" + (admin ? "管理员" : person.name)}
            title="切换代理人或管理员"
            className="flex shrink-0 items-center gap-2 rounded-full py-1 pr-0.5 text-left text-[14px] font-medium whitespace-nowrap hover:text-primary"
          >
            <span
              className={cn(
                "grid size-8 place-items-center rounded-full font-semibold",
                admin ? "bg-[#214450] text-white" : person.color,
              )}
            >
              {admin ? <ShieldCheck size={18} /> : person.name[0]}
            </span>
            <span className="hidden sm:inline">
              {admin ? "管理员" : person.name}
            </span>
            <span className="text-[13px] text-[#5d727b] sm:hidden xl:inline-flex xl:border-l xl:border-border xl:pl-2">
              切换视角
            </span>
            <ChevronDown size={15} className="text-[#69818b]" />
          </button>
        </PopoverTrigger>
        <PopoverContent
          align="end"
          sideOffset={12}
          className="max-h-[80dvh] w-[min(313px,92vw)] overflow-y-auto rounded-2xl p-2.5 shadow-xl shadow-slate-900/10"
        >
          <div className="flex items-center gap-2 px-2.5 pt-2 pb-3 text-sm font-semibold">
            <ArrowRightLeft size={16} className="text-primary" />
            切换演示视角
          </div>
          {agents.map((a, i) => (
            <button
              key={a.name}
              onClick={() => switchTo(i)}
              className={cn(
                "flex w-full items-center gap-3 rounded-xl px-2.5 py-2.5 text-left hover:bg-accent",
                !admin && index === i && "bg-[#f0f9f7]",
              )}
            >
              <span
                className={cn(
                  "grid size-9 place-items-center rounded-full text-sm font-semibold",
                  a.color,
                )}
              >
                {a.name[0]}
              </span>
              <span className="flex-1">
                <span className="block text-sm font-semibold">
                  {a.name}
                  <span className="ml-2 text-xs font-normal text-muted-foreground">
                    代理人
                  </span>
                </span>
                <span className="text-xs text-muted-foreground">{a.label}</span>
              </span>
              {!admin && index === i && (
                <Check size={15} className="text-primary" />
              )}
            </button>
          ))}
          <div className="my-2 h-px bg-border" />
          <button
            onClick={() => switchTo(index, true)}
            className="flex w-full items-center gap-3 rounded-xl px-2.5 py-2.5 text-left hover:bg-accent"
          >
            <span className="grid size-9 place-items-center rounded-full bg-[#214450] text-white">
              <ShieldCheck size={19} />
            </span>
            <span className="flex-1">
              <span className="block text-sm font-semibold">管理员</span>
              <span className="text-xs text-muted-foreground">
                查看反馈、精选或减少推荐
              </span>
            </span>
            {admin && <Check size={15} className="text-primary" />}
          </button>
          <div className="mt-2 rounded-lg bg-[#f5f8f9] px-3 py-2 text-xs leading-5 text-[#627682]">
            反馈仅保存在当前浏览器。每位代理人对 10
            条不同新闻反馈后，推荐会自动参考个人偏好。管理员可查看反馈明细。
            {changed && (
              <button
                className="mt-1.5 flex items-center gap-1.5 text-primary"
                onClick={() => {
                  setOpen(false);
                  setConfirm(true);
                }}
              >
                <RotateCcw size={12} />
                重置演示反馈
              </button>
            )}
          </div>
        </PopoverContent>
      </Popover>
      <Dialog open={confirm} onOpenChange={setConfirm}>
        <DialogContent className="rounded-2xl border-border">
          <DialogTitle>重置演示反馈？</DialogTitle>
          <DialogDescription className="leading-6">
            恢复所有演示角色的初始点赞、点踩和推荐设置。保留每位代理人的收藏。
          </DialogDescription>
          <div className="flex justify-end gap-3">
            <Button variant="ghost" onClick={() => setConfirm(false)}>
              取消
            </Button>
            <Button
              onClick={() => {
                resetDemo();
                setConfirm(false);
              }}
            >
              确认重置
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
