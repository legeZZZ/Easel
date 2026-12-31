import type { Topic } from "./data.ts";
import type { Brief, Angle } from "./editorial.ts";

export type Observation = {
  at: number;
  platform: string;
  label: string;
  rank: number;
  title: string;
  url: string;
  summary: string;
};
export type Hotspot = {
  topic_id: number;
  title: string;
  cat: Topic["cat"];
  group: string;
  angle: string;
  heat_score: number;
  points: Observation[];
};
type Feed = { snapshot: number; captured: string; items: Hotspot[] };
export const feed: Feed | null =
  typeof document === "undefined" ||
  new URLSearchParams(location.search).get("demo") === "1"
    ? null
    : JSON.parse(document.getElementById("easel-feed")?.textContent || "null");

export function localTime(seconds: number) {
  return new Date((seconds + 8 * 3600) * 1000)
    .toISOString()
    .slice(0, 16)
    .replace("T", " ");
}
export const captured = feed ? localTime(Date.parse(feed.captured) / 1000) : "";
export const periods = [24, 72, 168];
export function recent(h: Hotspot, range: number) {
  const cutoff = (feed?.snapshot ?? h.points[0].at) - periods[range] * 3600;
  return h.points.filter((p) => p.at > cutoff);
}
export function platformsOf(points: Observation[]) {
  const latest = new Map<string, Observation>();
  for (const p of points)
    if (!latest.has(p.platform)) latest.set(p.platform, p);
  return Array.from(latest.values());
}
export function bestRanks(points: Observation[]) {
  const ranks = new Map<number, number>();
  for (const p of points)
    ranks.set(p.at, Math.min(p.rank, ranks.get(p.at) ?? Infinity));
  return [...ranks.values()].reverse();
}
export function summaryOf(h: Hotspot) {
  const point = h.points.find((p) => p.summary.trim());
  if (point) return point.label + "摘录 · " + point.summary;
  const first = h.points.at(-1)!;
  return (
    "本期首次记录于 " +
    localTime(first.at) +
    "，来自" +
    first.label +
    "。共记录 " +
    h.points.length +
    " 次上榜，最高第 " +
    Math.min(...bestRanks(h.points)) +
    " 名。平台未提供摘要，请查看来源核实。"
  );
}
const questions: Record<string, string> = {
  传染病: "家人转来传染病消息，如何找到疾控部门的原文？",
  心脑血管: "心脑血管健康提醒中，哪些细节要向医生核实？",
  养老照护: "为家里老人选照护服务，如何核对服务范围和费用？",
  养老保障: "查养老保险政策，如何确认参保地和适用人群？",
  运动健康: "参加户外活动前，如何查路线、天气和应急联络方式？",
  呼吸道疾病: "呼吸道疾病高发期，如何查本地门诊安排？",
  饮食营养: "读饮食研究时，怎么核对研究对象和适用范围？",
  健康筛查: "拿到体检结果，哪些信息适合先整理给医生？",
  气温变化: "气温骤变前，如何查本地预警和出行变化？",
  就医服务: "挂号前，怎样确认院区、科室和就诊时间？",
  睡眠与情绪: "睡眠出现变化，有哪些情况值得记录下来？",
  用药: "看到用药信息，如何找到说明书和监管公告？",
  医保政策: "查看医保新规时，怎样核对生效日期与参保地？",
  商业保险: "阅读保单时，如何查找保障范围和责任免除条款？",
};
const fields: Angle["field"][] = [
  "家庭",
  "医健",
  "医保",
  "保险",
  "照护",
  "生活",
];
function question(h: Hotspot) {
  return (
    questions[h.group] ??
    "关注" + h.group + "时，如何判断一条消息是否适合自己？"
  );
}
export function hotBrief(h: Hotspot): Brief {
  const first = h.points[0];
  return {
    event: summaryOf(h),
    history: [],
    check:
      "上榜时间仅为采集时间。追溯原文，区分平台标题、个人经历与已核实事实。避免给出个人诊疗或理赔结论。",
    angles: [
      {
        field: fields[h.cat],
        question: question(h),
        link:
          h.angle ||
          "从「" + h.group + "」的读者疑问切入，提供可以自行查证的资料和路径。",
        tips: [
          "找出处｜从" + first.label + "的原帖追溯首发机构。",
          "查范围｜标出时间、地区和适用人群。",
          "留疑问｜列出需要向专业人士求证的内容。",
        ],
      },
      {
        field: "家庭",
        question: "家人转来这条热搜，转发前该核对什么？",
        link:
          "用「" + h.title + "」做一次信息核对示范，保留原题的限定词和上下文。",
        tips: [
          "还原原话｜对照原始报道和平台标题。",
          "分清来源｜相同消息在多个平台出现也可能只有一个出处。",
          "给出入口｜附上核实过的原文链接及更新日期。",
        ],
      },
    ],
  };
}
export function toTopic(h: Hotspot): Topic {
  const latest = h.points[0];
  const audience =
    /儿童|孩子|小学生|婴幼儿|儿科/.test(h.title) &&
    !/大学生|医学生/.test(h.title)
      ? "亲子家庭"
      : h.cat === 4 || /老人|老年/.test(h.title)
        ? "银发家庭"
        : /职工|就业|上班/.test(h.title)
          ? "职场人群"
          : "普通家庭";
  return {
    id: "e" + h.topic_id,
    hot: h,
    title: h.title,
    name: h.group,
    cat: h.cat,
    source: latest.label,
    time: localTime(latest.at).slice(5),
    audience,
    heat: [h.heat_score, h.heat_score, h.heat_score],
    history: [],
    related: [],
    months: [],
    peak: 0,
    season: /寒潮|入冬/.test(h.title) ? "冬季" : "全年",
    evergreen: [
      {
        name: h.group,
        title: question(h),
        reason:
          "从「" +
          h.title +
          "」延伸，" +
          (h.angle ||
            "结合本地公开资料，定期复核适用范围、信息来源与更新时间。"),
      },
    ],
  };
}
