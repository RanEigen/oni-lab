# NixOS 单机实验队列

## 安装

在 x86_64-linux 上用桌面用户登录 GitHub CLI（RanEigen，需能创建私有库并读写 Issues）。若尚未登录，先运行 gh auth login。Codex 已登录才会产生可选诊断。请检查安装的提交。使用干净的 GitHub 克隆，旧 bundle 的 Git 历史不同。

```sh
nix shell nixpkgs#gh -c bash automation/setup.sh
```

脚本按 flake 构建固定版本，使用本机 nixpkgs 注册表，不写锁文件。首次查询控制库可能出现 404，随后尝试创建私有库。核验身份及可见性后，向 RanEigen/oni-lab-control 投放三项任务。重复安装按历史标题去重。启动用户级计时器，立即尝试一次，以后距上次结束约 5 分钟执行一次。需要用户会话存活、网络和 gh 的持久登录。不会设置开机免登录或修改系统配置。只部署一台主机。

```sh
systemctl --user list-timers oni-lab.timer
journalctl --user -u oni-lab.service -n 40
gh issue list -R RanEigen/oni-lab-control --state all
systemctl --user disable --now oni-lab.timer
systemctl --user stop oni-lab.service
```

最后两条用于停止。恢复用 systemctl --user enable --now oni-lab.timer。升级时先暂停，审核新提交，快进更新，再运行安装脚本。仅改变云端分支不会更新本机代码。遇到同名但不同内容的 unit 时安装器会拒绝覆盖。

游戏放在其他 Steam 库时，创建 ~/.config/oni-lab/env，写入 ONI_GAME_DIR="/绝对目录/OxygenNotIncluded"。可加 ONI_ADVISE=0 禁用建议。安装脚本默认启用诊断，仅在 blocked 或最终失败时调用一次只读 codex exec，输入为统计摘要，可能消耗套餐额度。输出仅保存在本机。不会把凭据写入仓库。不要把令牌放进 env。

## 任务协议 v1

仅处理私有控制库中 RanEigen 创建的普通 Issue。正文为空或严格等于 oni-v1，标题必须精确匹配。无自由参数，无 shell 文本。重跑请新建 Issue，重开旧 Issue 不会重跑。

| 标题 | 输入和验收 |
|---|---|
| [oni-v1] smoke | test_preflight 与 test_oni_lab 退出 0 |
| [oni-v1] interfaces | 无需存档，至少一条导入且同一候选库匹配全部入口。只证明名称匹配 |
| [oni-v1] serial | 编译 Rust 并使用 ONI_SERIAL 运行合成位型测试 |

```sh
gh issue create -R RanEigen/oni-lab-control --title '[oni-v1] interfaces' --body oni-v1
```

每轮最多处理一项。失败最多尝试三次。blocked 等待条件改变。结果先落 SQLite 再评论并关闭。评论含标记和 JSON，字段有 task、revision、attempts、status 及阶段或数字统计、构建号与哈希。网络恢复后补发，远端已有结果标记则只补关。单机锁避免并发，不保证分布式恰好一次。不要删除或重建控制仓库后沿用旧数据库。若无权读取私有库，请检查 GitHub 应用的仓库范围。

本地状态目录为 ~/.local/state/oni-lab/，按 Issue 编号和尝试次数保存原始输出及 advice.txt。不会自动删除。公开库不接收报告。定时器每轮使用 8 GiB 内存上限和 400% CPU 配额，30 分钟超时。用户服务能否实施配额取决于本机 cgroup 配置。

## 声明式部署（与上面的用户级安装二选一）

把 oniLab 输入锁定到已审阅版本，导入以下模块。先在同一版本运行 bash automation/setup.sh --seed-only 建立队列。通过现有 NixOS 配置部署。

```nix
{
  imports = [ inputs.oniLab.nixosModules.oni-lab ];
  services.oni-lab = {
    enable = true;
    user = "ran";
    advise = true;
    # gameDir = "/path/to/OxygenNotIncluded";
  };
}
```

## 离线验收

python3 -m unittest -v test_worker 使用模拟 GitHub 接口及真实本地 smoke。Rust 另用 nix build .#checks.x86_64-linux.rust-cell-replay。真实验收以私有库收到三个结果且版本正确为准。
