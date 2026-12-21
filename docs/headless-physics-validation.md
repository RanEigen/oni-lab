# Headless physics validation / 离线真实物理验收

## 目标与范围

不启动 Oxygen Not Included、Unity 或 Moono，由独立进程向真实模拟库提交固定输入，得到可复现的数值输出和实际模拟性能。允许首次准备时从合法本地安装提取库和配置，必要时单独录制复杂场景；日常实验不得依赖游戏进程。先用独立 Rust 物理模块打通有意义的工作负载，再尝试 Klei 原版 ABI；最终同一输入对照 Klei、Rust serial、Rust Rayon 和 CUDA。不要继续把合成传输测试当成真实物理进展。

沿用现有 oni-save、oni-trace、reference_smoke.py、seal_room.py、oni_lab.py、cell_pack.py、oni-grid-v2 和私有执行协议。保持现有格式向后兼容。不要重新创建一套 CLI 或回放格式。

## 源码证据（静态审计）

参考 ONI-SimDLL_Rust 提交 1f222992bde3f85dc6980d55c0a0acfd67909b83，根目录 simDLL_RS_Kit/simDLL_RS/。以下均是源码观察，不代表成功运行。

- Cargo.toml: cdylib + rlib，默认 feature 为空，d3-rayon 可选，Linux 依赖 libc；上游 README 明确当前 U60 发布仅 Windows，Linux build 不维护。Linux 源码存在不等于可编译，先实际构建，不使用 Windows 库替代 Linux ABI。
- tests/save_load_smoke.rs: make_save_data 和 begin_save_returns_correct_size_after_allocate：无 Unity 即可尝试初始化、AllocateCells、Load 和保存。内尺寸 4×4 对应带边框 6×6，v15 裸块为 29+36WH 字节。
- tests/sim_thread_smoke.rs:186、235、331：分别提交 200 轮 NewGameFrame/PrepareGameData，验证 ModifyCell 和 CellDiseaseModification 经帧同步写入内存。后两项可作为首个真实后端活动测试的入口。它们证明的是上游测试意图，不代表测试已通过，也不能把 ModifyCell 写入当作热扩散。
- tests/elements_smoke.rs:30、169：最小元素表数据由 count、164 字节元素记录及字符串组成；交互表含进程地址。跨进程重放必须记录实际引用数据，重新绑定指针。仅有 SIMSAVE 不足以恢复完整模拟环境。
- src/c2_physics/mod.rs:202–326：update_data 是实际子步入口，复制缓冲，执行活动区域、各物理阶段，更新 tick_count。无 active_regions 时 Rust 会回退整图，而源码注释说原版不执行该区域循环；跨后端实验必须显式提供非空活动区域。NewGameFrame 与 update_data 的子步数量不是同一概念。
- src/c2_physics/mod.rs:382–463、482–544：测试直接构造三种材料的全局属性表与 SimData，填充 cells 和 updated_cells，调用真实 update_data。液体用例预期左右转移 25、18.75，源质量余 56.25，并检查事件及流向。这是比温度写入合成会话更有价值的第一份离线物理样例，可复用其初始化思路，不把上游代码整份复制到本仓库。
- src/c2_physics/mod.rs:246–320 与 src/d3_rayon/mod.rs、scheduler.rs：默认不启用 Rayon；不同模式对单区域及多区域有不同调度。记录实际线程数，不仅记录配置。src/a_framework/stage_profiler.rs 有阶段计时累计和 drain_stages 接口，不能把各线程累计耗时当墙钟。
- src/a_framework/frame_sync.rs:162–249：game_sync 等待就绪、交换数据并唤醒 sim 线程。两次取数可用于上游 smoke 场景，但不得未经验证推断任意帧已完成。src/a_framework/save_load.rs:1735 起 begin_save 读取全局 SimData，1784 起注释说明读取 updatedCells；没有由函数签名提供的安全同步保证。真实驱动需在确认无写入者的边界采集；优先直接同步 update_data 的 Rust 内部实验，后续再验证外部 ABI 发布。

## H0：真实 Rust 构建与基线

本机或有工具链的隔离执行器，在独立目录使用经审查的上游提交，记录源码哈希、cargo 依赖锁、rustc -vV、平台与编译选项。当前源码快照没有 Cargo.lock；第一次解析后应保留实际锁文件，后续用 --locked，不要宣称初次构建已锁定。

在上游 crate 根目录，使用项目可复现的稳定工具链（目前 oni-lab 默认 shell 尚未包含完整 Cargo 工具链，需补充或单独 shell）：

```sh
cargo test --release --no-default-features --test save_load_smoke -- --test-threads=1
cargo test --release --no-default-features --test sim_thread_smoke -- --test-threads=1
cargo test --release --no-default-features --lib c2_physics::tests::update_data_spreads_liquid_to_vacuum_neighbor -- --test-threads=1
cargo test --release --features d3-rayon --lib -- --test-threads=1
cargo build --release --no-default-features
```

记录真实退出码、编译错误、测试数、产物哈希；加进程超时。若 Linux 构建失败，先定位 cfg、依赖或平台假设，再决定最小修复或 Windows 独立进程方案。不能以 cell_serial.rs 的合成测试替代上述结果。即使 Klei 未接通，H0/H1 可独立推进。

## H1：直接同步调用真实 Rust 数值算法（近期最高优先级）

在可构建的上游测试/独立 harness 中复用真实 update_data 和元素表初始化，不重写算法。每个 case 固定初始双缓冲、材料属性、边界、活动区域、随机种子、扫描方向和 tick_count。每个后端独立进程，避免全局状态残留。基准和候选共享同一输入清单，但使用独立生成的输出。

第一批 case：

| 场景 | 可验证的独立预期 |
|---|---|
| 4×4 内部液体扩散 | 上游测试定义的 25、18.75、56.25 质量与流向、事件 |
| 静止均温、无外源 | 温度不变（固定材料、无相变及其他热源） |
| 两格温差 | 依据参考公式独立计算，检查交换方向、无异常及能量收支 |
| 多格热梯度 | 串行基线逐子步导出，检查边界及长期误差 |
| 同元素气压 | 封闭场景质量守恒、非负，校验方向轮换 |
| 多区域 | 固定且不重叠的活动区域，核对事件及串并行一致性 |

第一个真实实验先使用直接调用 update_data；加入有序输入消息与 ABI 测试是后续工作。每次确认子步确实执行：实际 tick_count 增量、非静态用例预期的内部网格变化、独立参考输出。合成夹具只验证工具。

正确性运行输出原始 f32 bits、离散字段、有序事件及覆盖范围，优先复用 oni-grid-v2；完整运行时状态（方向、随机状态、队列、flow、背墙等）缺失时明确标注。至少比较 1/10/100/1000 子步（长程可按场景调整），报告首次不同步和字段，质量/热量账本必须计外部源汇。容差模式独立于 strict；短期小误差不能证明不会发生离散事件分叉。NaN、inf、正负零、ULP 要单列。静止场景不强制内部变化。

## H2：独立原版库 + 多后端 ABI

在本机合法安装的目标游戏版本查找实际 SimDLL ELF/PE；只读检查导出、依赖、调用约定、初始化与回调布局。不把 Rust 参考 ABI 当原版已知 ABI。必要时从托管程序集确认调用者的消息布局及输入顺序。可用独立宿主加载原版，不启动 Unity。需要的元素表、交互表、病菌表及其他初始化数据，先用小型手工案例；真实材料表必要时一次性从本地资源/游戏采集，禁止公开原始数据。

复用现有 seal_room.py --capture / reference_smoke.py --room 验收自身回放：先启动前快照，再非静态已处理帧，安全边界才启用双快照。现有封存是绑定具体 library SHA256 的自回放；跨后端不能直接要求候选库等于原版哈希。需明确分离 input/session identity、reference backend identity 和 candidate backend identity；每个都固定哈希，候选同输入但可不同库。保持现有 self-replay 严格检查，另建显式跨后端模式。

原版至少两次独立进程自回放得到同一发布序列、活动计数、网格和已覆盖事件，才作为候选的参考。若无法无游戏启动原版，记录缺失初始化条件，先完成 Rust 内部离线路线；不要伪造原版等价结果。

## H3：真正的性能测试

只对正确性门禁通过或明确标注差异的后端测量。正确性采样与性能测量分开。使用 release，相同负载、预热、实际子步数和机器条件，至少 5 次独立重复；预热后每轮建议至少 1000 子步或足够稳定的时长。报告：

- 单步 wall time 的 p50/p95/p99、实际已处理子步/秒、区域网格吞吐量（有效更新格数定义一致）。
- 同步实际执行时间，初始化/加载、序列化、日志、文件 I/O、进程启动另计。直接 update_data benchmark 与 ABI 端到端 benchmark 分开。
- CPU/GPU、工具链、编译 flags、线程数、区域数/面积、输入哈希、后端哈希、原始样本与误差报告。
- 独立的 CPU 单阶段热点及整步分析；线程累计 CPU time 不能当 wall time。CUDA 后期分开 kernel-only、transfer/sync 与总 wall time。
- 用非空单区域及多个不重叠区域覆盖并行门控，使用相同 case 和相同状态演化；避免把空真空/零步误判为加速。

现有 oni_lab.py bench 只测整条命令含进程启动，应保留为工具基准，不代替这里的 sim-step 测量。

## H4：GPU 单模块实验

从真实 CPU profile 决定模块顺序。优先热交换/病菌等局部计算，用真实 CPU 模块生成冻结输入与参考结果。先比较 bitwise，然后配置阈值做长期差异传播检查，关掉会改变运算顺序的快速数学选项。需要明确 FMA、subnormal、事件顺序和数据竞争。只有通过独立模块和整步误差检查后再考虑显存常驻和全模拟改造。

## 本轮验收与限制

本轮只新增研究文档：已静态审计固定上游源码、读取 oni-lab 当前文档与流程，未修改模拟代码、私有队列协议或本机执行器。当前云端无法 git clone（DNS 失败），且没有 cargo/rustc/nix，无法实际构建或运行仓库测试；未提交用户私有报告或游戏资源。本次没有真实物理性能数据。下一次代码工作以 H0 实际构建、H1 首个真实液体/热交换用例为交付，不再只增加合成边界测试。任何本机运行须经用户审核对应提交；实验任务只使用经批准的私有队列或本机终端。
