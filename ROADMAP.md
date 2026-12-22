# 缺氧 GPU 研究路线

每阶段保存输入、构建版本和验收结果。已有 oni-save 用于存档时点检查，已有 Python diff 用于比较发布快照。

| 顺序 | 小项目 | 可验收成果 |
|---|---|---|
| 1 | 离线录制与回放原型 | 合成后端按顺序消费重复消息、推进并校验每次发布，损坏或漏录会报错。 |
| 2 | 原版单房间录制与自回放 | 依赖本地游戏。记录初始化、完整消息载荷、步进及发布边界；将指针引用的数据序列化。用同版本 Klei 库回放，逐次核对格子和事件。 |
| 3 | Rust CPU 对照 | 在同一录制上分别运行串行和并行，报告相对原版的首次分歧、受影响格子和阈值统计。 |
| 4 | 单阶段 GPU 实验 | 先测 CPU 热点，从选定阶段导出输入，比较 CPU/GPU 输出，再接回整步检查误差传播。 |
| 5 | 端到端评估 | 对单世界及多世界重复同一负载，报告模拟步耗时、尾部延迟、GPU 传输及同步开销，同时附正确性报告。 |

## 第一个项目

在 Linux / NixOS 上使用 C++23 和 zlib。

```sh
g++ -std=c++23 -O3 oni_trace.cpp -lz -o oni-trace
./oni-trace demo > sample.trace
./oni-trace replay sample.trace
env ONI_TRACE="$PWD/oni-trace" python3 -m unittest -v test_trace
```

合成状态从 10 开始，连续输入两次 3，推进时按倍数 2 消费队列，首次发布预期 22；再输入 4 并推进一次，第二次发布预期 26。预期值硬编码于样例，回放器独立计算。文件头 ONITEST1 标明合成格式，随后按小端写入定长记录，包含连续序号、类型和两个参数。CRC32 覆盖结束记录之前的所有记录。此原型的标量载荷与整数计算只用于验收录制顺序，真实 ABI、可变长度消息和多世界快照在第二阶段适配。

## M2 本机检查

运行 python3 preflight.py 自动检查常见 Linux Steam 路径。自定义 Steam 库可用 --game-dir 指定游戏目录，--save 指定实验起始存档。它只读取文件，记录模拟库、托管程序集、存档哈希和可取得的版本标识。退出码 0 表示文件齐备，1 表示缺少输入，2 表示读取失败。哈希标识本次使用的文件，原版来源需由游戏安装确认。Steam 构建 ID 和存档写入时的游戏 build 属于不同标识。下一步依实际使用的平台和构建适配录制器，采集单房间短轨迹并逐次核对原版自回放结果。

### M2 离线进度：单条消息的变长载荷

`message_frame.hpp` 提供 C++23 的 `record_message` 和 `read_message`。适配器传入消息类型、已去除机器指针的正文、按字段顺序排列的引用区段。写入在调用内完成；读取后每段由返回对象持有。适配器负责从具体构建的消息定义提取字段，以及回放时重新绑定指针。空段表示长度零；若消息区分空指针与非空零长度，或需要记录别名关系，适配器应在正文编码这些语义。

帧为 ONIMSG01、u32 类型、u32 引用段数、正文、各引用段、u32 CRC32。每段前置 u32 字节数，整数均为小端。校验覆盖魔数之后至 CRC 之前的全部字节。正文与引用数据合计最多 64 MiB，最多 1024 个引用段。帧可相接，完整会话的步进、发布边界及结束校验由外层负责。M1 的 ONITEST1 仍可独立回放。

在项目 flake 开发环境内运行 `cmake -S . -B build && cmake --build build && ctest --test-dir build --output-on-failure`。当前测试使用合成字节并复用源缓冲区。下一步将该帧接入离线会话录制及回放，验收跨步重复消息、逐次发布、漏帧与尾部截断。原版 ABI 及单房间自回放仍待本机验证。

### M2 离线会话回放

`oni-trace session-demo > sample.session` 写出两步合成录制，`oni-trace replay sample.session` 自动识别 ONISESS1。每条 input 控制记录后紧跟完整 ONIMSG01 帧。外层沿用 M1 的小端控制记录、连续序号和发布边界；会话 CRC32 按顺序覆盖结束前的控制记录，并在每条 input 后纳入已校验的内层 CRC32（小端 u32）。结束记录必需且必须位于文件末尾。

合成适配器识别类型 1、单字节正文和一个变长引用段，以无符号 32 位算术依次消费输入。第一步含两条相同消息和一条不同长度的消息，第二步再次使用首条消息。两次发布分别核对 420686 和 420898。可用 `env ONI_TRACE="$PWD/oni-trace" python3 -m unittest -v test_trace` 验证两代格式。下一步需要本机游戏构建、对应消息定义和单房间起始存档，以确定实际初始化、步进及发布接口。

### 原版构建的接口清单和起始模拟块（Linux）

在项目目录运行以下命令。把最后的存档参数替换为实际路径；非默认 Steam 库另加 `--game-dir`。尚无存档时可以省略 `--save`，此时仍输出已找到的接口，退出码 1 提示缺少起始存档。

```sh
nix develop
python3 preflight.py --interfaces --save /path/to/start.sav > preflight.json
cmake -S . -B build && cmake --build build
./build/oni-save extract-sim /path/to/start.sav > initial.simsave
```

`sim_pinvoke_rows` 保留 monodis 在 Assembly-CSharp.dll 的 ImplMap 表中匹配到的 SimDLL 行。每个 ELF 模拟库的 `dynamic_exports.symbols` 来自 GNU nm 的动态符号表。空列表表示本次没有匹配项；动态查找、其他程序集和参数指向的布局需另行核实。接口清单用于选择待核实的入口，不能证明调用顺序或内存所有权。命令失败时先查看标准错误及退出码。

`extract-sim` 复用存档块边界检查，将带 SIMSAVE 文件头的原始模拟块写到标准输出，支持压缩和未压缩存档。仅在命令成功后使用输出，保留原始存档供游戏加载；该块仅覆盖模拟数据。下一次原版适配先核对接口清单，再采集实际调用和第一次发布。

### M2 按实际发布边界核对快照

比较命令仍为 `python3 oni_lab.py diff reference.jsonl replay.jsonl`。使用 `oni-grid-v2` 文件头时，每帧另含从 1 连续递增的整数 `publication`。整数 `step` 可以从任意非负值起步、保持或前跳。两份快照须采用相同格式。若发布对应的步号不同，报告两端步号；若内容不同，报告发布序号、步号及首个不同格子或事件。相等时报告发布总数。沿用退出码 0（相等）、1（内容或边界分歧）、2（输入错误或不可对齐）。v1 保留逐步对比。

本轮合成验收使用步号 0、3、3、8，在第三次发布注入格子和事件差异，并覆盖错步、缺号、重号及步号倒退。原版录制与自回放尚待本机验证。下一项离线验收是让 C++ 合成会话回放器在每次发布时导出 v2 快照，直接与独立预期快照对比。

### 离线回放导出与逐次发布验收

`oni-trace frames` 在每个通过校验的发布边界输出一行格子数据。合成后端每次 advance 计一步，唯一格子保存整数 state，事件列表为空。使用以下命令生成完整 v2 文件。导出成功后才替换目标文件，截断或校验失败时保留原目标。

```sh
./build/oni-trace session-demo > sample.session
python3 oni_lab.py export-snapshot sample.session replay.jsonl --tool ./build/oni-trace
python3 oni_lab.py diff examples/session-reference.jsonl replay.jsonl
```

固定参考文件包含输入 SHA-256 和两次发布的预期状态 420686、420898。单元测试另覆盖第二次发布的值偏差及截断会话的导出失败。

### M2 合成会话的独立发布边界

`oni-trace boundary-demo` 写出 ONISESS2 合成会话。沿用 ONISESS1 的消息帧、顺序号、CRC 和结束记录，advance 与 publish 独立记录。每次 advance 消费排队输入并增加一步；publish 观察当前状态，发布序号从 1 开始连续递增。ONISESS1 和 ONITEST1 保留每次 advance 后必须紧跟一次 publish 的规则。

用 `./build/oni-trace boundary-demo > boundaries.session` 生成样例，再用 `./build/oni-trace frames boundaries.session` 检查。四次发布的步号为 0、2、2、3，格子状态为 10、420686、420686、420898。当前仅验证合成状态；原版发布时机需从实际游戏调用采集。下一项离线验收是记录和导出有序事件，在两个格子快照相同的发布之间检测事件差异。

### M2 合成事件录制与自回放

`oni-trace event-demo` 输出 ONISESS3。每次 advance 按输入顺序为本批消费的消息生成 marker，载荷 value 为合成消息解码值（u32）。自上次发布以来的事件跨 advance 累积，发布后清空。录制端在 publish 前连续写入期望事件（控制类型 6，argument 为 value，auxiliary 为 0），会话 CRC 覆盖这些记录。回放端从输入独立生成事件，逐项核对内容、顺序与数量，然后导出实际产生的事件。

```sh
./build/oni-trace event-demo > events.session
python3 oni_lab.py export-snapshot events.session events.jsonl --tool ./build/oni-trace
python3 oni_lab.py diff examples/event-reference.jsonl events.jsonl
```

合成参考的第 2、3 次发布都在第 2 步，格子状态均为 420686，事件分别为 [212, 212, 34] 和空列表。原版事件类型、数据布局与生命周期仍需在目标游戏构建中确认。下一项离线验收是将起始存档、游戏构建指纹、轨迹和参考快照绑定为可校验的实验清单，回放前检测输入混用。

### M2 可迁移实验清单

在录制文件和参考快照都已关闭后，用以下命令绑定本次实验。对同一组文件，安装根目录和实验目录均可迁移。清单记录托管程序集、各相对路径下模拟库、起始存档、会话和参考快照的 SHA-256，以及存在时的 Steam build ID。创建和复核均检查参考头内的输入哈希并逐行验证发布格式。

```sh
inputs=(--game-dir "$game" --save "$save" --trace events.session --reference examples/event-reference.jsonl)
python3 experiment.py create "${inputs[@]}" > experiment.json
python3 experiment.py verify experiment.json "${inputs[@]}" && ./build/oni-trace replay events.session
```

verify 返回 0 表示指纹匹配，1 会列出和清单不同的角色，2 表示文件缺失、快照无效或轨迹与参考无法配对。当前支持项目已有的合成会话及 v2 参考快照。合成回放只消费轨迹，清单记录的安装和存档是实验上下文；原版录制端仍需在采集时写入实际加载的输入指纹。下一项离线验收是为录制会话增加可选的初始化上下文记录，在回放前识别首次建清单时已经配错的存档或构建。

### M2 录制初始化指纹

`python3 experiment.py record-demo --game-dir "$game" --save "$save" --tool ./build/oni-trace > bound.session` 在合成录制开始前扫描指定安装与存档。新格式 ONISESS4 在魔数和初始化记录之间写入两个连续的 64 字节小写十六进制 SHA-256，分别对应构建和存档。构建摘要取自清单 build 对象的 UTF-8 编码（项目 dump 函数，键排序），存档摘要覆盖文件全体。会话 CRC 从这 128 个字节开始计算，其余记录与 ONISESS3 相同。

export-snapshot 可直接导出该轨迹；create 与 verify 会先核对录制时指纹，再校验参考快照。参考头的 input_sha256 应对应完整的新轨迹。旧格式继续支持。该样例记录指定文件的身份，尚未调用原版库加载这些文件。下一项离线验收是将从起始存档提取的 SIMSAVE 初始化块及其长度、摘要与会话关联，验证初始化数据可随录制迁移。

### M2 初始化块随会话迁移

`python3 init_pack.py create room.zip --trace bound.session --save start.sav --trace-tool ./build/oni-trace --save-tool ./build/oni-save` 读取录制时带有存档指纹的 ONISESS4 会话。打包器在私有副本上核对存档指纹，运行合成回放，再调用 C++ 提取器取得 SIMSAVE 块。新建 ZIP 包包含 record.session、initial.simsave 和 init.json；清单记录两份数据的字节数、SHA-256 及源存档指纹。已存在的目标会保留。

迁移后运行 `python3 init_pack.py verify room.zip` 可在没有原始存档和安装目录的情况下校验包内容，再用标准 ZIP 工具取出初始化块。合成后端尚未加载该块。下一项离线验收是从同一初始化块读取单房间初始格子并导出第 0 步快照，以已知格子值逐项对照。

### M2 从包内初始化块导出第 0 步格子

`python3 init_pack.py initial-snapshot room.zip initial.jsonl --save-tool ./build/oni-save` 在校验包摘要时复制同一份初始化块，再由 C++23 解码 v15 的三段格子数组。输出 oni-grid-v2 的第 1 次发布，step 为 0，input_sha256 取包内会话摘要。padded 世界使用含填充网格的行优先坐标，五个浮点字段保留 32 位原始位型，三个元素或疾病标识按无符号字读取，疾病数量为有符号整数。输出成功后才替换目标文件。

此帧表示存档中的初始格子。当前包和测试均标记为 synthetic；原版库加载后的首帧仍需实际采集。离线验收覆盖 2×2 格子的九个字段、负零、NaN 载荷、无穷及单比特差异的坐标定位。下一项是把初始化格子作为合成回放后端的初态，验证局部消息只改变指定格子与字段。

### M2 从初始化块回放单格温度消息

```sh
./build/oni-save record-temperature 1 0 7fc0abcd > temperature.msg
python3 init_pack.py replay-cell room.zip replay.jsonl --message temperature.msg --save-tool ./build/oni-save
```

该合成实验单独录制一条 ONIMSG01 消息（类型 2，正文含三个小端 u32：含填充网格的 x、y、目标温度原始位型）。回放从已校验包内的 v15 初始化块开始，在第 0 步发布初态，再应用消息并在第 1 步发布全部九个字段。快照输入摘要绑定会话、初始化块和消息的三个 SHA-256，按上述顺序以项目 dump 序列化为 JSON 数组后计算 SHA-256。坐标越界、载荷损坏、截断或多余字节会使导出失败。包内原有的标量会话提供输入身份，这次单步实验的更新由额外的消息文件驱动。

下一项是把格子消息纳入有顺序号、步进和发布边界的会话，在两个发布之间对同一格子连续写入，检验实际消费顺序。

### M2 格子会话的消费顺序

```sh
./build/oni-save record-temperature 1 0 3f800000 > first.msg
./build/oni-save record-temperature 1 0 40000000 > second.msg
./build/oni-save record-cell-session publish input first.msg input second.msg publish advance publish > cells.session
python3 init_pack.py replay-cell-session room.zip replay.jsonl --session cells.session --save-tool ./build/oni-save
```

ONICELL1 以独立文件保存格子操作，使用包内 v15 初始化块。每条操作使用带 CRC 的 ONIMSG01 帧，正文前四字节是从零递增的小端序号。类型 2 随后携带十二字节温度消息，3 推进一步并依序消费队列，4 发布当前状态，5 结束。结束时要求队列已清空且至少发生过一次发布。上例的三次发布对应步号 0、0、1；第二次发布仍为初态，第三次发布才出现对目标格子的最后一次写入。下一项是把格子会话及其独立参考快照纳入同一个可迁移实验包，迁移后直接回放和比较。

### M2 单包迁移与逐次比较

```sh
python3 cell_pack.py create experiment.zip --init room.zip --session cells.session --reference reference.jsonl
python3 cell_pack.py compare experiment.zip --save-tool ./build/oni-save
```

创建命令接收实验者提供的 v2 参考快照，校验发布序号、字段和输入指纹，再将初始化包、格子会话和参考文件的字节数及 SHA-256 写入清单。目标文件须为新文件。迁移后，compare 校验包内数据，调用 C++23 后端回放，用已有 diff 比较发布边界、格子与事件。退出码 0 表示一致，1 表示发现可定位的分歧，2 表示输入损坏、无法对齐或回放失败。

测试从已知的 2×2 初态及温度写入规则独立构造三帧参考。删除全部散件后能复现三次发布，并能定位最后一帧温度的一位差异。当前实验包只支持合成格子会话。下一项是在发布数量不一致时区分少发与多发，报告首个未配对发布的序号与步号。

### M2 报告首个未配对的发布

当两份 v2 快照的共同前缀一致且一侧先结束时，`oni_lab.py diff` 与 `cell_pack.py compare` 返回码 1。reason 中的 missing_publication 表示回放少发，extra_publication 表示回放多发；publication 和 step 来自较长一侧的首个未配对帧，expected_publications 和 actual_publications 分别是参考与回放的总数。尾部按流读取并继续校验；出现缺号、重复号或非法帧时返回 2。更早出现的格子、事件或步号分歧仍优先报告。

合成包验收覆盖参考 5 次／回放 3 次（首个未配对发布 4，第 1 步）以及参考 1 次／回放 3 次（首个未配对发布 2，第 0 步）。下一项离线验收是让格子会话同时产生有序事件，用同一份可迁移实验包对齐格子和事件的首次分歧。

### M2 格子与温度写入事件联合回放

`oni-save record-cell-session --events publish input first.msg advance input second.msg advance publish publish` 输出 ONICELL2。旧命令继续输出 ONICELL1。每次实际消费温度写入时，合成后端产生一条 temperature_write 事件，载荷为含填充网格的 x、y 和原始 f32bits 温度。事件按消费顺序跨步累积，发布时导出并清空；写入相同位型也产生事件。结束前需发布已产生的事件。实验包仍用 cell_pack.py create 和 compare。

合成验收在两次推进中向同一格子写入 1.0、2.0、2.0。四次发布的步号为 0、0、2、2。独立参考在第三次发布期望三条事件，第四次期望空列表。分别改动参考的事件顺序和格子温度的一位，都能在第三次发布定位首次分歧。原版事件定义与采集仍待本机确认。下一项是用这份合成工作负载建立可复用的固定参考实验包，供后续 Rust 串行基线读取同一输入并对照。

### 固定的跨后端合成对照包

`examples/grid-events-v1.zip` 保存上一轮联合回放样例的完整输入与独立参考，整包 SHA-256 为 `bbdb5e4cfeb95265cb835b58216323c439f8b7d30628bf8d002923d037b91b2d`。包内 init.zip 提供 initial.simsave 与上下文会话，cells.session 提供 ONICELL2 操作，reference.jsonl 保存依据 2×2 初态和三次温度写入手工指定的期望帧。manifest.json 绑定各成员。比较不同后端时使用此固定文件，保留相同输入摘要。

在项目 flake 中构建后运行 `python3 cell_pack.py compare examples/grid-events-v1.zip --save-tool ./build/oni-save`。四次发布的步号为 0、0、2、2。第 3 次发布中，格子 (1,0) 的温度位型为 40000000，事件按序携带 3f800000、40000000、40000000；第 4 次发布的事件列表为空。回归测试直接读取已提交的包并校验其摘要。下一项是让 Rust 串行后端读取该包的 v15 格子与 ONICELL2 记录，输出可由现有比较器逐次核对的快照。原版单房间验收仍需目标游戏构建及存档。

### Rust 串行合成回放的首次接入

`cell_serial.rs` 接受现有打包器的 replay-cell-session 调用，独立解码 SIMSAVE v15、ONICELL2 操作及消息 CRC32。推进时依序写入格子，在发布时导出九个字段和有序事件。复用 Python 包校验和比较器。此版本只处理 ONICELL2 的合成温度写入。

```sh
nix develop
rustc --edition=2021 -O cell_serial.rs -o cell-serial
python3 cell_pack.py compare examples/grid-events-v1.zip --save-tool ./cell-serial
```

`nix flake check` 也会编译 Rust 后端并运行固定实验包，比较失败时检查失败。本轮运行环境未提供 rustc 和 Nix；Rust 编译和四帧一致性仍待验证。下一项是先运行上述检查，再用包含非零疾病计数、符号零和 NaN 位型的初态交叉验证。

### 串行后端的特殊位型验收

`test_serial_bits.py` 从固定实验包取同一段 ONICELL2 操作，换用独立构造的 3×2 合成 v15 初态。检查四次发布的九个字段和有序事件，覆盖有符号疾病计数的两个端点、无符号高位标识、负零、正负无穷、最小正次正规数和两个不同的 NaN 位型。第二格初始 NaN 在前两次发布保持原始位型，推进后该格变为 40000000；其余格子逐位对照。通过 ONI_SERIAL 选择被测后端，也可用已有测试环境的 ONI_SAVE 指向 C++。

在 flake 开发环境中编译 Rust 后，可运行 `ONI_SERIAL="$PWD/cell-serial" python3 -m unittest -v test_serial_bits`；flake 检查也包含这一项。本轮已在 C++23 上执行，环境仍缺少 rustc 和 Nix。下一项是用 Rust 实机运行相同测试及固定包比较，再进入并行基线。

### M2 增量录制入口（合成格子协议）

C++ 调用方可用 `oni::capture::CellRecorder recorder(stream, true)` 在每次回调中依次调用 temperature(x, y, bits)、advance()、publish()，结束时显式调用 finish()。stream 的生命周期覆盖整个录制；同一会话按调用顺序串行写入。false 和 true 分别选择 ONICELL1 和 ONICELL2。写入失败后该实例拒绝续写，未消费的输入和未发布的事件不能提前结束。命令行录制也复用这一入口。

本轮从回调重建了固定实验包中的 324 字节 cells.session，逐字节相同，SHA-256 为 `16b8b69114dc46cd3b83061ffa1b6d87f9e885c4e72ae666fb7d75c9283cde2a`。C++ 两项原生测试和 26 项 Python 测试通过。该入口仅验证合成协议；真实游戏适配仍需本机接口。Rust 编译仍待具备工具链后优先执行。

### M2 托管导入与原生导出逐项对照

`python3 preflight.py --interfaces --game-dir "$game" --save "$save"` 在已有接口清单上增加 sim_import_matches。每条可解析的 ImplMap 行保留原文，取括号内的原生入口名，按库相对路径分别报告 exported、absent 或 uninspected。比较区分符号大小写，识别 ELF 默认符号版本；未知行标为 unparsed。该表描述已检查文件中的名字对应关系，调用签名、参数布局和实际加载的库仍须在目标构建确认。

合成验收使用两份实编 C++23 ELF 库、一个非 ELF 占位文件和模拟的 ImplMap 行，覆盖托管别名、默认版本符号、大小写差异和缺失符号。原版结果待本机采集。后续取得原版清单时，优先核对初始化、输入、步进、发布四类入口与参数签名；Rust 工具链可用时先执行现有固定包和特殊位型验收。

### M2 初始化格子的受影响范围

`oni-save grid-diff A.simsave B.simsave` 比较通过 extract-sim 提取的两个 v15 裸块。要求网格尺寸和原点一致。一次行优先扫描给出九个字段各自发生位差异的格子数，以及跨字段去重后的 affected_cells。统计范围为格子数组，浮点比较保留正负零和 NaN 载荷差异。退出码 0 表示格子相同，1 表示有差异，2 表示输入错误。可与已有 query 的单字段数值阈值统计配合使用。

3×2 合成测试中，第一个格子同时改变 NaN 载荷和疾病计数，最后一个格子的墙体质量由正零改为负零。三个字段各计一次，总共影响两个格子。下一项仍是取得目标游戏库与起始存档后，对原版初始化与首次发布做逐格核验；Rust 工具链可用时运行已接入 flake 的两组基线验收。

### M2 原生接口的指针重绑定验收

`python3 -m unittest -v test_pointer_abi` 编译 C++23 合成共享库与录制／回放程序。两个独立进程调用同一个库。测试接口在 input 中暂存借用指针，到 advance 时才读取缓冲区，并检查 selected 是否指向该缓冲区中的具体元素。录制帧保存完整缓冲区和小端偏移，使用独立哨兵表示空指针；回放在重建指针前校验偏移，并持有底层字节至 advance 返回。

三个固定步覆盖内部指针、空指针与偏移零，以及录制端复用同一缓冲区。逐次预期状态为 234、240、347。即使帧 CRC 正确，越过缓冲区的偏移也必须在调用前报错。此测试只描述所编译合成库的所有权协议。原版适配仍须由游戏构建确认调用签名、指针布局和释放时点。

### M2 跨进程指针回放的步进与发布边界

原生指针测试程序新增 record-session 与 replay-session，用 ONIPTR01 测试流保存输入、步进、发布和结束记录。每次发布的期望值来自录制进程实际调用 fixture_publish() 的结果；回放进程只在 advance 时消费借用的缓冲区，逐次比对原生发布值。结束记录的 CRC32 按顺序累计各帧校验值，用于发现整帧漏录。先前的三帧输入样例仍可独立运行。

合成验收在步号 0、0、1、1、3 发布，结果为 10、10、234、234、347，覆盖已提交输入尚未消费、同一步重复发布和跨两步发布。测试还覆盖修改观测值、完整发布帧缺失、尾部截断及追加字节。该测试协议仅描述合成共享库，原版适配仍需核对目标构建。下一项原版验收是记录实际输入提交与首次消费之间的发布边界，确认缓冲区的持有时点。

### M2 同一步内的多条借用指针

合成原生库按输入顺序暂存借用指针，advance 时消费整批输入；回放端为每条消息保留独立的拥有者，整批消费后统一释放。测试程序的 record-batch 模式沿用 ONIPTR01，两个独立缓冲区在同一步提交，步进前插入一次发布。为观测消费次序，合成库对批中第 n 条输入的贡献乘以 n（从 1 开始）。旧的单输入样例数值保持一致。

`python3 -m unittest -v test_pointer_abi` 在不同进程录制和回放，检查五次发布 10、10、246、246、359。对调两条 CRC 均正确的输入帧后，第 3 次发布（步号 1）报告预期 246、实际 464。该结果覆盖合成接口中并存缓冲区的寿命和消费次序。原版消费时点、接口签名与实际输入批次仍需本机构建核验。

### M2：按 Rust 参考样例保存 AllocateCells 批调用

`allocate_batch.hpp` 提供 C++23 录制与回放入口。一帧保存一次正计数的 SIM_HandleMessages 调用，约定 AllocateCells ID 1092408308、每条 10 字节；条数由完整载荷长度还原。尺寸不匹配会在录制前拒绝；回放先验证帧，再将连续缓冲区交给同步调用方。该入口只用于这一参考布局。

依据为 ONI-SimDLL_Rust-main.zip（SHA-256 0586f9a77e3a328bd9d866221212b912b2640df84e7c23bbf4de4ee3f0fdc371）的 message_handler.rs、sim_api.rs 和 tests/message_dispatch_smoke.rs。运行 `python3 -m unittest -v test_allocate_batch`，分别启动录制与回放进程，检查 2×2、3×3 两条输入同属一次调用，再检查第二次单条调用与末尾两字节。接收方为测试回调。下一项是从目标构建确认该消息编号、步长及实际调用序列，再接原版回放。

### M2：在 EndSave 前保存快照字节

`save_snapshot.hpp` 的 `write_save_snapshot(output, begin, end, origin_x, origin_y)` 可接入已初始化的参考后端。调用方在整个操作中独占后端，传入二进制输出流。入口向 SIM_BeginSave 原样传入两个原点参数，在 SIM_EndSave 前写出返回长度指定的字节。取到非空缓冲区后，即使长度无效或输出失败也调用一次 EndSave。空指针表示没有取得缓冲区。写入出错时应丢弃部分输出。

接口依据上一节 Rust 参考包的 sim_api.rs 和 save_load.rs。CTest 的 save-snapshot 使用合成回调，在 EndSave 时覆写源缓冲区，检查捕获字节、负原点、错误路径与释放次数。该测试未加载 Rust 或 Klei 库。取得目标构建后，先核对导出签名和缓冲区释放约定，再比较同一单房间边界上录制与自回放的两份 SIMSAVE。

### M2：比较同一发布边界的完整裸快照

`oni-save snapshot-diff recorded.simsave replayed.simsave` 接受两份独立校验过的 v15 裸块，覆盖头部、原点、保存选项和九个格子字段。退出码 0 表示逐字节相同，1 输出首个不同字节的偏移与双方值，2 表示输入无效。格子区的差异还给出带边框坐标和字段名。此命令与整份存档的 diff 共用首差定位逻辑；需要按字段计数时可继续运行 grid-diff。

合成验收覆盖仅原点或保存选项变化、最后一格墙体温度的符号位变化、合法尺寸变化和截断。实际发布序号和步号需由录制侧对齐。下一项是在同一条多次发布的轨迹上自动定位首个有差异的快照。

### M2：按发布序号和步号对齐裸快照序列

运行 `python3 oni_lab.py diff-snapshots record/index.json replay/index.json --save-tool ./oni-save`。两份索引均为 JSON 数组，每项例如 `{"publication":1,"step":0,"snapshot":"001.simsave"}`。路径相对于各自索引，发布从 1 连续编号，非负步号可重复或跳步。先校验两侧索引，再逐次比较，遇到首个步号、快照或数量差异即停止。后续裸块不会被读取。退出码 0 表示所有列出的发布相同，1 表示分歧，2 表示索引无效或被比较的裸块无法读取或解析。两侧均为空不构成有效验收。

合成验收在步号 0、1、1、3 发布四次，第二次位于步号 1 的发布发生墙体温度位差时，报告 publication=3、step=1。该入口只对比发布边界与 SIMSAVE；事件沿用原有有序事件对比。下一项是让采集端在快照写入成功后生成相应索引。

### M2：从采集端生成快照序列索引

C++23 采集端在独占的新目录构造 `oni::reference::SnapshotRecorder recorder(directory)`。每次发布调用 `recorder.publish(step, begin, end, origin_x, origin_y)`。快照成功关闭并改名后才向索引登记。步号可重复，可跳步，不能回退。快照采集失败可重试同一发布序号。完成至少一次发布后调用 `finish()`，将临时索引改名为 diff-snapshots 接受的 index.json。中断会保留工作文件，完整索引仅在 finish 成功后可见；新会话使用新目录。

合成原生回调按步号 0、1、1 录制，在首次尝试第 2 次发布时返回空缓冲区，再成功重试。两次独立录制产生的三份快照逐次相同，修改末次发布的温度位可定位到 publication=3、step=1。下一项是在同一参考后端会话中把初始化输入重放与快照采集相连。

### M2：同一会话内从初始化批次回放到首次快照

Linux 下构建 `oni-reference-init`，运行 `oni-reference-init /path/to/reference.so batch.onimsg new-output`。输入恰为一个已录制的 AllocateCells 批次。程序按上述 Rust 参考接口初始化后端，同步提交整批输入，随后以原点 (0,0) 在第 0 步采集一次 SIMSAVE，输出 diff-snapshots 可读的索引并关闭会话。此处的发布边界由驱动选择。库路径须指向已确认匹配此 ABI 的后端。

合成共享库以两次分配的有序面积计算首格标识。不同进程回放相同批次，首次发布的 3×2 裸块与独立构造的预期逐字节一致。只改变第一条分配，末条分配仍产生相同尺寸，比较器在第 1 次发布定位到 element_hash。Rust 参考库和 Klei 构建均待实测。下一项是在可用的 Rust 参考共享库上检查真实分配后的带边框尺寸与初态。

### M2：从起始模拟块回放到第 0 步快照

`oni-reference-init LIBRARY BATCH NEW_DIRECTORY --load INITIAL.simsave` 在同一会话中先提交 AllocateCells 批次，再以参考消息号 3622429126 调用 SIM_HandleMessage(Load)。输入为 oni-save extract-sim 可输出的完整 v15 裸块，驱动与 oni-save 共用格式和长度校验。第 0 步快照沿用裸块的两个有符号原点参数。旧的仅分配模式继续可用。

合成原生库验收 3×2、原点 (-7,12) 的初态，头部选项及九个字段的 216 字节格子数据逐字节往返一致。截断、尾随字节或后端拒绝均无完成索引。此处尚未执行 Start 或模拟步。取得 Rust 参考共享库后，对同一输入实测分配边框、加载映射与首次快照；Klei 构建另行验收。

### M2：固定 4×4 分配的参考库验收入口

`python3 reference_smoke.py /path/to/reference.so new-output --driver ./build/oni-reference-init --save-tool ./build/oni-save` 使用随项目保存的单条 4×4 AllocateCells 合成输入。预期来自 Rust 源码包 tests/save_load_smoke.rs：6×6 个带边框格子、29 字节头、每格 36 字节，共 1325 字节。这里按参考驱动的批量接口提交单条消息。

工具先检查第 0 步的发布数量和 v15 尺寸，再用独立进程重复回放并逐字节对比。输出包含输入和共享库的 SHA-256，两次采集保存在新目录。退出码 0 表示通过，1 表示尺寸或快照差异，2 表示执行或格式错误。当前测试仅加载合成库，带边框版本通过，未加边框的 4×4、605 字节版本触发尺寸差异。下一项是用真实编译的 Rust 参考共享库运行同一命令并保存结果；Klei 原版单房间仍需单独录制。

### M2：加载后的 Start 与 Shutdown

在已有 `oni-reference-init LIBRARY BATCH NEW_DIRECTORY --load INITIAL.simsave` 后追加 `--start`，驱动先采集并释放第 0 步快照，再按 Rust 源码包 tests/sim_thread_smoke.rs 的样例提交 Start（编号 3363520610，四字节全零）。收到非空返回后由 SIM_Shutdown 结束会话，关闭完成后才发布 index.json。Start 的返回值只检查是否为空。唯一快照取自启动之前，步进和启动后的发布仍待适配。

合成共享库在确认 Load 和 EndSave 已执行后启动一个 C++ 线程，并在 Shutdown 中 join；集成测试检查生命周期顺序和初态字节。第二个合成库拒绝 Start 时驱动退出 2，目录中没有完成索引。Rust 参考共享库和 Klei 游戏库均待本机实测。

### M2：观察 Start 后的两次 PrepareGameData 返回值

在 `--load INITIAL.simsave --start` 后加 `--probe-frame`。按参考源码 tests/sim_thread_smoke.rs 的次序提交一条 28 字节 NewGameFrame（elapsed=0.2，其余字段为零），随后两次用空载荷调用 PrepareGameData。game_data_update.rs 将 num_frames_processed 放在返回结构的偏移 0；驱动在每次返回时立即复制这个有符号 32 位值。成功关闭后在输出目录保存 frame-probe.json。空返回或负计数使本次探测失败。零计数作为观测值原样记录。

合成后端检查消息参数、复用同一个返回地址，两次报告 0 和 1。探测不会向快照索引追加未经同步验证的第 1 步。下一项是在 Rust 参考库上实测计数序列，确认快照读取与工作线程之间的同步边界；Klei 原版仍需独立验收。

### M2：回放已录制的 NewGameFrame 区域

`oni-reference-init LIBRARY BATCH NEW_DIRECTORY --load INITIAL.simsave --start --probe-frame FRAME.onimsg` 从一个 ONIMSG01 帧重放 NewGameFrame。在参考源码 sim_frame_manager.rs 中，一条消息包含一个或多个 28 字节的区域记录，首条记录的 elapsedSeconds 决定帧时间。驱动校验 CRC、消息类型、无引用段、非空整记录及文件结束后，将原始字节作为一次调用传入。省略 FRAME.onimsg 仍运行原有的 0.2 秒单区域样例。

合成共享库实收两个区域共 56 字节，坐标、顺序、负零与 NaN 载荷逐位核对。两次 PrepareGameData 均执行。测试还覆盖空消息、非整记录、错误类型、尾随数据与截断。此次验收范围是帧输入传递；第 1 步的快照读取时点仍须在参考库上核实。

### M2：同一输入的两次帧计数对照

固定 4×4 分配的 reference_smoke.py 新增 `--probe INITIAL.simsave FRAME.onimsg`。它将两个输入复制到新实验目录，在两次独立进程中执行 Load、Start、NewGameFrame 和两次 PrepareGameData。先比较第 0 步快照，再逐次比较两份 frame-probe.json；计数不同时报告首次不同的取数序号（从 1 开始）、预期值和实际值。JSON 输出包含库、分配批次、初态和帧的 SHA-256，后端标准输出保存在各次运行的日志中。

合成库验收使用两个活动区域，两次回放均观测到 [0,1]。将第二份计数报告改为 [0,0] 可定位第 2 次取数；布尔值等非法计数触发格式错误。相同计数只说明两次观察一致，第 1 步格子及事件仍需在实际后端的发布边界比较。

### M2：逐次复制发布的 SolidInfo 事件

在 x86_64 参考 ABI 下，用 `--probe-solid-events [FRAME.onimsg]` 替代 `--probe-frame`。驱动按参考源码 game_data_update.rs 的 Pack=4 布局读取偏移 100 的计数、104 的指针，每条 SolidInfo 包含 cell_idx 和 solid 两个 i32。在下一次 PrepareGameData 之前复制本次记录，关闭后将两次取数的有序数组写入 solid-events.json。计数负值、超过已有载荷上限或正计数对应空指针均使采集失败。普通帧探测继续只读取帧计数。

合成共享库两次复用同一描述符和事件数组。第一次同一格先报告 0 后报告 1，第二次改写为另一格；输出保留两批各自的顺序和内容。此布局来自 Rust 参考源码，未在 Klei 构建上核验。下一项是在自回放比较中定位首次事件分歧。

### M2：定位两次回放的首次 SolidInfo 事件分歧

`reference_smoke.py LIBRARY NEW_DIRECTORY --probe INITIAL FRAME --solid-events` 在两次独立回放中采集同一帧的两批 SolidInfo。初态快照相同时，报告同时包含帧计数和事件对照。事件保留重复记录和批次边界，首次分歧报告 fetch、position（均从 1 开始）、expected 和 actual；某一侧缺少记录时对应值为 null。输入报告必须含两批，每条事件的两个字段均为有符号 32 位整数。退出码沿用 0 相同、1 有差异、2 执行或格式错误。

合成验收两批事件数为 [2,1]。另行交换同格两条记录、删除第二批唯一记录、在第一批追加重复记录，分别定位到 (1,1)、(2,1)、(1,3)。下一项是在具备 Rust 参考库或完成 ABI 核对的原版环境中，用实际发布的 SolidInfo 验证同一输入的一致性。

### M2：用调用方提供的分配批次验收非方形房间

`reference_smoke.py LIBRARY NEW_DIRECTORY --allocation BATCH.onimsg WIDTH HEIGHT` 使用调用方提供的完整 AllocateCells 批次，WIDTH 和 HEIGHT 是独立给定的最终房间内宽和内高。驱动继续校验并回放整个批次。两次进程读取实验目录中的同一份 allocation.onimsg，报告记录其 SHA-256。该选项可与已有 --probe 和 --solid-events 配合；省略时仍使用 4×4 样例。

合成后端依次接收 2×2、3×2 两条分配。预期内尺寸 3×2 时，两次快照均为 5×4、749 字节并逐字节一致。将预期内尺寸对调为 2×3 后，字节数仍为 749，验收识别出 4×5 与 5×4 的方向差异并退出 1。下一项是从目标单房间的录制取得实际批次和独立尺寸，在对应构建重复同一验收。

### M2：用录制端第 0 步快照验收回放

`reference_smoke.py LIBRARY NEW_DIRECTORY --recorded-index RECORDED/index.json` 接受含单次第 0 步发布的采集索引，也可配合 --allocation 和 --probe。实验目录保存录制快照副本，报告给出其 SHA-256。尺寸验收通过后，comparison 报告两次回放的一致性，recorded_vs_first 则按录制端为预期值与首次回放逐字节核对。任一差异使结果退出 1，无法解析的输入退出 2。

合成测试独立构造 5×4 初态作为预期。只改变录制端首格温度的最低位，两次回放仍相同，与录制端比较则准确定位 publication=1、step=0、temperature。该验收只覆盖启动前的首次快照；下一项是在目标构建用同一批输入、同一边界的实录快照验证。

### M2：用录制端的取数记录验收首次回放

在现有 `--probe INITIAL FRAME` 后加 `--recorded-probe DIRECTORY`，以该目录的 frame-probe.json 为预期；同时启用 --solid-events 时，也对照其中的 solid-events.json。可与 --recorded-index 一起使用。实验目录保存本次使用的记录副本及其哈希（哈希在报告中）。报告 recorded_probe_vs_first 给出首次回放与录制端的取数计数和所选事件差异，保留两次回放之间的原有对照。

合成集成测试中两次回放彼此相同，同时改变录制端第 2 次计数、对调第 1 批两条事件，验收同时报告计数差异与首条事件差异并退出 1。缺失所选事件文件退出 2。下一项是在目标构建的同一单房间会话中取得初态、帧输入和这两份取数记录并验证。

### M2：从调用方原始区域字节生成帧录制

在 NewGameFrame 调用点可将本次完整区域缓冲区传给 C++23 的 `oni::reference::record_game_frame(stream, regions)`；调用结束后可复用源内存。已有单次调用的原始载荷可用 `oni-trace record-game-frame regions.bin > frame.onimsg` 封装，再作为 --probe-frame 的输入。录制与回放共用消息编号和 28 字节区域长度校验。这里要求输入已采用参考 ABI 的小端布局。

合成验收逐字节对照独立计算的 56 字节双区域载荷、帧头和 CRC，覆盖负坐标、负零及 NaN 载荷；零长度、55 字节碎片、超过 64 MiB 的输入均返回 2 且无输出。下一项是在实际调用点取得同一单房间的帧载荷与取数记录。

### M2：按实录条数封装原始分配批次

`oni-trace record-allocate-batch COUNT PAYLOAD.bin > allocation.onimsg` 接受一次 AllocateCells 批调用的原始小端字节。COUNT 取自调用参数；复用 C++23 录制接口检查条数与实际字节数是否相符，每条 10 字节。这样，即使只丢掉一条完整记录，也能在输出前检出。生成的单帧可直接传给 reference_smoke.py 的 --allocation。

合成验收用两条不同尺寸和标志的记录核对完整帧及 CRC；少报、多报、计数格式错误和尾部截断均被拒绝。下一步是用相同入口封装本机单房间的真实批调用，并与同一次录制的初态和发布事件对照。

### M2：回放前核对录制时使用的模拟库

从录制机的 preflight.json 中取出实际加载的 SimDLL 对应的 simulation_libraries 条目的 sha256，传给 reference_smoke.py 的可选参数 `--recorded-library-sha256 HASH`。驱动接收经过哈希检查的绝对路径。指纹不符时输出 expected 和 actual，返回 1，不创建实验目录；格式错误返回 2。匹配时继续逐次回放，在报告中保留双方指纹。合成测试使用两个独立编译的库验证匹配和错配；真实验收仍需在录制机确认库来源，并取得同一会话的输入与观测。

### M2：回放前检查单房间会话的七项指纹

在录制结束、文件停止写入时生成清单，随本次录制单独保存。以下变量依次指向录制时加载的库、分配消息、初态、帧消息、第 0 步索引指向的裸快照、frame-probe.json 和 solid-events.json。

```python
from pathlib import Path
from reference_smoke import dump, session_manifest

record = session_manifest(library, batch, initial, frame, snapshot, counts, events)
with Path("session.json").open("x", encoding="utf-8") as stream:
    print(dump(record), file=stream)
```

回放时在已有 --allocation、--probe、--recorded-index、--recorded-probe、--solid-events 参数上追加 `--recorded-session session.json`。运行前检查库与六份实验副本的 SHA-256。首个不符返回 1 并给出 check、expected、actual，不启动驱动。已复制的输入会留在输出目录。参数不全或清单无效返回 2。通过后报告包含 verified_session，仍须检查逐次对照结果。

该检查能发现生成清单后混入的文件，包括只变更空白的 JSON。它无法证明录制时的来源或时序，也不防止同时替换清单和数据。勿从待验证的回放输入重新生成预期清单。

### M2：在取数调用点保存单帧的两批观测

`frame_probe.hpp` 提供与参考回放驱动共用的 C++23 录制器。在一次 NewGameFrame 后，为两次 PrepareGameData 返回值使用同一对象。

```cpp
oni::reference::FrameProbeRecorder probe(true);
// 每次返回后立即调用一次，须在后端复用内存前完成
probe.record(processed1, count1, records1);
probe.record(processed2, count2, records2);
probe.write(directory);
```

每批 records 必须指向 count 对连续的原生 int32 字段（cell_idx、solid），由调用方保证缓冲区可读且足够长。空批可传 0 和 nullptr。只录计数时构造参数用 false，每次仅传 processed。录制器不解析游戏对象，具体构建的布局仍须确认。

写入已创建的本次实验目录，拒绝覆盖同名文件。写入异常可能留下不完整文件，须丢弃本次输出。仅在成功后用 frame-probe.json 和 solid-events.json 生成七项清单。合成测试覆盖源缓冲区复用、空批、缺失和多余取数、非法计数及重复写入。

### M2：单房间串行采集与两次独立回放

`room_recorder.hpp` 的 `oni::reference::RoomRecorder` 每次使用新目录。调用方负责初始化后端，在同一会话按下列顺序保存参数和结果。

1. 用 allocation(stride, count, bytes) 保存一批 AllocateCells，用 load(bytes) 保存完整 v15 初态。输入均在后端可能修改前保存。
2. Load 成功后调用 snapshot(begin, end)。此方法以初态原点自行调用 BeginSave 和 EndSave，采集启动前的第 0 步，不可嵌套在已有保存调用内。
3. 用 start(payload) 核对四字节全零的 Start，用 frame(regions) 保存一次 NewGameFrame。每次 PrepareGameData 返回后立即调用 fetch(processed, count, records)，共两次。
4. 后端成功关闭后调用 finish()。仅在全部成功后发布 index.json。发生异常或后端调用失败时放弃该目录，另起会话。用上述 session_manifest 为同一库及该目录的六份数据生成清单。

合成示例见 tests/room_capture.cpp 和 test_reference_init.py 的 test_room_capture_and_replay。独立调用方与两次回放加载同一合成动态库，核对带非零原点的 3×2 房间、首份快照、取数计数与有序事件。测试未接入游戏，也未采集 Start 之后的格子快照。

### M2：可选的第二次取数后快照（合成后端）

仅当后端能保证此时可同步保存时使用。第二次 fetch 完成后、Shutdown 前调用一次 `room.post_fetch_snapshot(SIM_BeginSave, SIM_EndSave)`，关闭后照常 finish。索引中第 1 次发布为启动前快照，第 2 次发布为取数后快照。step=1 表示已提交一帧，不代表模拟线程已完成一个 tick。尚未确认原版在此处可安全保存。

录制端调用 `session_manifest(library, batch, initial, frame, snapshot, counts, events, post_fetch=directory / "2.simsave")`，得到含第八项指纹的 oni-room-v2。原有完整回放命令另加 `--post-fetch-snapshot`。默认仍用 v1，不会自动增加保存调用。新模式在驱动启动前核对两次发布的顺序和指纹，再分别比较录制与第一次回放、两次独立回放。合成夹具只在第二次取数后改变格子数据，用于验证差异定位。

### M2：首个分歧发布的格子统计

`oni-save snapshot-diff` 在裸快照不同时保留首个差异字节，并在同一份结果中增加 grid。通过 reference_smoke.py 查看 recorded_vs_first.snapshot.grid（录制与首次回放）或 comparison.snapshot.grid（两次回放）。仅统计各自首个不同的发布，不跨发布累加。

尺寸及原点一致时，按位比较九个字段。affected_cells 对格子去重，changed_by_field 逐字段计数。padded_bounds 给出包含所有变化格子的最小矩形，坐标从含边框网格的 (0,0) 开始，最大值也在范围内。仅头部标志变化时，整块仍判为不同，但格子变化为零，矩形为 null。尺寸或原点不同则 grid.status 为 unaligned，不给出格子统计。

合成验收在第二次发布改动两个格子的三个字段，检查首个温度差异、去重计数和范围。尚无原版观测。

### M2：不加载模拟库的录制检查

在完整的单房间命令中加 `--verify-only`。例如在实验目录的上一级检查内宽 3、内高 2 的 v1 录制：

```sh
python3 reference_smoke.py "$LIBRARY" new-check \
  --allocation capture/allocation.onimsg 3 2 \
  --probe capture/initial.simsave capture/frame.onimsg --solid-events \
  --recorded-index capture/index.json --recorded-probe capture \
  --recorded-session capture/session.json --verify-only
```

双快照 v2 仍须加 `--post-fetch-snapshot`。检查会把输入副本写入新目录，仅读取库文件计算指纹，不启动驱动或 oni-save。请将副本与报告留在本机。成功返回 0 和 `status=verified, replayed=false`，指纹不符返回 1，格式错误返回 2。

使用会话清单的正常回放也会先检查分配和帧消息的编号、引用数、记录长度、CRC 和文件结尾，核对初态与各次快照的 v15 格式、带边框尺寸、长度及原点，并解析两次取数和事件。多条分配的最终尺寸仍由调用方提供。检查不证明游戏来源、ABI 或运行时同步安全，也未验证原版回放一致性。

### M2：录制结束后一次生成 session.json

RoomRecorder 成功 finish、后端已关闭且目录停止写入后，在录制端执行下列命令。示例房间内宽 3、内高 2，LIBRARY 指向本次实际使用的库。录制、清单和检查副本均留在本机。

```sh
python3 seal_room.py "$LIBRARY" recordings/room 3 2
```

命令只读取库文件计算指纹。它从 index.json 识别单快照 v1 或双快照 v2，要求标准文件名和完整的快照集合，按上节的规则检查消息、格子与两次观测。成功输出 sealed 和汇总计数。通过同目录临时文件与硬链接发布 session.json，文件系统需支持硬链接。校验失败或已有清单时返回 2，不覆盖原文件。

清单只记录生成时的文件指纹。请在录制端生成一次，后续用原清单执行 `--verify-only` 或回放。不要在待检查的副本上重新生成清单。真实库来源、调用时序及 ABI 仍需独立确认。

### M2：分别检查录制与两次回放

两次回放的输出格式和尺寸检查通过后，reference_smoke.py 分别比较三对结果。原有 comparison、frame_probe 和 solid_events 比较首次与重复回放。提供录制基准时，recorded_vs_first 和 recorded_vs_repeat 分别给出两次回放相对录制快照的结果，recorded_probe_vs_first 和 recorded_probe_vs_repeat 对照取数计数及所选事件。

快照不同也会继续核对取数及事件。每项独立报告首个差异，任一项不同则整体为 different，退出码为 1。使用双快照时，合成测试分别让首次或重复回放在第 2 次发布偏离，同时改变第 2 次取数的计数和第 1 批事件。另测仅格子不同的情形，验证计数与事件一致时仍保留格子分歧。

### M2：核对分配批次末条记录与房间内尺寸

在当前参考布局下，seal_room.py 和 reference_smoke.py 的 --recorded-session（含 --verify-only）会从通过 CRC 校验的 AllocateCells 批次末条记录读取两个小端 i32，逐轴核对内宽和内高。前面的分配允许使用不同尺寸。末条尺寸不符时返回 2，封存时不生成清单，回放时不启动驱动。合成测试覆盖宽高互换、宽度高字节变化及末条记录跨读取边界的情况。原版布局仍需实测。

### M2：从一个封存目录核验和回放

录制结束并用 seal_room.py 封存后，保持目录内容不变。以下示例的房间内尺寸为 3×2，两个输出目录都应为新目录。先核验文件和库指纹，无需加载后端或运行原生工具。

```sh
python3 reference_smoke.py "$library" audit --room "$capture" 3 2 --verify-only
```

核验支持单快照 v1 和双快照 v2。确认后端符合参考 ABI 后，单快照回放可用以下命令。

```sh
python3 reference_smoke.py "$library" replay --room "$capture" 3 2 \
  --driver ./build/oni-reference-init --save-tool ./build/oni-save
```

双快照回放须在确认第二次取数后能安全读取快照时显式追加 `--post-fetch-snapshot`。目录入口始终核对计数及两批 SolidInfo，拒绝与单独的录制路径混用。它与封存共用文件名、普通文件及发布序列检查，另要求 session.json 是普通文件且非符号链接。仍可传入 `--recorded-library-sha256` 额外核对库指纹。退出码 0 表示所选操作通过，1 表示指纹或回放结果不同，2 表示参数、格式或执行错误。

### M2：录制与回放共用 PrepareGameData 读取逻辑

在已核对的 x86_64 参考布局下，可在每次 PrepareGameData 返回后立即调用 `room.fetch_update(update, readable)`。readable 是调用方保证可读的字节数。录制与回放共用 FrameProbeRecorder::record_update，按 Pack=4 从偏移 0、100、104 读取帧计数、事件数和指针，在返回前复制事件。仅计数模式只读取前 4 字节。原有传入已拆分字段的 fetch 仍可用。

合成测试覆盖非对齐描述符、两次取数复用缓冲区、空返回、缺失事件数组及不足 112 字节的事件描述符。原生接口未返回长度，回放驱动使用参考布局假定的最小长度。长度检查无法确认任意地址可读，实际调用前仍需核实目标 ABI 和事件数组的生命周期。

### M2：在同一个调用点录制并提交消息

`room_calls.hpp` 提供同步的 `oni::reference::RoomCalls`。在独占参考后端的调用方中传入新目录、SIM_HandleMessages 和 SIM_HandleMessage 两个函数指针。用 `messages(id, stride, count, bytes)` 提交分配批次，用 `message(id, bytes)` 提交 Load、Start、NewGameFrame 和两次空载荷 PrepareGameData。每次调用已包含后端提交，不要重复发送。输入在提交前录制，取数结果在返回给调用方之前复制。示例见 tests/room_capture.cpp。

调用方负责初始化、Load 后的 snapshot、可选的安全取数后快照、关闭后端和最后的 finish。仅支持该单帧参考序列。未知消息、顺序错误或后端拒绝分配、Load、Start 或取数会使本次录制失效，不能继续封存。NewGameFrame 允许空返回。取数默认假定描述符至少有 112 个可读字节，需提前确认 ABI 及指针寿命。合成用例覆盖后端在返回前覆写输入、提前取数和忽略调用异常。此接口由调用方主动接入，未挂接游戏进程。

### M2：从三份输入生成可封存的参考会话

在已确认兼容参考 ABI 的独立后端上，可将一次分配批次、v15 初态和一帧区域消息交给驱动。下面以内部尺寸 3×2 为例。录制目录与回放目录均须为新目录，实验文件保留在本机。整个过程中保持共享库不变。

```sh
./build/oni-reference-init "$library" allocation.onimsg capture \
  --load initial.simsave --start --capture-room frame.onimsg &&
python3 seal_room.py "$library" capture 3 2 &&
python3 reference_smoke.py "$library" replay --room capture 3 2 \
  --driver ./build/oni-reference-init --save-tool ./build/oni-save
```

录制模式在初始化前检查最后一条分配的内尺寸与初态边框。RoomCalls 保存提交的输入、启动前快照、两次取数的帧计数和有序 SolidInfo。关闭后端后才写出完成索引。若已确认取数后的快照读取安全，可在录制和回放两条命令末尾分别追加 `--post-fetch-snapshot`，封存命令保持不变。

本实验由驱动提交给定输入，Start 载荷固定为四个零字节，发布时间由驱动选择。它不采集运行中游戏的调用顺序。合成测试用独立调用方逐文件对照，再分别封存单、双快照并各自执行两次回放。实际游戏的调用点、ABI 和线程同步仍需单独验证。

### M2：在启动录制前固定库和输入指纹

对于已核对 ABI 的独立参考后端，可以用一条命令完成上一节的录制和封存。下面仍以 3×2 内尺寸为例，capture 必须是新目录。

```sh
python3 seal_room.py "$library" capture 3 2 \
  --capture allocation.onimsg initial.simsave frame.onimsg \
  --driver ./build/oni-reference-init
```

启动前解析共享库的绝对路径，计算库、分配批次、初态和帧的 SHA-256。驱动正常退出后，用同一路径的库和实际录制的三份输入重新计算指纹，并核对快照版本。默认要求单快照，确认取数后能安全保存时可追加 `--post-fetch-snapshot` 要求双快照。失败返回 2，保留工作文件供本机排查，不发布本次 session.json。请用新目录重新录制，避免对失败目录手动补封。

本检查可检出录制后仍存在的库替换及录制输入差异。它不能证明进程内实际映射的库字节，也无法发现两次检查之间被替换又还原的文件。实验期间保持输入与库不变。已有独立录制仍可省略 --capture 执行原来的封存操作。

### M2：两次回放各自核对输入指纹

reference_smoke.py 在首次和重复回放的驱动启动前、正常退出后，分别重新读取模拟库及实验目录中的分配批次。带帧探测时也读取初态和帧消息。每次都与实验开始时固定的 SHA-256 比较。发现差异立即返回 1，报告 run（first 或 repeat）、boundary（before 或 after）、check、expected 和 actual。首次回放出现输入差异时不再启动第二次。文件无法读取仍返回 2。

检查会增加文件读取量，适用于一致性验收。它只观测检查时的文件内容，不能检出两次检查之间被改动又还原的字节，也不能确认进程实际映射的库。合成测试在输出保持相同的情况下分别改写两次回放的四项输入，并在首次启动前替换库。

### M2：核对驱动调用的模拟入口归属

动态加载器查找符号时也会搜索依赖库。oni-reference-init 在初始化前逐一检查本次录制或回放所需的 SIM_* 函数地址。glibc 下使用 dlinfo 和 dladdr1 比较已加载对象的 link_map。其他支持 dlinfo 的 Linux 环境通过 dladdr 和文件等价性检查。入口来自其他库或无法确认归属时退出 2，报告入口名，不创建本次原生输出目录。

合成测试允许通过符号链接选择同一库，拒绝只提供 SIM_Shutdown、其余入口由依赖库提供的包装库。本参考流程只接受直接提供所需入口的后端。检查不覆盖库内部转发、依赖版本、已映射字节内容或函数签名，动态加载时的构造函数也可能已运行。仍需使用可信且已核对 ABI 的库。

### M2：比较前复核录制基准和首次回放输出

reference_smoke.py 在暂存录制基准和首次回放完成时分别保留文件的 SHA-256。第二次回放结束、三方比较开始前，复核两组文件中的发布索引、各次快照及所选的取数计数和事件。即使最后三份快照相同，只要先前保存的文件指纹发生变化，也会返回 1。报告的 check 为 observation_sha256，source 标明 recorded 或 first，file 给出文件名，expected 与 actual 为前后摘要。文件缺失或不可读仍返回 2。

合成测试分别改写两组文件的第二份快照、索引、帧计数和 SolidInfo。检查按字节进行，JSON 空白变化也会触发。额外读取文件会增加验收耗时。该检查不能发现两次取摘要之间改写又还原的内容。

### M2：区分计数相同和观察到正处理计数

在 reference_smoke.py 的 `--room` 或 `--probe` 回放命令中追加 `--require-processed`，要求各方两次 PrepareGameData 取数中至少一次 num_frames_processed 大于零。报告的 positive_frame_count 分别给出 first、repeat 以及提供录制基准时的 recorded 布尔值。该选项不可与 --verify-only 合用。

若所有比较均相同但处理计数均为 [0, 0]，严格模式报告 inconclusive 和 no_positive_frame_count，退出码 3。默认比较仍返回 equal 和 0。实际分歧优先返回 different 和 1，参数、格式或执行错误返回 2。合成测试覆盖事件非空但计数为零、[0, 1] 正常通过和录制与回放计数不一致。

该检查沿用两次取数，不追加轮询或模拟步。零计数只表示这两次没有观察到正值，正计数也不能单独证明本次提交帧已完成或快照读取时点安全。

### M2：查看一次运行中两次发布之间的格子变化

双快照回放完成后，reference_smoke.py 的 frame_grid_changes 分别列出 recorded、first、repeat 三次运行各自从 Start 前到第二次取数后发生的变化。沿用 oni-save grid-diff 逐位比较九个格子字段。affected_cells 统计至少一个字段改变的格子，changed_by_field 逐字段计数，padded_bounds 标出带边框坐标的最小包围矩形。没有格子变化时范围为 null。仅保存选项改变不计入格子变化，原点不同则标为 unaligned。

这里的 different 表示同一次运行内的格子发生变化。三次运行若在相应发布上完全一致，顶层仍可为 equal。统计不证明提交帧已处理，也不改变 --require-processed 的判定。单快照与 --verify-only 不执行这三次额外比较。合成测试中三方各改变一个格子，另在录制端加入三个字段的位差后，录制端累计三个格子变化，两次回放仍各为一个。

### M2：区分内部格子与最外一圈的变化

重新构建 oni-save 后，grid-diff 和 snapshot-diff 的可对齐格子统计分别给出 interior 与 perimeter 的 cells、affected_cells。双快照回放也会在 frame_grid_changes 中保留这些字段。interior.first_padded_cell 是按行优先顺序遇到的第一个变化内部格子，坐标从带边框网格的 (0,0) 开始。内部没有变化时为 null。

最外一圈按几何位置划分，角点只计一次，宽或高不超过 2 时全部归入外围。对参考布局的 5×4 网格，内部为 3×2，外围有 14 格。合成后端只改变 (0,0) 时内部变化数为零，额外改变 (3,1) 和 (1,2) 后内部变化数为二。外围仍参与全网格一致性判定。其他布局中的外围不一定是填充格，统计也无法判断实际房间墙体的位置。

### M2：要求双快照之间出现内部格子变化

在已确认取数后可安全读取快照且预期内部有变化的实验中，给 reference_smoke.py 的双快照回放命令追加 `--post-fetch-snapshot --require-processed --require-interior-change`。录制、首次回放和重复回放都需观察到正处理计数，且各自至少一个内部格子的字段位型发生变化。实际对照分歧仍优先返回 1。三方一致但仅外围变化或完全静止时，内部变化检查返回 3，报告 inconclusive 和 no_interior_change。若同时缺少正计数，优先报告 no_positive_frame_count。

内部变化检查可以独立使用，需要支持 interior 统计的 oni-save 和双快照回放，不能用于 --verify-only。默认不启用，静态场景可以继续只验收一致性。内部范围按最外一圈以内的网格定义。

合成后端对两份只改变首个帧时间的输入作固定响应。0.2 秒样例仅修改外围角点，0.25 秒样例另将带边框坐标 (1,1) 的温度写成 301.0。测试按独立构造的预期字节验证第二份快照，再核对两次回放。这些数值仅用于测试数据传递和判定逻辑，不能用于推断原版热传导或线程同步。

### M2：尺寸不符时保留计数与事件诊断

reference_smoke.py 遇到格式有效但尺寸与预期不同的回放快照时，继续收集两次回放结果。layout_mismatches 按运行和发布顺序列出 run、publication、step、expected 和 actual，顶层保留首项供已有工具读取。即使两次回放都产生相同的错误尺寸，整体仍为 different，退出码 1。无法对齐的帧内网格变化标为 unaligned，计数与有序事件仍独立比较。

合成测试让首次、重复或两次回放的第二次发布从 4×4 变为 5×4，同时改变第 2 次取数的处理计数及第 1 批事件。三种情况都能定位差异。尺寸为零、长度与声明尺寸不符或超出读取上限的回放快照按无效输入处理，退出码 2。

### M2：启动录制驱动前校验房间输入

seal_room.py 的 --capture 模式在启动驱动前核对分配批次和帧消息的类型、长度、引用段数与 CRC，检查末条分配的宽高是否符合指定内尺寸，并核对 v15 初态的带边框尺寸和文件长度。预检失败返回 2，不启动驱动，也不创建录制目录。录制后仍会复核实际写出的文件与指纹。直接运行原生驱动不经过这层 Python 预检。

合成测试覆盖内宽高互换、分配与帧的 CRC 分别损坏、初态截断和 CRC 正确但区域不足 28 字节。这里只检查参考格式和输入之间的一致性，不能确认目标库 ABI 或游戏来源。

### M2：限制单次录制与回放驱动的等待时间

给 seal_room.py 的 --capture 或 reference_smoke.py 的实际回放命令追加 `--driver-timeout 30`，可给每次驱动进程分别设置 30 秒的等待上限。允许正的有限小数秒。默认不限制。仅封存已有目录或 --verify-only 时不能使用。该上限不包含输入检查、计算指纹和 oni-save 比较，也不限制整项实验的总耗时。

超时后脚本终止并回收直接启动的驱动，返回 2。错误摘要标明 capture、first 或 repeat 和等待上限。录制超时不生成 session.json，首次回放超时不启动重复回放。保留已有工作文件供本机排查，重试使用新目录。强制终止不能保证执行 SIM_Shutdown，也不负责清理自定义驱动另行启动的子进程。

合成测试在三个阶段分别启动等待 30 秒的替代驱动并设置 1 秒上限，核对退出码和进程回收。正常路径使用合成共享库和 30 秒上限验证单、双快照录制及回放。

### M2：分离原生驱动日志和错误摘要

seal_room.py --capture 与 reference_smoke.py 启动的原生驱动若无法启动、非零退出、被信号终止或超时，脚本返回 2。标准错误上的 JSON 摘要包含阶段 capture、first 或 repeat 和对应的 errno、退出码、信号编号或超时上限。摘要不回显驱动命令及原始输出。

回放的 first.log 和 repeat.log 合并保存各自驱动的标准输出与标准错误。录制默认丢弃这两路输出，需要排查时追加 `--capture-log capture.log`，指定录制目录之外的新文件。日志按 0600 权限独占创建，已有文件不会被覆盖。日志仍可能包含路径和游戏数据，仅供本机使用。此处理仅针对驱动调用，文件读取和快照比较等其他错误仍可能包含本机路径。

合成测试让替代驱动输出带参数的诊断、返回 17、收到 SIGTERM 或超时，另测可执行文件缺失和已有日志的保护。

### M2：录制前核对预检选定的模拟库

在 `seal_room.py --capture` 命令中可追加 `--expected-library-sha256 HASH`，使用本机 preflight.json 中目标 simulation_libraries 条目的 sha256。接受大小写十六进制，格式错误返回 2，指纹不符返回 1 并输出 expected 和 actual。两种情况都不会启动驱动、创建录制目录或日志。此参数只用于新录制。

匹配时仍在封存前复查库和输入，v1、v2 清单格式不变。合成测试覆盖匹配、错配、非十六进制和长度错误。文件指纹不能证明 ABI 兼容，也无法排除检查与加载之间的文件替换。

### M2：防止自回放比较同一份输出

回放驱动在 first 和 repeat 各自的目录内按发布序号写入 1.simsave、2.simsave。索引、快照及启用的帧计数和事件文件必须是独立的普通文件。目录符号链接、文件符号链接、多重硬链接和偏离约定的快照名均按无效输出处理。第二次运行结束后也复查暂存基准和第一次输出，避免同内容的链接替换逃过摘要校验。

合成驱动覆盖八种复用或替换情形。独立文件可以含有完全相同的数据。文件检查无法证明驱动内部确实执行了模拟。

### M2：一次命令完成录制、封存和两次自回放

```sh
python3 seal_room.py LIB CAPTURE 3 2 --capture BATCH INITIAL FRAME --replay-output REPLAY --require-processed
```

CAPTURE 和 REPLAY 使用两个独立的新目录。录制成功封存后，从 CAPTURE 重新读取清单和输入，沿用同一个库、驱动及每次调用的超时。可用 --save-tool 指定 oni-save。仅在后端已确认可安全读取第二次快照时追加 --post-fetch-snapshot 和 --require-interior-change。

合并报告中 capture 记录封存结果，replay 保留三组比较。退出码 0 表示通过，1 表示差异，2 表示运行或输入错误，3 表示观测一致但未满足指定的活动条件。回放失败时保留已封存的录制，可用 reference_smoke.py 的 --room 单独重试。不传 --replay-output 时仍仅封存。合成后端覆盖单快照通过和双快照仅边界变化的情况。

### M2：检查加载初态到启动前的格子变化

如果实验预期加载不会改变格子，在 reference_smoke.py 的会话回放或 seal_room.py 的 --capture 配合 --replay-output 命令中追加 `--require-load-match`。此项与单快照、双快照均兼容，不能与 --verify-only 合用。默认仍允许后端在加载阶段调整初态。

load_grid_changes 分别比较输入初态与 recorded、first、repeat 的启动前快照，检查尺寸、原点和含边框的格子字段位型，忽略选项字节。即使三方完全一致，加载阶段出现格子差异也返回 1，优先于帧活动不足的判定。合成测试让三方在同一个内部格子上偏离初态一位，验证三组相互比较均一致时仍能检出该差异。

### M2：录制前核对同一候选库的接口

将本机 `python3 preflight.py --interfaces` 的标准输出保存在私有目录。无需存档，缺少存档时预检仍会生成报告。在 `seal_room.py --capture` 命令中追加 `--preflight FILE`，可与独立确认的 --expected-library-sha256 同用。若预检支持 --reference-callback，可在生成报告时一并开启。报告包含 reference_callback_return 时只接受 matches；缺少此字段时没有验证回调类型。

录制前按实际库的 SHA-256 唯一匹配候选 ELF，重新检查全部托管导入以及驱动使用的六个导出。未覆盖、未检查、歧义或报告损坏时返回 2，不启动驱动。不会按报告里的路径加载库，也不把预检内容写入会话。仅使用可信的本机报告和库。名称匹配不能验证 ABI、回调行为或同步安全。

单独重试时可运行 `python3 reference_smoke.py LIB NEW --room CAPTURE 3 2 --preflight FILE --verify-only`。此命令只核对接口元数据和已封存的会话，不加载模拟库。实际回放时去掉 --verify-only，双快照仍需显式开启 --post-fetch-snapshot。分开指定输入时须提供 --recorded-session。录制后直接回放也会在回放前重新核对指定的报告。

预检失败时不会创建回放目录。成功时回放报告的 preflight 仅包含托管导入行数、驱动所需导出数和回调返回类型检查状态。not_checked 表示没有该项证据，matches 仅表示报告记录的返回类型匹配。预检文件中的路径和符号表不会复制进该摘要。

### M2：识别过期的托管接口报告

使用 --preflight 时可追加 `--managed-assembly DLL`，明确指定当前安装的 Assembly-CSharp.dll。录制、单独回放、--verify-only 和录制后的回放会在各阶段创建输出前核对该文件的字节数与 SHA-256。即使模拟库未变，程序集缺失、元数据不完整或内容不符也会返回 2。只读取指定文件，不执行程序集，不使用报告里的路径。

核对通过时，回放摘要的 preflight.managed_assembly 为 matches。未指定时不输出此字段。此项只核对报告与当前文件的一致性，不验证报告来源、录制时的程序集版本或 ABI。

### M2：单独核对录制输入

封存、已校验的会话回放和 --verify-only 报告提供 input_sha256。计算时将 ASCII 串 oni-room-input-v1、一个零字节、分配批次、初态、帧三个完整文件的 SHA-256 原始摘要（各 32 字节）依次拼接，再计算 SHA-256。库、路径、观测和快照数量不参与。v1 和 v2 清单格式不变，自回放仍严格检查原库指纹。

录制或回放可追加 `--expected-input-sha256 HASH`。录制检查源文件，回放先核对清单，再按原流程逐项校验暂存文件。预期指纹与源输入或清单不符时返回 1，不创建本阶段目录。录制后直接回放自动沿用封存时的输入指纹。此标识只覆盖三份文件，不包括材料表、随机状态或实际子步数，不能单独证明跨后端物理条件一致。
