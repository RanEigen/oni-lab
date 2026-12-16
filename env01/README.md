# 环境 01 · Linux 空网格快照

在可信的 x86_64 Linux 游戏安装上运行。关闭游戏和其他高负载任务。工具只读安装目录，在临时目录的独立子进程加载两个库。无需存档，不会替换游戏文件。原生库会执行代码，仅使用可信来源。

```bash
nix shell nixpkgs#git nixpkgs#rustc nixpkgs#cargo nixpkgs#gcc nixpkgs#python3 -c bash env01/run.sh
```

自定义 Steam 库可提前导出 ONI_GAME_DIR，值为包含 OxygenNotIncluded_Data 的目录。可导出 ONI_ORIGINAL_SHA256 校验原版库，取值来自本机已确认的 interfaces 报告。默认记录当次指纹。请核对 Steam build 与库来源。上游目标为 U60，Linux 支持未经上游维护，Steam build ID 与游戏内部版本号不能直接对比。

构建脚本固定 KeringFa/ONI-SimDLL_Rust 的 1f222992bde3f85dc6980d55c0a0acfd67909b83 与 Cargo.lock，使用 release 默认特性。首次构建需联网。编译器信息在 build/env01/compiler.txt。各次报告保存在 build/env01/run-*，包含本机路径，请保留在本机。已有库可独立运行下列命令，省略一端得到单端结果。

```bash
python3 ab_snapshot.py --original "$ORIGINAL_SO" --rust "$RUST_SO" --grid 256x384
```

每种尺寸按原版、Rust、Rust、原版分别新建进程。初始化并分配空白网格后，每个进程预热 5 次，采样 30 次。单次计时包括 BeginSave、复制到 Python 字节串及 EndSave，含 ctypes 调用开销。校验、哈希、初始化、文件操作在计时外。4×4 用于连通性，64×64 和 256×384 用于观察规模变化。结果不覆盖物理步进、加载存档或游戏 FPS。

要求 SIMSAVE v15 和一圈边界。每次快照检查格式和 SHA-256。双端一致时给出原版中位耗时除以 Rust 中位耗时的比值，大于 1 表示这项操作 Rust 更快。双端不一致退出 1，不计算比值。进程异常、超时、尺寸错误、单端不稳定或重复库退出 2。脚本遇到失败即停止。只对相同机器、编译配置与负载下的样本做解释。
