# InferPilot 周报 <起 YYYY-MM-DD HH:MM> 至 <止 YYYY-MM-DD HH:MM>（UTC+8）

<!-- 按 sglang release note 的样子汇报 InferPilot 的一周：先是读者可以据此行动的 Highlights，再按领域写 Full Notes，
     然后是 Breaking Changes & Upgrade Notes、Contributors 和完整变更记录。这是一份进度汇报，不发到 GitHub，英文版
     （`weekly_release.md`）和中文版（`weekly_release.zh-CN.md`）各一份：章节和章节名相同（两份都用英文章节名，中文版只
     翻译正文），表格、行内代码、数字和链接也相同，`tests/test_templates.py` 会检查。它依据的是仓库，而不是哪台机器上的
     运行：这个时间范围里 InferPilot 的 PR（已合入、没有合入就关闭、或者到范围结束时仍开着的，Full Notes 只汇报其中已合入的），
     以及来自 InferPilot 工作的 sglang PR，即从 `inferpilot/<slug>` 分支推送的、或者 InferPilot 的 PR 记为它自己移植的。
     每一行都链接到对应的 PR 或 issue。标题写明时间范围，默认从请求时间往前 7 天的 00:00 到请求的时间点，UTC+8：
     `scripts/weekly_report.py` 算出这个范围并收集周报要统计的内容，用 `--since` 和 `--until` 可以指定别的范围。某一节在
     这个范围里没有内容，就不写这一节。 -->

# Highlights

*合入 <m> 个 PR，来自 <c> 位贡献者，另有 <x> 个没有合入就关闭；来自 InferPilot 工作的 sglang PR 新开 <u> 个，合入 <k> 个。*

<!-- 三到六条，相当于 sglang 的 “What's new”，每条以一个加粗的小标题开头：本周 InferPilot 自己多了什么、给 AMD 上的
     sglang 带来了什么，附上对应的 PR，测过的附上数字。先写已合入的。 -->

* **<小标题>：** <变了什么，附上能说明它的数字>（[#<n>](<url>)）。

## Upstream pull requests

<!-- 本周新开、有改动或已合入的、来自 InferPilot 工作的每个 sglang PR，已合入的排前面。Gates：每个 gate 的结论，以 PR
     对它最新提交的记录、或者 feature skill 对它所写提交的记录为准，较早版本上的结果要注明；记录里写了没跑的写“未运行”，
     哪里都没有记录的写“没有记录”；CI 修复有 `failing_test`、没有 G5，issue 修复有 `issue_repro`，只有性能类 issue 才有
     G5。结果：收益和它的 workload，修复则写哪一项重新通过。Review 状态指上游的状态。 -->

| PR | 类型 | 模型 / 特性 | 平台 | Gates | 结果 | Review 状态 |
|---|---|---|---|---|---|---|
| [#<n>](<url>) <标题> | feature / issue / ci / perf | | MI30x / MI35x | <每个 gate 的结论，例如 G0-G2 通过，G3 未运行，failing_test 通过> | <收益和它的 workload，或者哪一项重新通过> | 已合入 / 已批准 / 要求修改 / 审阅中 / 已关闭 |

# Full Notes

<!-- 按领域分：先写本周 sglang PR 给 AMD 带来的改动，再写 InferPilot 自己的改动。
     在 InferPilot 自身的栏目（Runtime & Backend 至 Knowledge）里，一条写一个主题，不是一条写一个 PR。
     回答读者同一个问题的改动合在一起；后续 PR 取代了早期方案时也合在同一条。按读者使用这些功能的顺序排列主题，
     不按合入时间或 PR 编号排序。用正文语言的加粗短标题开头，先说本周结束时实际生效的行为，再给出有用的适用条件、
     例外或实测结果，末尾链接所有促成该结果的 PR。只有一项改动时可以直接写，不必加标签；主题根据本周内容来定。
     对照 `inferpilot.merged` 核对这些栏目：每个已合入 PR 都归到一个主题，不因合并描述而遗漏；Highlights、升级说明和
     Contributors 可以再次引用。中英文使用相同的分组、顺序和链接。Numbers 仍按 PR 计数，不按主题计数。 -->

## AMD feature porting

<!-- Upstream pull requests 表里类型为 feature 的 PR。 -->

* [Feat] [AMD] <scope>：<标题>（<测得的收益，或证明的一致性>）：[#<n>](<url>)

## Issue fixes

<!-- Upstream pull requests 表里类型为 issue 的 PR，各自挂在它来自的 issue 下，P0 在前；PR 修的是这个 issue 引出的另一个问题时，
     写明修了什么。 -->

* [#<n>](<url>) <标题>（<P0 / P1 / P2>）：<[#<n>](<url>) 修复了什么>；回复<已发出 / 没有发出>

## CI fixes

<!-- Upstream pull requests 表里类型为 ci 的 PR。 -->

* [<job>](<job URL>)：<类别>，<引起问题的 commit 或 PR>；由 [#<n>](<url>) 修复

## Performance

<!-- Upstream pull requests 表里类型为 perf 的 PR。 -->

* <模型>，<workload>：<收益，在同等预算下单独测得（G5）>（[#<n>](<url>)）

## Kernels

<!-- 本周的 PR 在 AMD 上支持的 kernel：新的 kernel，或者某个算子、模型、数据类型现在用上的 kernel。 -->

* <平台> 上 <模型或数据类型> 的 <算子>：<kernel>（[#<n>](<url>)）

## Runtime & Backend

<!-- InferPilot 的 runner，以及运行各个角色的 agent（Claude Code、claude -p、Cursor）：运行的日志、控制和结果。 -->

* <runner 或 backend 现在能为用户做什么>（[#<n>](https://github.com/At1a8/inferpilot/pull/<n>)）。

## Workflow & Gate

<!-- 每种模式都要经过的部分，从 Setup 到 PR：各个阶段、gate 和它们的测量方式、harness。 -->

* **<流程步骤或 Gate>：** <现在检查什么，在什么条件下运行>（[#<a>](https://github.com/At1a8/inferpilot/pull/<a>)、[#<b>](https://github.com/At1a8/inferpilot/pull/<b>)）。

## Task mode optimization

<!-- 写明涉及的模式（feature、issue、ci 或 perf）。例如 issue 和 ci 验证已有修复的做法相同时，这条规则只写一次。 -->

* **<模式与任务>：** <现在怎样处理这项任务，有什么例外>（[#<a>](https://github.com/At1a8/inferpilot/pull/<a>)、[#<b>](https://github.com/At1a8/inferpilot/pull/<b>)）。

## Daily community updates

<!-- scan、它关于 AMD CI、用户 issue、上游改动和 model support dashboard 的 scan log，以及 scan log 的分享。 -->

* **<扫描主题>：** <现在会在什么条件下记录或分享什么>（[#<n>](https://github.com/At1a8/inferpilot/pull/<n>)）。

## Container & environment setup

<!-- run_docker.sh、镜像和 bootstrap。 -->

* <搭建这个环境的人会看到什么变化>（[#<n>](https://github.com/At1a8/inferpilot/pull/<n>)）。

## Tests & GitHub CI

<!-- InferPilot 自己的测试，以及在每个 PR 上运行它们的 CI。 -->

* **<测试或 CI 的改进>：** <检查现在覆盖什么，或怎样运行>（[#<n>](https://github.com/At1a8/inferpilot/pull/<n>)）。

## Knowledge

<!-- 改动 InferPilot 知识库的 PR：feature skill、已知问题、编入索引的 sglang skill、ROCm 说明、reward hack。 -->

* **<经验或知识领域>：** <后续运行可复用的结论及其适用范围>（[#<n>](https://github.com/At1a8/inferpilot/pull/<n>)）。

## Breaking Changes & Upgrade Notes

<!-- 用户下次运行前必须改的东西：token 或它的权限、改名或删除的参数、bootstrap 或镜像的变化。先用一句加粗的话说明，
     再写怎么做。 -->

* **<变了什么>。** <怎么做>：[#<n>](https://github.com/At1a8/inferpilot/pull/<n>)

## Numbers

| | 已合入 | 没有合入就关闭 | 本周结束时仍开着 |
|---|---|---|---|
| InferPilot PR | | | |
| 来自 InferPilot 的 sglang PR | | | |

InferPilot 的 main 上改动了 <f> 个文件，+<a> / −<d> 行。

## Contributors

<!-- 本周编写、推送、review 或合入 InferPilot 工作的人，就像 sglang 列出新贡献者那样。 -->

* @<user>：<编写 / 推送 / review / 合入> [#<n>](<url>)

**完整变更记录**：https://github.com/At1a8/inferpilot/compare/<本周开始时的 main>...<本周结束时的 main>
