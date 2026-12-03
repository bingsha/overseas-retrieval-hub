# 测试目录

现有测试：

| 文件 | 覆盖内容 |
|---|---|
| `test_skills_format.py` | `.agents/skills/` 是否符合 Agent Skills 规范：frontmatter 字段与长度、`name` 与目录同名、正文行数、引用可达且不超过一层、无嵌套 skill |
| `test_coverage_gate.py` | `.agents/scripts/coverage_gate.py` 的 Cobertura 解析、路径归一、改动行计算 |

```bash
python -m pytest        # 全部
```

后续实现开始后，测试应覆盖统一响应 schema、缓存与限流、数据源错误映射、DOI 和 URL 去重、commit SHA 永久链接，以及 `/fetch` 的 SSRF 和重定向防护。测试不得依赖 `.env` 中的真实密钥；上游 HTTP 响应默认使用脱敏录制数据或模拟对象（`respx` / `httpx.MockTransport`）。
