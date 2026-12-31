import test from "node:test";
import assert from "node:assert/strict";
import { topics } from "../src/data.ts";
import {
  agents,
  initial,
  feedbackFor,
  recommendations,
  records,
  threshold,
} from "../src/feedback.ts";
const [lin, chen, zhou] = agents.map((a) => a.name);
const rank = (name, demo = initial) => recommendations(name, demo, 0);
const ids = (rows) => rows.map(({ t }) => t.id);
test("演示角色有不同的推荐，新用户先按热度浏览", () => {
  assert.equal(rank(lin)[0].t.id, "flu");
  assert.equal(rank(chen)[0].t.id, "care");
  assert.deepEqual(
    ids(rank(zhou)),
    topics.map((t) => t.id),
  );
  for (const name of [lin, chen])
    assert.equal(feedbackFor(name, initial).length, threshold);
});
test("第十条不同新闻触发偏好排序，同一条改投不重复计算", () => {
  const votes = Object.fromEntries(
    topics.slice(0, 9).map((t) => [t.id, t.audience === "银发家庭" ? 1 : -1]),
  );
  const demo = { votes: { [zhou]: votes }, policy: {} };
  votes.flu = 1;
  assert.equal(feedbackFor(zhou, demo).length, 9);
  assert.deepEqual(rank(zhou, demo), rank(zhou));
  votes.outdoor = -1;
  assert.equal(feedbackFor(zhou, demo).length, 10);
  assert.notDeepEqual(ids(rank(zhou, demo)), ids(rank(zhou)));
  assert.deepEqual(rank(lin, demo), rank(lin));
  delete votes.outdoor;
  assert.deepEqual(rank(zhou, demo), rank(zhou));
});
test("管理员按新闻看到每个代理人的一条记录，改投或撤销后人数一致", () => {
  const demo = {
    votes: { [lin]: { flu: 1 }, [chen]: { flu: -1 } },
    policy: {},
  };
  const count = () => records(topics[0], demo);
  const before = records(topics[0], initial);
  assert.equal(count().up, before.up + 1);
  assert.equal(count().down, before.down + 1);
  demo.votes[lin].flu = -1;
  assert.equal(count().up, before.up);
  assert.equal(count().down, before.down + 2);
  delete demo.votes[lin].flu;
  assert.equal(count().down, before.down + 1);
  assert.equal(
    count().votes.length,
    new Set(count().votes.map((v) => v.name)).size,
  );
});
test("编辑操作影响推荐，不改动原始热度", () => {
  const original = structuredClone(topics);
  const demo = { votes: {}, policy: { catalog: 1, flu: -1 } };
  for (const name of [lin, chen, zhou]) {
    const list = rank(name, demo);
    assert.ok(
      ids(list).indexOf("catalog") < ids(rank(name)).indexOf("catalog"),
    );
    assert.ok(ids(list).indexOf("flu") > ids(rank(name)).indexOf("flu"));
    assert.equal(list.find((r) => r.t.id === "catalog").reason, "编辑精选");
  }
  assert.deepEqual(topics, original);
});
