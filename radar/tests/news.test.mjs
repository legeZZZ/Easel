import test from "node:test";
import assert from "node:assert/strict";
import { news, linkedFinding } from "../src/news.ts";
import { topics, getBrief } from "../src/data.ts";
test("11 个专题均包含三年可追溯的独立报道，原有收藏和详情仍指向同一篇", () => {
  const ids = new Set();
  assert.equal(Object.keys(news).length, 11);
  for (const t of topics) {
    const { articles } = news[t.id];
    assert.equal(articles.length, 6);
    const dates = articles.map((a) => a.date);
    assert.deepEqual(dates, [...dates].sort());
    assert.deepEqual(
      dates.map((d) => d.slice(0, 4)),
      ["2024", "2024", "2025", "2025", "2026", "2026"],
    );
    for (const a of articles) {
      assert.ok(a.source && a.summary && a.title && a.date);
      assert.ok(!ids.has(a.id));
      ids.add(a.id);
      if (a.story === 0 || a.story === 1) {
        const h = t.history[a.story];
        assert.deepEqual(
          [a.id, a.title, a.date, a.summary],
          [t.id + "-" + a.story, h.title, h.date, getBrief(t).history[a.story]],
        );
      }
    }
    assert.deepEqual(
      articles
        .filter((a) => a.story !== undefined)
        .map((a) => a.story)
        .sort(),
      [-1, 0, 1],
    );
    assert.equal(articles.at(-1).id, t.id);
    assert.equal(articles.at(-1).title, t.title);
  }
});
test("每条关系可核对时间差，所有规律能回溯到有直接关系的报道", () => {
  for (const { articles, links, findings } of Object.values(news)) {
    assert.equal(links.length, 7);
    assert.equal(new Set(links.map((l) => [l.from, l.to].join("-"))).size, 7);
    assert.equal(findings.length, 2);
    for (const { from, to, kind, why, days } of links) {
      assert.ok(kind && why);
      assert.ok(Number.isInteger(days) && days > 0);
      assert.equal(
        days,
        (Date.parse(articles[to].date) - Date.parse(articles[from].date)) /
          86400000,
      );
    }
    for (const { ids, title, text } of findings) {
      assert.ok(title && text && !text.includes("{gaps}"));
      assert.ok(new Set(ids).size >= 2);
      for (const id of ids)
        assert.ok(
          articles[id] &&
            links.some(
              (l) =>
                (l.from === id || l.to === id) &&
                ids.includes(l.from) &&
                ids.includes(l.to),
            ),
        );
    }
  }
});
test("冬季流感能比较往年同期和年内先后，其他专题支持不同的关联", () => {
  const flu = news.flu;
  assert.deepEqual(
    flu.links.slice(0, 3).map((l) => l.days),
    [15, 18, 33],
  );
  assert.match(flu.findings[0].text, /15、18、33 天/);
  assert.deepEqual(flu.findings[1].ids, [1, 3, 5]);
  assert.deepEqual(
    [flu.links[6].from, flu.links[6].to, flu.links[6].days],
    [3, 5, 383],
  );
  assert.ok(news.care.links.some((l) => l.kind === "跨地区"));
  assert.ok(news.heart.links.some((l) => l.kind === "跨领域"));
  assert.match(news.renew.findings[0].title, /不固定/);
});
test("两篇都在依据中时展示最具体的关联规律，其余标为专题观察", () => {
  const flu = news.flu;
  assert.equal(linkedFinding(flu, flu.links[6]).index, 1);
  assert.equal(linkedFinding(flu, flu.links[2]).index, 0);
  assert.equal(linkedFinding(news.care, news.care.links[6]).direct, false);
  for (const data of Object.values(news))
    for (const l of data.links) {
      const { finding, direct } = linkedFinding(data, l);
      assert.equal(
        direct,
        finding.ids.includes(l.from) && finding.ids.includes(l.to),
      );
    }
});
