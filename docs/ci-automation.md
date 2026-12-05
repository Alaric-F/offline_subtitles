# 测试、PR 与自动合并

这套流程使用公开仓库的标准 Ubuntu / Windows runner。没有 GPU runner、付费 runner 或自动发布 Release。仓库转为私有时，自动执行的 jobs 会停止；不得把公开仓库的运行授权延用到私有计费。

## 验证门禁

`Continuous validation` 在 `main`、`develop`、`feature/**`、`integrate/**`、`ci/**` 推送，以及面向 main 的 PR 上执行，也可手动触发。各验证 job 使用同一份源提交与捕获的 main 提交，先检查拟合并内容，再运行：

- Python 后端、文件输出、取消、打包与自动合并策略回归；使用真实 FFmpeg，安装的是小型测试依赖。
- Windows MSVC 编译、C++ 进程协议与布局 CTest。
- 最终冻结的 CPU 后端、官方 `.pt`、真实样片与 C++ 界面验收入口。验证始终保持 worker stdin 管道打开，以覆盖此前初始化死锁条件。

最后的 **`Required validation`** 只有在所有依赖 job 均为 success 时才通过；失败、取消或跳过都不能冒充通过。分支规则只需绑定这个稳定名称，并将来源限制为 GitHub Actions（app ID 15368，已从本仓库实际 check run 核对）。

自动 CI 保留验证记录 3 天，不重复上传约 421 MB 的开发组件。`native-develop.yml` 仍可手动运行并保存独立 app / CPU 后端 / 模型组件，复用同一个 Windows 检查工作流。

## 自动 PR 和合并范围

只管理本仓库的 `develop` 和 `feature/**` → `main`。`integrate/**` 和 `ci/**` 会测试，但不擅自开启自动 PR；用于基础验收和流程自身的首次部署。fork PR 会以只读权限测试，不参与自动合并。

受信任的默认分支 `Managed pull requests` 工作流监听 CI 事件，不检出、不执行待合并分支的脚本，也不下载其产物。它为当前源提交创建或复用 PR。默认分支保护必须可核验，缺少保护、strict 检查或对应 Actions 来源时停止，保留 PR。规则集还必须报告当前 Actions 调用者 `current_user_can_bypass=never`；不把无管理权限时省略的 bypass 列表误当成空列表。

检查仍在运行时启用 GitHub 原生 auto-merge，让服务器等待必需检查。若首次接管的 PR 已经全部通过，则通过 GitHub 的受保护合并接口提交准确的 `expectedHeadOid`；同样不能绕过 strict 检查。出现新提交、冲突、失败、草稿或关闭状态时不使用旧的成功结果合并。

main 更新后，落后的受管理 PR 会按 `expected_head_sha` 更新分支，再显式 dispatch CI。显式触发是必要的：`GITHUB_TOKEN` 更新分支的 push 事件通常被抑制；部分 GitHub.com 版本会为机器人 PR 事件生成待审批 workflow。补偿流程会显式 dispatch 同一受管理分支的只读 CI，不批准外部 workflow。分支更新冲突时停止，不强推。合并保留 merge commit，便于 develop 长期同步与回退。

每个分支的事件分别排队；另外配置每 15 分钟一次的轻量状态核对（实际调度可能延迟，也可手动运行）。它检查受管理分支的最新 CI 状态，补建遗漏的 PR，并在原生 auto-merge 晚于回调完成时继续更新其余 PR，避免机器人合并未触发 main push 后停滞。没有代码变化时不重复构建组件。

## 一次性仓库配置

工作流文件不能自行赋予仓库管理权限。启用前需要以下真实设置，不能仅靠一份 YAML 宣称已受保护：

1. Settings → General → **Allow auto-merge**。
2. Settings → Actions → General → **Allow GitHub Actions to create and approve pull requests**。该开关同时控制创建 PR；本脚本不会代替人批准 review。默认 token 权限保持 read，各工作流按需要声明权限。
3. 为 main 启用 [.github/main-ruleset.json](../.github/main-ruleset.json) 对应的规则：必须经过 PR、必须通过当前 main 基线的 `Required validation`，禁止删除/强推，不设置 bypass actor。

规则文件可以由具备仓库 Administration 权限的身份在核对现有规则后创建：

```bash
gh api --method POST repos/Alaric-F/offline_subtitles/rulesets \
  --input .github/main-ruleset.json
```

已有同名规则时应更新原规则，避免重复创建。也可在 GitHub Rulesets 页面配置同样的条件。推荐 ruleset：工作流能通过公开的有效分支规则接口核验 strict 与检查来源；经典 branch protection 的管理读取接口可能不向 Actions token 开放。

首次检查发现仓库 `allow_auto_merge=false`、main 未保护；当前 Codex integration 对 Actions 管理与 branch protection 接口返回 HTTP 403。这是配置权限限制。只有设置实际保存、受信任工作流上线，并通过一次真实 PR → CI → 合并验证后，才能将自动合并标记为已启用。

软件包公开发布、GPU 实机验收和私有长音频验收仍独立进行，不由代码合并成功代替。
