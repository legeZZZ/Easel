import { useSyncExternalStore } from "react";
import { toast } from "sonner";
import { initial, type Demo, type Vote } from "./feedback";
import type { Topic } from "./data";

import { feed } from "./feed";
const key = feed ? "radar-easel-feedback-v1" : "zhijian-demo-feedback-v2";
function read(): Demo {
  try {
    const stored = JSON.parse(localStorage.getItem(key) || "null");
    if (stored?.votes && stored?.policy) return stored;
  } catch {
    /* storage is optional */
  }
  return initial;
}
let state = read();
const notify = new Set<() => void>();
function commit(next: Demo, save = true) {
  state = next;
  if (save) {
    try {
      localStorage.setItem(key, JSON.stringify(next));
    } catch {
      /* Keep the demo usable offline in restricted browsers. */
    }
  }
  notify.forEach((fn) => fn());
}
window.addEventListener("storage", (e) => {
  if (e.key === key) commit(read(), false);
});
function subscribe(fn: () => void) {
  notify.add(fn);
  return () => {
    notify.delete(fn);
  };
}
export function useDemo() {
  return useSyncExternalStore(subscribe, () => state);
}

function setVote(name: string, id: string, next?: Vote) {
  const votes = { ...state.votes[name] };
  if (next) votes[id] = next;
  else delete votes[id];
  commit({ ...state, votes: { ...state.votes, [name]: votes } });
}
export function voteOn(name: string, t: Topic, value: Vote) {
  const old = state.votes[name]?.[t.id];
  const next = value === old ? undefined : value;
  setVote(name, t.id, next);
  const notice =
    next === -1
      ? "已隐藏「" + t.name + "」这条新闻"
      : next === 1
        ? "已点赞「" + t.name + "」"
        : old === -1
          ? "已恢复「" + t.name + "」"
          : "已取消点赞";
  toast(notice, {
    id: "vote",
    duration: next === -1 ? 6500 : 2800,
    action: {
      label: "撤销",
      onClick: () => {
        if (state.votes[name]?.[t.id] === next) setVote(name, t.id, old);
      },
    },
  });
}
export function moderate(t: Topic, value: Vote) {
  const policy = { ...state.policy };
  if (policy[t.id] === value) delete policy[t.id];
  else policy[t.id] = value;
  commit({ ...state, policy });
  toast.success(
    "「" +
      t.name +
      "」" +
      (policy[t.id] === 1
        ? "已加入精选"
        : policy[t.id] === -1
          ? "已降低推荐权重"
          : "已恢复默认推荐"),
    { id: "policy" },
  );
}
export function resetDemo() {
  commit(initial);
  toast.success("已重置演示反馈与推荐设置，收藏已保留");
}
