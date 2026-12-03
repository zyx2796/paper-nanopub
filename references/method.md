# 方法原理、创新能力与方案边界（`weekly-skill/nanopub 5.0.0`）

## 1. 解决科研 Nanopublication 构建的五大核心痛点

| 痛点 | 基础 Agent / 通用脚本常见失败 | 本 Skill 的确定性工程方案 |
|-|-|-|
| **拆得细** | 把整段 Results 或 Abstract 直接塞进一个 `assertion`，或把多指标/条件遗漏在父句 | `verify_nanopub.py` 强制执行原子粒度判据（拦截 `>480` 字或 `≥3` 句，含 `ILC3.` 标识符结尾句）；`SKILL.md` 明确多指标分拆与条件随子断言继承规则 |
| **对得上** | 仅给出笼统页码甚至改写引文、篡改数值、正反关系混淆 | `ingest_source.py` 预抽句级逐字候选 `candidates.md`（`CAND0001..`）；`verify_nanopub.py` 强制绑定 `[pN-bM]` 锚点 + 滑窗逐字匹配（`≥0.85`）+ 引文数字保真 |
| **不卡死且可追责** | 若对启发式语义全盘硬拦，易在跨学科隐藏论文上烧穿 64 次预算；若只告警不留痕，则自证表说谎 | 采用 **「两级核验 + `semantic_review[]` 裁定门」**：客观结构/逐字错误硬拦截，语义提醒（实体/主被动方向/从句极性/断言数字）进 `warnings[]`，经 `semantic_review.json` 逐条附实质依据（中文 ≥6 字 / 英文 ≥10 字）裁定后方收敛 `success` |
| **追得回** | 缺失 DOI/作者/年份、以文件名或 PDF 编译日期冒充发表年份，或无法复现 | 四级版面感知解析（`PyMuPDF → pypdf → pdftotext → zlib` + `.docx`/HTML/MD/JSON）自动抽取 `document_structure` 与真实 `provenance`；`source.json` 字节级可复现 |
| **读得懂** | 仅输出自由 Markdown 或遗漏/错配隐藏 `output_contract` 键类型 | `make_result.py` 运行时优先级语义映射 + `array/object/string` 类型强转（100% 零 `null`），归一化五元组自动去重归并（`dedup_log`），同步导出同构四图 JSON-LD / TriG / N-Quads 与 `nanopubs.md` |

## 2. 相对已有方案的边界与局限

- **对比通用摘要/信息抽取脚本**：通用脚本缺乏 `np:Head` / `np:Assertion` / `np:Provenance` / `np:PublicationInfo` 四图解耦、RO/SIO 受控谓词映射、跨同义词去重与 `semantic_review[]` 留痕审计门，极易把“未显著改变”误抽为正向因果或产生跨节重复条目。
- **已知适用边界**：
  1. 仅存在于纯图片/表格截图中的数值（无文字层且无 OCR 时），仅抽取正文有文字支撑的定性断言并写入 `uncertainty[]`；
  2. 导出的 JSON-LD / TriG / N-Quads 遵循 W3C Nanopublication 四图结构，属本地可机读草稿（未向外部 Nanopub 服务器签名或计算 trusty URI）。
