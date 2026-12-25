# LLM Prompt Studio

面向 Stable Diffusion Forge Neo 的提示词扩展。通过 LLM 生成、整理、转换和润色 Prompt，并将结果送入 Forge 生图。

## 功能

- **生成**：单条或批量创作，支持固定 Prompt、模板、LoRA、触发词和技术标记。
- **批量创作**：变化维度和可选静态词库配方。重复、冲突和合并由 LLM 按当前请求判断。
- **缓存**：按关键词、格式和模型筛选，编辑、批量替换、删除、撤销和导出。
- **处理结果库**：独立保存转换、润色和扩写结果，支持“转换后润色”或“转换后扩写”，可续跑未完成任务。
- **静态词库**：索引 TXT、CSV、JSON、YAML，按目录和文件分类，搜索并追加词条或用于批次抽样。
- **图片反推**：WD14 / CL Tagger 单图和文件夹批量识别，可编辑结果并送入缓存、Forge 或 LLM。
- **Forge 生图**：服务端生图队列，以及 txt2img 缓存注入。
- **插件导入**：支持 PNG Prompt Collector 和 Ranbooru Forge Neo。

## 界面预览

### 工作室生成页

![工作室生成页，包含创作要求、固定 Prompt、模型预设和批量生成选项](docs/images/studio-generation.png)

### 内置提示词编辑

![提示词页中的模型规则编辑器，支持保存和恢复默认](docs/images/studio-prompt-rules.png)

### txt2img 自动生成

![txt2img 面板中的 LLM 自动生成、快速模板和缓存注入设置](docs/images/txt2img-generation.png)

### txt2img 处理结果库注入

![txt2img 面板选择处理结果库，按读取位置注入缓存 Prompt](docs/images/txt2img-processed-cache.png)

## 安装

在 Forge「扩展 → 从网址安装」中填写：

```text
https://github.com/Rivulet138/sd-webui-llm-prompt-studio.git
```

或在 Forge Neo 根目录运行：

```powershell
git -C extensions clone https://github.com/Rivulet138/sd-webui-llm-prompt-studio.git
```

安装后重启 Forge 并刷新浏览器。

## 快速开始

1. 打开「设置」，选择服务商并填写地址、模型 ID 和 API Key，测试后点击「保存并应用」。首次打开时服务商和地址为空，生成模型与处理模型的温度默认均为 `1.0`。保存会同时记住服务商、API Key 和该模型的其他参数，API Key 按服务商与地址安全保存。
2. 打开「生成」，填写创作要求，选择输出预设和生成去向，可保存到原始缓存、处理结果库或加入生图队列。
3. 在「缓存」查找和管理 Prompt，在 txt2img 的「缓存处理」面板执行转换、润色和扩写，并到「处理结果库」查看结果。
4. 在 txt2img 面板选择缓存来源、批次数量和 Prompt 写入方式，再点击 Forge 的 Generate。

支持 OpenAI Responses、OpenAI Chat Completions、OpenRouter、Anthropic Claude、Google Gemini、DeepSeek、Ollama、LM Studio 和 OpenAI 兼容接口。Ollama 与 LM Studio 可连接本地服务。

## 生成与输出预设

快速模板为可选项，默认关闭「启用模板」，下拉框可选择「留空（不使用模板）」。勾选启用后，所选模板会与创作要求合并，也适用于逐行批量要求。

展开生成页下方的「缓存处理」，可直接输入或粘贴单条 Prompt，选择目标模型预设，执行格式转换、润色、扩写、转换后润色或转换后扩写，并填写处理要求。点击「处理并保存到处理结果库」调用设置页保存的处理模型，预览结果并自动保存到处理结果库，也可取消处理。同一区域的「缓存记录处理」可载入原始记录或处理全部搜索结果。

批量生成可设置数量、变化维度、静态词库抽样、跳过已有缓存和失败后继续。可在「提示词」页的“批量创作”中启用词库配方。变化维度用于引导模型探索，词库配方提供精选词条参考。重复、冲突和自然语言 Prompt 的合并由 LLM 根据当前固定 Prompt 与请求判断。

批量任务状态显示请求、新增、重复、跳过和失败数量。发生错误时，「问题汇总」按条目显示实际错误信息，包含 HTTP 状态码和上游返回的诊断内容，任务完成、因错误停止或取消后均可查看。

通用输出预设：Danbooru 标签、Danbooru + 自然语言、自然语言。模型预设：Pony / Illustrious、NoobAI、Flux、Anima、Krea 2。

在「提示词 → 内置提示词」选择并编辑全局规则、模型规则、操作指令或运行时模板，保存后下次调用生效，也可恢复默认。模板中的 `{变量}` 由运行时填入。System Prompt 补充要求按模型预设分别保存，切换预设时同步恢复。

## 缓存处理

txt2img 的「缓存处理」支持格式转换、润色、扩写、转换后润色和转换后扩写。处理连接与生成连接分别配置，结果独立于原始缓存保存，可继续未完成任务。全部筛选结果可一次处理，数量随筛选范围确定。

原始缓存与处理结果均按每页 50 条展示。处理结果可查看当前记录全文，再追加到 txt2img 或加入生图队列。

## 插件导入

在「缓存 → 插件导入」读取 PNG Prompt Collector 当前页面的批次缓存，或配置 Ranbooru 的 `tag_cache.db` 后导入。PNG Collector 需先读取图片或加载 JSON。导入的正向 Prompt 保存在原始缓存，重复导入按来源身份更新。

## 词库与图片反推

词库按 TXT、CSV、JSON、YAML 索引。Gradio 启动构建页面时自动完成索引，首次打开即可分类和搜索，使用已保存的词库目录。修改文件后点击“更新索引”。词条可追加到固定 Prompt，也可用于批量配方。

本地反推模型需包含模型 `.onnx` 文件和标签映射文件：WD14 使用 `selected_tags.csv`，CL Tagger 使用 `tag_mapping.json`。

## Forge 生图

- **服务端队列**：生成时选择「生成并加入生图队列」，使用当前 Forge txt2img 参数，并在队列页查看或取消任务。
- **txt2img 缓存注入**：选择原始缓存或处理结果库，设置数量和写入方式。支持前置、后置、替换和标记插入。

## 文档

- [提示词规则与模板参考](docs/PROMPTS_REFERENCE_CN.md)
- [开发与测试说明](docs/DEVELOPMENT.md)
- [更新记录](CHANGELOG.md)

## 更新

在 Forge 根目录运行：

```powershell
git -C extensions/sd-webui-llm-prompt-studio pull --ff-only
```

## 相关项目

- [PNG Prompt Collector](https://github.com/Rivulet138/sd-webui-png-prompt-collector)
- [Ranbooru Forge Neo](https://github.com/Rivulet138/sd-webui-ranbooru-Forge-neo)
