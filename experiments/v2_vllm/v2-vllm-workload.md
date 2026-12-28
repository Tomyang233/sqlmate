# v2.4.2 双端服务压测协议

## 冻结请求

请求与配置使用 [v2-vllm-dev-v1.json](v2-vllm-dev-v1.json)。SHA-256 为 `0cae4d58afa20d0396f6eb95e4350b1b8e0905caba6ef6605c2f26476c26c363`。源数据为 `data/eval/dev.json` 的 140 条 dev 样本，源 SHA-256 固化在快照里。仅选择明确标为 `scope=global` 的样本。

每种类别分别按问题字符数和 ID 排序，按秩位置四等分，使用 Python `random.Random(42)` 从每段抽一条，类别依次为 clear、ambiguous、edge。同一随机实例打乱抽出的 12 条正式请求。预热分别取剩余 clear、edge 中 ID 最小的一条，即 `clear_012` 和 `edge_011`。正式顺序以快照的 `measured` 数组为准。

请求消息固定为生成器的基础 system prompt，以及 `build_user_prompt("")` 生成的 schema 前缀拼接 dev 问题。快照保存实际发送的文本片段。每条是独立的 SQL 生成请求，未注入用户身份、澄清历史、知识或 few-shot。请求发出后只观测流式响应，无数据库执行与 EX 计分。

12 条正式请求的两条消息正文共 4,072–4,344 个 Unicode 字符，中位数 4,092，UTF-8 为 5,670–6,234 字节。快照记录全部 14 条的正文长度分布。本地 tokenizer 文件在准备环境里不可用，Qwen 的实际输入 token 分布由宿主机复验入口在正式发送前调用 vLLM 的 `/tokenize` 生成并落盘，包含模型 chat template。入口同时校验每条输入加 128 个输出 token 能放入 2,048 token 上下文。DeepSeek 的输入 token 数以其流式 usage 返回为准。两端各自记录实际输入与输出 token 长度分布和缺失数。
[vLLM OpenAI 兼容服务](https://docs.vllm.ai/en/v0.21.0/serving/openai_compatible_server/)

## 配置与负载

| 项目 | 本地 | 学校网关 |
| --- | --- | --- |
| 模型 | Qwen2.5-Coder-7B-Instruct-Q4_K_M-LOT | DeepSeek-V4-Flash-0731-W8A8 |
| 部署 | vLLM 0.21.0，RTX 2080 Ti GPU 1，TP=1，FP16，Triton attention | 网关后端和实际精度未知 |
| 网络路径 | 从同一台宿主机访问 `127.0.0.1:8014` | 从该宿主机访问 `http://aigw.dlut.edu.cn/v1`，网关内部路径未知 |
| 模板 | Qwen 自带 chat template | 按现有约定请求 `enable_thinking=false`，后台是否遵从未知 |
| 配额 | 采用相同的客户端分块规则 | 单用户 20 RPM，预热计入配额 |

统一请求参数为 seed 42、温度 0、`max_tokens=128`、流式响应及请求流式 usage。结束条件为服务端默认结束标记或达到输出上限。两端均省略自定义 stop、top-p、top-k 和惩罚项，服务端有效值未完全核实。SDK 每次网络操作超时 60 秒，零重试。正常流需产生非空生成分块并返回结束原因。模型、tokenizer、量化、模板、网络路径和网关配额均可能影响观测值，比较范围限定为这两套服务在该负载下的端到端表现。
[学校网关限额说明](https://its.dlut.edu.cn/info/2453/337368.htm) · [本地模型和部署配置](../../docs/history/v2_4.md#v241-本地部署与调用验证)

- 两端在同一宿主机先本地后网关，使用同一 `uv.lock` 和项目锁定的 Python 3.10。每端一个客户端进程，共用 SQLMate ChatOpenAI 实例，落盘客户端版本。运行期间网关账号仅用于这次压测，记录实际网络接入方式及是否经过代理。
- 某端每轮依次跑并发上限 **1、2、4**，共两轮。每个并发档是一个独立负载块，先按顺序串行完成 2 条预热，再按冻结顺序将 12 条正式请求切成大小为该档并发数的整批。每批按清单顺序提交，批内各请求可能以不同次序抵达服务。待整批结束后提交下一批，记录批号、清单序号和实际客户端派发、返回时间。
- 首个负载块前，以及上一个块结束后，静默 **61 秒**再发起下一块。每块最多 **14** 次 chat 请求，所以压测客户端在任意滚动 60 秒内最多提交 14 次。两端禁用 SQLMate 应用层的 D21 均匀限速，确保可形成同样的并发批。收到 429 时记录已开始的整批并停止该臂，保留不完整结果。无自动重试或补发。
- 每臂计划 **72 次正式请求、12 次预热**。每档每臂 24 次正式请求，横跨两轮。预热和 61 秒静默不进入正式测量窗口，成功 QPS 的时间分母使用该块的正式开始至结束，包含波次间等待。静默周期和 20 RPM 配额须随总体耗时解释，块内 QPS 不代表网关可持续吞吐。
- 单次正式请求保留 TTFT、结束信号、SDK 流消费完毕时间、HTTP 错误与 usage。正式调用从 `.stream()` 起算到第一个非空生成分块或结束原因。实际 token 计数只使用服务端返回，字段缺失记缺失。单臂整轮保留服务缓存自然状态，本地复验前新启动一次，把已验证配置和日志跟随本次记录保存。网关缓存状态未知。

## 复验命令

在宿主机仓库根目录，先在一个终端启动已验收的本地服务：

```bash
bash experiments/v2_vllm/serve_vllm_gguf.sh
```

另一个终端按顺序执行。网关沿用已授权令牌，缺少时通过隐藏输入注入当前 shell：

```bash
export SQLMATE_SKIP_DOTENV=1
uv run --locked python -m experiments.v2_vllm.run_vllm_workload check

mkdir -p artifacts/runs
run_dir="$(mktemp -d "artifacts/runs/v2-vllm-dev-v1-$(date -u +%Y%m%dT%H%M%S)-XXXXXX")"
uv run --locked python -m experiments.v2_vllm.run_vllm_workload local --output "$run_dir"

(
  set +x
  if [[ -z "${LLM_API_KEY:-}" ]]; then
    read -r -s -p '学校网关 API key：' LLM_API_KEY
    printf '\n'
  fi
  export LLM_API_KEY
  export LLM_BASE_URL=http://aigw.dlut.edu.cn/v1
  uv run --locked python -m experiments.v2_vllm.run_vllm_workload gateway --output "$run_dir"
)

printf '验收目录 %s\n' "$run_dir"
```

复核两个 `run.json` 的请求快照哈希、客户端版本及负载一致，核对 `events.jsonl` 各块的实际预热、正式请求数及派发跨度。各臂 `usage-summary.json` 给出按并发档的实际 token 分布。本地 `local-input-tokens.json` 保存正式发压前的 Qwen token 分布。[宿主机正式验收](../../docs/history/v2_4.md#v242-请求集与压测协议冻结)
