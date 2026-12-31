import { feed, localTime } from "./feed.ts";
import { topics, type Topic } from "./data.ts";

export const agents = [
  {
    name: "林悦",
    label: "亲子与家庭健康",
    color: "bg-[#dcf6ee] text-[#047c6a]",
  },
  {
    name: "陈远",
    label: "养老与就医保障",
    color: "bg-[#e5edff] text-[#425dba]",
  },
  { name: "周宁", label: "新代理人", color: "bg-[#fff0d9] text-[#996629]" },
];
export type Vote = 1 | -1;
export type Votes = Record<string, Vote>;
export type Demo = {
  votes: Record<string, Votes>;
  policy: Votes;
};
export const initial: Demo = { votes: {}, policy: {} };
export const threshold = 10;
// Votes for historical articles let the demo show personalisation without a setup task.
const history: Record<string, Votes> = {
  林悦: {
    "flu-0": 1,
    "flu-1": 1,
    "outdoor-0": 1,
    "outdoor-1": 1,
    "pollen-0": 1,
    "catalog-0": 1,
    "check-1": 1,
    "renew-0": 1,
    "care-1": -1,
    "outpatient-0": -1,
  },
  陈远: {
    "care-0": 1,
    "care-1": 1,
    "outpatient-0": 1,
    "outpatient-1": 1,
    "heart-0": 1,
    "heart-1": 1,
    "city-0": 1,
    "catalog-0": 1,
    "outdoor-1": -1,
    "pollen-0": -1,
  },
};
const colleagues = [
  "何安",
  "孙嘉",
  "顾欣",
  "叶舟",
  "许乔",
  "唐乐",
  "方琪",
  "宋芸",
  "李航",
  "孟凡",
  "赵可",
  "安然",
];
const sample: Record<string, [number, number]> = {
  flu: [10, 1],
  catalog: [9, 1],
  city: [7, 2],
  care: [6, 3],
  heart: [6, 1],
  soup: [4, 6],
  outpatient: [7, 1],
  renew: [5, 2],
  check: [6, 2],
  outdoor: [3, 5],
  pollen: [1, 7],
};
export function records(t: Topic, demo: Demo) {
  const [likes, dislikes] = sample[t.id] ?? [0, 0];
  const index = topics.indexOf(t);
  const prior = Array.from({ length: likes + dislikes }, (_, i) => ({
    name: colleagues[(index * 5 + i) % colleagues.length],
    vote: i < likes ? 1 : -1,
  }));
  const interactive = agents.flatMap(({ name }) => {
    const vote = demo.votes[name]?.[t.id];
    return vote ? [{ name, vote }] : [];
  });
  const votes = [...interactive, ...prior];
  const up = votes.filter((v) => v.vote === 1).length;
  return { t, votes, up, down: votes.length - up, policy: demo.policy[t.id] };
}

export function feedbackFor(name: string, demo: Demo) {
  const stored = { ...(feed ? {} : history[name]), ...demo.votes[name] };
  return Object.entries(stored)
    .flatMap(([id, vote]) => {
      const [key, idx] = id.split("-");
      const topic = topics.find((t) => t.id === key);
      if (!topic) return [];
      const old = idx === undefined ? undefined : topic.history[Number(idx)];
      return {
        id,
        vote,
        topic,
        title: old?.title || topic.title,
        date:
          old?.date ||
          (topic.hot
            ? localTime(topic.hot.points[0].at).slice(0, 10)
            : "2026-12-30"),
      };
    })
    .sort((a, b) => b.date.localeCompare(a.date));
}

// Local, deterministic stand-in for a personalised ranker. Each distinct event has one vote per agent.
export function recommendations(name: string, demo: Demo, range: number) {
  const signals = feedbackFor(name, demo);
  const personal = signals.length >= threshold;
  return topics
    .map((t) => {
      let audience = 0,
        category = 0;
      for (const { topic, vote, id } of signals) {
        if (!personal || id === t.id) continue;
        const influence = id.includes("-") ? vote : vote * 2;
        if (topic.audience === t.audience) audience += influence;
        if (topic.cat === t.cat) category += influence;
      }
      const editorial = demo.policy[t.id];
      const boost = editorial === 1 ? 60 : editorial === -1 ? -75 : 0;
      const interest = Math.max(-30, Math.min(52, 9 * audience + 3 * category));
      const score = t.heat[range] + interest + boost;
      const related = signals.find(
        (s) => s.vote === 1 && s.topic === t && s.id !== t.id,
      );
      const seen = related?.id.split("-")[1];
      const reason =
        editorial === 1
          ? "编辑精选"
          : editorial === -1 || !personal || interest <= 0
            ? ""
            : seen !== undefined
              ? "你赞过「" + t.history[Number(seen)].name + "」"
              : audience >= 3 && t.audience !== "普通家庭"
                ? "适合" + t.audience
                : "";
      return { t, score, reason };
    })
    .sort((a, b) => b.score - a.score);
}
