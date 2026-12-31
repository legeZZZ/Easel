import { ExternalLink, Newspaper, Link2 } from "lucide-react";
import { card } from "./Charts";
import { cn } from "./lib/utils";
import type { Topic } from "./data";
import type { Article } from "./news";
import { references } from "./guidance";

const fullText: Record<Topic["id"], string> = {
  heart:
    "几位受访子女提到，他们和父母分开居住。赶上降温，谁来接送、去哪一个院区、上次的检查资料放在哪里，都需要重新确认。社区工作人员说，来电还涉及原定的随访时间是否有调整。",
  flu: "走访中，有家长表示，家里通常由一人负责挂号，另一人带孩子前往医院。接诊地点发生变化后，转发的挂号截图里没有完整的院区信息，直到报到时才发现走错了地方。",
  catalog:
    "记者在一家医院药房看到，咨询者拿着处方询问新目录中的药什么时候能开到。药房仍在核对品种和规格，现场尚未公布新增品种的统一供药时间。",
  city: "采访中，有家庭同时关注父母参保地和自己工作地的方案。两地页面列出的缴费期限、咨询电话和特药清单入口各不相同。",
  care: "在社区咨询点，一位家属带着家中老人的情况说明来问，完成评估之后，还需向谁提出上门服务申请。工作人员向其展示了本地的服务机构清单。",
  soup: "有上班族把家里的手写菜谱拍下来，在旁边补上备菜和炖煮时间。评论区里，来自不同地区的读者还在交换同一种汤的不同做法。",
  outpatient:
    "受访家庭提到，以前查询医院和查找结算咨询电话要分别打开不同的页面。此次调整后，两个入口可以在同一页找到。",
  renew:
    "有受访者翻出最初投保时保存的电子合同，对照手机上收到的缴费提醒，向客服询问下一年度的保障期限以及现有约定何时到期。",
  check:
    "记者看到，部分受访员工带着前一年的报告前来咨询。他们更关心两份报告的项目名称、单位和参考范围是否一致，以及该向哪个科室提问。",
  outdoor:
    "几位带孩子报名的家长提出，招募页上只有全程里数，希望再补充中途集合点和返程接送安排。部分组织方随后更新了路线说明。",
  pollen:
    "团队正在收集候选地点的位置信息和周边植被情况。计划在完成筛选后，再与参与观察的社区确认记录方式和联络人。",
};
export function PublicLink({
  reference,
}: {
  reference: (typeof references)[Topic["id"]];
}) {
  return (
    <a
      className="inline-flex items-center gap-1.5 text-sm font-medium leading-6 text-primary hover:underline"
      href={reference.url}
      target="_blank"
      rel="noopener noreferrer"
    >
      {reference.publisher} · {reference.title}
      <ExternalLink className="shrink-0" size={14} />
    </a>
  );
}
export function SourceLink({ article }: { article: Article }) {
  return (
    <a
      className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
      href={"#p=source&id=" + encodeURIComponent(article.id)}
      target="_blank"
      rel="noopener noreferrer"
    >
      查看模拟原文
      <ExternalLink size={14} />
    </a>
  );
}
export function SourcePage({
  topic,
  article,
}: {
  topic: Topic;
  article: Article;
}) {
  return (
    <main className="mx-auto mt-16 w-[90%] max-w-3xl">
      <div className="mb-4 flex items-center justify-between text-sm text-muted-foreground">
        <span className="inline-flex items-center gap-2 font-semibold text-primary">
          <Newspaper size={19} />
          健闻雷达 · 模拟原文
        </span>
        <a className="hover:text-primary" href="#p=rank">
          返回热点排行
        </a>
      </div>
      <article className={cn(card, "p-10")}>
        <p className="text-sm text-muted-foreground">
          {article.source}　{article.date}
          {article.story === -1 ? " " + topic.time : " · 历史报道摘录"}
        </p>
        <h1 className="mt-3 mb-6 text-3xl leading-snug font-bold">
          {article.title}
        </h1>
        <p className="text-[17px] leading-9">{article.summary}</p>
        {article.story === -1 && (
          <p className="mt-4 text-[17px] leading-9">{fullText[topic.id]}</p>
        )}
        <div className="mt-8 border-t border-border pt-5">
          <div className="mb-2 flex items-center gap-2 text-sm font-medium">
            <Link2 size={16} />
            公开参考资料
          </div>
          <PublicLink reference={references[topic.id]} />
          <p className="mt-3 text-sm text-muted-foreground">
            本文与媒体名称均为演示虚构。公开资料仅供了解背景。
          </p>
        </div>
      </article>
    </main>
  );
}
