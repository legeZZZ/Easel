import test from "node:test";
import assert from "node:assert/strict";
import { getBrief, topics } from "../src/data.ts";
import { news } from "../src/news.ts";
import {
  createGuide,
  readings,
  references,
  platforms,
} from "../src/guidance.ts";

test("新闻详情按文章、角度和平台生成独立指导，历史报道不混入今日事实", () => {
  const all = new Set();
  for (const t of topics) {
    const brief = getBrief(t);
    for (const a of news[t.id].articles.filter((a) => a.story !== undefined)) {
      brief.angles.forEach((angle, i) =>
        platforms.forEach((platform, j) => {
          const guide = createGuide(t, a, i, j);
          all.add(guide);
          for (const part of [
            t.audience,
            a.date,
            a.title,
            a.summary,
            a.source,
            angle.question,
            platform,
            ...angle.tips,
            brief.check,
            references[t.id].url,
            "模拟素材",
          ]) {
            assert.ok(guide.includes(part), part);
          }
          if (a.story !== -1) assert.equal(guide.includes(brief.event), false);
          assert.ok(!guide.includes("undefined"));
        }),
      );
    }
  }
  assert.equal(all.size, 198);
});
test("寒潮医保指导同时附上异地就医资料，其他角度不混用", () => {
  const heart = topics.find((t) => t.id === "heart");
  assert.deepEqual(readings(heart, 0), [references.heart]);
  assert.deepEqual(readings(heart, 1), [
    references.heart,
    references.outpatient,
  ]);
  for (const ref of Object.values(references))
    assert.ok(new URL(ref.url).hostname.endsWith(".gov.cn"));
});
