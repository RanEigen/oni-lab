# 缺氧 GPU 研究 · 离线工具

需要 Python 3.10 或更新版本，仅用标准库。解压后进入 oni-lab 目录执行。examples 已包含可重复生成的合成数据。NixOS 上已有 python3 即可运行。

```bash
python3 -m unittest -v
python3 oni_lab.py diff examples/reference.jsonl examples/equal.jsonl
python3 oni_lab.py diff examples/reference.jsonl examples/one-bit.jsonl
python3 oni_lab.py diff examples/reference.jsonl examples/event-order.jsonl
python3 oni_lab.py manifest --build fixture-v1 --backend synthetic --runtime python examples/input.json examples/reference.jsonl oni_lab.py > manifest.json
python3 oni_lab.py bench --runs 5 --warmup 1 -- python3 oni_lab.py diff examples/reference.jsonl examples/equal.jsonl
python3 oni_lab.py demo new-examples
```

## 输出与边界

diff 的退出码 0 表示所有记录步及声明字段相等，1 表示发现第一个不同步，2 表示输入无效、轨迹无法对齐或操作失败。出错写 stderr，正常结果写 stdout。步骤从 0 起，示例第 2 步即第三个快照。差分只报告该步首个发现项，扫描顺序是世界名、字段名、行优先格序、事件顺序。找到差异立即返回，其后的记录不再校验。

manifest 可把启动器、配置、录制输入、编译产物都列作位置参数，以字节哈希固定版本。build、runtime、backend 与线程数由调用者提供。bench 测量命令从启动到退出（含进程启动）的墙钟时间，输出每次样本与中位数；被测命令 stdout 丢弃，stderr 保留，子进程失败会中止测量。示例测的是离线比较器。游戏模拟步和 CUDA 内核计时需将来接入后端。

## 快照交换格式 oni-grid-v1

UTF-8 JSON Lines，每行一个对象。首行为头部，参见 examples/reference.jsonl。source 取 synthetic 或 game，backend 供标识实现。其余头部字段必须一致，包括输入 SHA-256、游戏 build 或合成版本、case、字段类型、世界尺寸及事件类型。input_sha256 是输入文件的哈希，由采集者按同一来源填写，可用 manifest 核对。格式允许扩展实际观测字段，但比较双方必须提供一致的覆盖范围。

后续每行一个完整模拟步，可从任意非负步号开始，随后逐步递增。worlds 中每个世界的每个字段用行优先平坦数组表示，索引等于 y × 宽度 + x。events 按产生顺序排列。浮点数保存为 IEEE 754 单精度的 8 位小写十六进制位型，例如 300.0 是 43960000。可区分正负零、NaN 载荷与一位舍入差异。其它支持的字段类型为 int、bool 和 text；事件载荷也按声明类型编码。这里的坐标就是采集者提供的网格坐标，适配游戏时需统一原点、方向和边界格处理。

首版使用固定世界布局，覆盖连续的已发布模拟步。世界集合改变可在边界切分轨迹并生成新头部。读写逐步进行，每步完整快照驻留内存。真实游戏采集器、DLL 回放和 .sav 解析尚待接入。合成例只验证工具行为。

## C++23 存档工具

构建依赖为支持 C++23 的编译器及 zlib 开发文件。解压后在 oni-lab 目录执行。

```sh
g++ -std=c++23 -O3 oni_save.cpp -lz -o oni-save
./oni-save inspect base_terra.sav
./oni-save diff before.sav after.sav
env ONI_SAVE="$PWD/oni-save" python3 -m unittest -v
```

也提供 CMakeLists.txt。inspect 跳过类型模板，根据标志解压正文，在 world 正文内寻找同时满足长度前缀与 KSAV 结束边界的唯一 SIMSAVE 块。它检查模拟块边界，不验证全部托管对象。diff 检查构建与布局相容后仅比较模拟块，按文件顺序报告首个不同字节，退出码为 0（相同）、1（不同）、2（错误或布局不兼容）。可比较不同时间的存档，时间与世界的配对由调用者确定。v15 标准长度成立时额外报告带边界坐标及字段；其他版本保留字节偏移。每份输入与解压正文分别限制为 512 MiB，比较时会把双方正文驻留内存。现有 Python diff 仍负责 JSONL 模拟轨迹。

公开测试存档来源 https://github.com/StefanOltmann/oni-save-parser/tree/cc992b6 ，v15 布局参考 https://github.com/Salacious-Oni-Dev/oni-sim-vanilla/blob/af528bf/docs/SAVE-FORMAT.md 。包中未附第三方存档。

## 按差值查找格子（C++23）

```sh
./oni-save query original.sav candidate.sav --field temperature --max 0.1
./oni-save query original.sav candidate.sav --field mass --min 0.01 --max 1 --limit 100
./oni-save query original.sav candidate.sav --field temperature --max 0.1 --include-equal --limit 0
```

以第二份数值减第一份得到 delta，再按 |delta| 筛选，min 和 max 两端均包含。默认排除零差值，min 默认 0，max 默认无限，limit 默认 20。--include-equal 将相等项也纳入区间。--limit 只限制行数，0 表示只返回统计。扫描包含边界的整个网格，明细用带边界坐标，按行输出。matched 为命中区间的数量，above_max 为超过上限的有限数值对数量，max_abs_all_finite 为筛选前所有有限数值对的最大绝对差。非有限数值对单列 nonfinite_pairs，不进入这三项。bit_changed 单独计入位型不同的值，包括正负零。查询成功返回 0，即使命中或超标；精确回归检查继续使用 diff。

v15 标准布局支持 temperature、mass、radiation、disease_count、wall_mass、wall_temperature。v14 的 build 587362、外层 7.33、总长 29+28WH 支持前三个物质字段；其余区段不作推断。温差用 K，质量差用 kg。查询只检查网格尺寸、布局、原点和版本等条件，使用者应选取同一场景同一进度的存档。

## 自动实验

[NixOS 安装与私有队列](automation/README.md) · [当前进度](STATUS.md) · [交接](HANDOFF.md)
