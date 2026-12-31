import { platformsOf } from "./feed.ts";
import { getBrief, type Topic } from "./data.ts";
import type { Article } from "./news.ts";

// These background readings are independent of the simulated articles.
export const references: Record<
  Topic["id"],
  { publisher: string; title: string; url: string }
> = {
  heart: {
    publisher: "国家疾控局",
    title: "寒潮公众健康防护指南",
    url: "https://app.www.gov.cn/govdata/gov/202312/14/510264/article.html",
  },
  flu: {
    publisher: "广州市南沙区卫生健康局",
    title: "流感高发季儿科夜间、周末门诊服务",
    url: "https://www.gzns.gov.cn/gznswj/gkmlpt/content/10/10590/post_10590860.html",
  },
  catalog: {
    publisher: "国家医保局",
    title: "新版医保药品目录正式施行及查询入口",
    url: "https://www.nhsa.gov.cn/art/2025/1/1/art_14_15317.html",
  },
  care: {
    publisher: "国家医保局",
    title: "长期护理保险护理服务计划表解读",
    url: "https://www.nhsa.gov.cn/art/2026/9/24/art_14_22345.html",
  },
  city: {
    publisher: "北京市政府",
    title: "2026 年北京普惠健康保开放参保",
    url: "https://www.beijing.gov.cn/fuwu/bmfw/sy/jrts/202511/t20251104_4252458.html",
  },
  outpatient: {
    publisher: "国家医保局",
    title: "跨省异地就医如何直接报销？",
    url: "https://www.nhsa.gov.cn/art/2025/3/16/art_52_16011.html",
  },
  soup: {
    publisher: "中国雄安官网",
    title: "冬至习俗与家乡饮食",
    url: "https://www.xiongan.gov.cn/2019-12/22/c_1210406112.htm",
  },
  check: {
    publisher: "深圳市政府",
    title: "年年体检，报告单该怎么看？",
    url: "https://www.sz.gov.cn/ztfw/ylws/wyw_183957/ywzsk_184570/content/post_11026644.html",
  },
  renew: {
    publisher: "中国银保监会办公厅",
    title: "关于规范短期健康保险业务有关问题的通知",
    url: "https://www.beijing.gov.cn/zhengce/zhengcefagui/qtwj/202204/t20220412_2674561.html",
  },
  outdoor: {
    publisher: "国家体育总局",
    title: "亲子户外运动安全",
    url: "https://www.sport.gov.cn/n20001280/n20001265/n20066978/c20284214/content.html",
  },
  pollen: {
    publisher: "北京市园林绿化局",
    title: "春季致敏花粉防治工作",
    url: "https://www.beijing.gov.cn/ywdt/gzdt/202603/t20260303_4548993.html",
  },
};
export const platforms = ["朋友圈", "小红书", "客户群"] as const;
const format = [
  "写一条 120～180 字的朋友圈。用一个生活细节开场，围绕一个能照做的建议展开，结尾留一个自然的问题。",
  "写一篇小红书笔记。标题用读者的提问，正文 300～500 字，用三个短标题组织成可收藏的清单，最后给出核对信息的渠道。",
  "写一条 80～120 字的客户群消息。先说和大家的关系，只挑一个最重要的行动建议，用一个容易回答的问题收尾。不要引导群友上传个人资料。",
];
export function readings(topic: Topic, angle: number) {
  if (topic.hot)
    return platformsOf(topic.hot.points)
      .filter((p) => p.url)
      .map((p) => ({ publisher: p.label, title: p.title, url: p.url }));
  const result = [references[topic.id]];
  if (topic.id === "heart" && getBrief(topic).angles[angle].field === "医保")
    result.push(references.outpatient);
  return result;
}
export function createGuide(
  topic: Topic,
  article: Article,
  angle: number,
  channel: number,
) {
  const brief = getBrief(topic),
    choice = brief.angles[angle];
  return [
    "【创作任务】",
    "请面向" +
      topic.audience +
      "，从" +
      choice.field +
      "角度，围绕“" +
      choice.question +
      "”创作一篇适合" +
      platforms[channel] +
      "的内容。",
    format[channel],
    "",
    topic.hot ? "【平台热榜 · 待核实】" : "【新闻背景 · 模拟素材】",
    article.date + "　" + article.source + "《" + article.title + "》",
    article.summary,
    "",
    "【切入方式】",
    article.story === -1
      ? choice.link
      : "以这条历史报道为背景，引出读者现在仍可能遇到的问题。下列建议是延伸话题，请把当时的情况和现行安排分开说明。",
    "",
    "【可用要点】",
    ...choice.tips.map((tip, i) => String(i + 1) + ". " + tip),
    "",
    "【核对与限制】",
    brief.check +
      " 语气平实，不制造焦虑，不推销产品。" +
      (topic.hot
        ? "请核对原文，未确认的事实不要写入成稿。"
        : "模拟素材只用于理解选题，不得作为真实新闻引用。请核对适用地区和时间，未确认的事实不要写入成稿。"),
    "",
    topic.hot ? "【平台来源 · 需核实】" : "【公开参考资料 · 仅作背景】",
    ...readings(topic, angle).map(
      (ref) => ref.publisher + "《" + ref.title + "》\n" + ref.url,
    ),
  ].join("\n");
}
