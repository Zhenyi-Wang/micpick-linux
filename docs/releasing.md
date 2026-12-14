# 发布流程与版本规则

## 版本规则

采用[语义化版本](https://semver.org/lang/zh-CN/)：`主版本.次版本.补丁`。

- `补丁`：修复 bug，不改变行为；
- `次版本`：新增功能，向后兼容；
- `主版本`：不兼容变更。`0.x` 阶段允许次版本携带不兼容变更，
  对外行为稳定后再进入 `1.0.0`。
- 预发布用 `-rc.N` 后缀，例如 `0.2.0-rc.1`。

## 单一版本源

版本号只在 `micpick_version.py` 里维护。以下位置自动引用，不要手写副本：

- 协议 `HELLO` / `HELLO_ACK` 报告的 `app_version`
- 状态面板标题
- 设置窗口底部
- `micpick_receiver.py --version`

## 发布步骤

1. 确认工作区干净、测试通过：

   ```bash
   python3 test_protocol.py
   ```

2. 修改 `micpick_version.py` 里的 `__version__`。

3. 更新 `CHANGELOG.md`：
   - 把 `[Unreleased]` 下的条目移到新版本段；
   - 新版本段写日期（`YYYY-MM-DD`）；
   - 重新留一个空的 `[Unreleased]`。

4. 如果需要，更新 README 顶部的“当前版本”链接。

5. 提交并打 tag（tag 名带 `v` 前缀，与 CHANGELOG 版本对应）：

   ```bash
   git add -A
   git commit -m "chore: 发布 v0.2.0"
   git tag -a v0.2.0 -m "v0.2.0"
   git push && git push --tags
   ```

## 日常提交与变更记录

- 提交信息遵循 Conventional Commits（`feat` / `fix` / `docs` /
  `refactor` / `test` / `chore`）。
- 每个面向用户的改动在 `CHANGELOG.md` 的 `[Unreleased]` 下记一行，
  分类用：`新增` / `变更` / `修复` / `移除` / `文档` / `其他`。
- 纯内部重构或不影响使用的维护性改动可以不进 CHANGELOG。