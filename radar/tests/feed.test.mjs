import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const payload = readFileSync(new URL("../index.html", import.meta.url), "utf8")
  .split('<script id="easel-feed" type="application/json">')[1]
  .split("</script>")[0];
globalThis.location = { search: "" };
globalThis.document = { getElementById: () => ({ textContent: payload }) };
const { feed, localTime, recent, bestRanks, platformsOf } =
  await import("../src/feed.ts");
const { topics, allNodes } = await import("../src/data.ts");
const { news } = await import("../src/news.ts");
const { createGuide } = await import("../src/guidance.ts");
const { feedbackFor, initial, records, recommendations } =
  await import("../src/feedback.ts");

test("归档记录有可追溯的来源，热度与 Easel 一致", () => {
  assert.ok(feed.items.length);
  assert.equal(new Set(topics.map((t) => t.id)).size, feed.items.length);
  for (const t of topics) {
    const h = t.hot;
    assert.ok(h.points.length > 0);
    assert.equal(t.heat[0], h.heat_score);
    assert.ok(
      h.points.every(
        (p) =>
          p.rank > 0 && p.rank <= 30 && (!p.url || /^https?:\/\//.test(p.url)),
      ),
    );
    assert.equal(
      new Set(h.points.map((p) => p.platform)).size,
      platformsOf(h.points).length,
    );
    assert.equal(
      bestRanks(h.points).length,
      new Set(h.points.map((p) => p.at)).size,
    );
    assert.equal(news[t.id].articles.length, 1);
    const article = news[t.id].articles[0];
    assert.equal(article.date, localTime(h.points[0].at).slice(0, 10));
    assert.equal(article.title, t.title);
    assert.ok(allNodes(t)[4]);
    const guide = createGuide(t, article, 0, 0);
    assert.ok(guide.includes(t.title));
    assert.ok(!guide.includes("模拟素材"));
  }
});
test("窗口按采集整点计算，跨平台同时上榜仅取最佳名次", () => {
  const at = feed.snapshot;
  const h = {
    points: [
      { at, rank: 8 },
      { at, rank: 3 },
      { at: at - 86400, rank: 14 },
      { at: at - 72 * 3600, rank: 11 },
    ],
  };
  assert.deepEqual(bestRanks(recent(h, 0)), [3]);
  assert.deepEqual(bestRanks(recent(h, 1)), [14, 3]);
  assert.deepEqual(bestRanks(recent(h, 2)), [11, 14, 3]);
});
test("切换到热榜时隔离样例与过期反馈", () => {
  assert.deepEqual(feedbackFor("林悦", initial), []);
  assert.equal(records(topics[0], initial).up, 0);
  const demo = {
    votes: { 林悦: { expired: 1, [topics[0].id]: 1 } },
    policy: {},
  };
  assert.equal(feedbackFor("林悦", demo).length, 1);
  assert.equal(recommendations("林悦", demo, 0)[0].t, topics[0]);
});
